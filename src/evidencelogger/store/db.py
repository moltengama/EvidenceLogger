"""Índice SQLite (WAL + FTS5) de sesiones, comandos y hallazgos.

La fuente de verdad son los archivos de `sessions/`; esta BD se puede reconstruir.
Thread-safe: una conexión compartida protegida por un RLock (watcher + API).
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from evidencelogger import config
from evidencelogger.store import compat
from evidencelogger.store.integrity import GENESIS, command_hash

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    name TEXT PRIMARY KEY,
    description TEXT,
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    project TEXT,
    shell TEXT, host TEXT, user TEXT, os TEXT, pid INTEGER, tty TEXT, cwd TEXT,
    started_at TEXT, started_epoch REAL, last_activity_epoch REAL,
    closed INTEGER DEFAULT 0,
    dir TEXT,
    meta_json TEXT
);
CREATE INDEX IF NOT EXISTS ix_sessions_project ON sessions(project);
CREATE TABLE IF NOT EXISTS commands (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    project TEXT,
    cmd TEXT, cmd_redacted TEXT,
    start TEXT, end TEXT, start_epoch REAL, end_epoch REAL, duration_ms INTEGER,
    exit_code INTEGER, ok INTEGER, cwd TEXT,
    output_text TEXT, output_redacted TEXT, output_ansi TEXT, output_truncated INTEGER DEFAULT 0,
    source TEXT DEFAULT 'recorded',
    evidence INTEGER DEFAULT 0,
    finding_id INTEGER,
    note TEXT,
    hash TEXT, prev_hash TEXT,
    interpretation TEXT,
    UNIQUE(session_id, seq)
);
CREATE INDEX IF NOT EXISTS ix_commands_project ON commands(project);
CREATE INDEX IF NOT EXISTS ix_commands_finding ON commands(finding_id);
CREATE INDEX IF NOT EXISTS ix_commands_evidence ON commands(evidence);
CREATE TABLE IF NOT EXISTS findings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project TEXT NOT NULL,
    title TEXT NOT NULL,
    severity TEXT DEFAULT 'info',
    description TEXT,
    created_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_findings_project ON findings(project);
CREATE TABLE IF NOT EXISTS ingest_state (
    session_dir TEXT PRIMARY KEY,
    signature TEXT
);
-- Marks de cmds.jsonl ya aplicados (para no re-marcar lo que el analista desmarcó en la UI).
CREATE TABLE IF NOT EXISTS marks_applied (
    session_id TEXT NOT NULL,
    mark_key TEXT NOT NULL,
    PRIMARY KEY (session_id, mark_key)
);
CREATE VIRTUAL TABLE IF NOT EXISTS commands_fts USING fts5(
    cmd_redacted, output_redacted, content='commands', content_rowid='id'
);
CREATE TRIGGER IF NOT EXISTS commands_ai AFTER INSERT ON commands BEGIN
    INSERT INTO commands_fts(rowid, cmd_redacted, output_redacted)
    VALUES (new.id, new.cmd_redacted, new.output_redacted);
END;
CREATE TRIGGER IF NOT EXISTS commands_ad AFTER DELETE ON commands BEGIN
    INSERT INTO commands_fts(commands_fts, rowid, cmd_redacted, output_redacted)
    VALUES ('delete', old.id, old.cmd_redacted, old.output_redacted);
END;
CREATE TRIGGER IF NOT EXISTS commands_au AFTER UPDATE OF cmd_redacted, output_redacted ON commands BEGIN
    INSERT INTO commands_fts(commands_fts, rowid, cmd_redacted, output_redacted)
    VALUES ('delete', old.id, old.cmd_redacted, old.output_redacted);
    INSERT INTO commands_fts(rowid, cmd_redacted, output_redacted)
    VALUES (new.id, new.cmd_redacted, new.output_redacted);
END;
"""

# Campos derivados del parseo (los demás -evidence, finding_id, note- son del analista).
CONTENT_FIELDS = (
    "project", "cmd", "cmd_redacted", "start", "end", "start_epoch", "end_epoch", "duration_ms",
    "exit_code", "ok", "cwd", "output_text", "output_redacted", "output_ansi", "output_truncated",
    "source", "hash", "prev_hash",
)
SESSION_FIELDS = ("project", "shell", "host", "user", "os", "pid", "tty", "cwd", "started_at",
                  "started_epoch", "last_activity_epoch", "closed", "dir", "meta_json")
LIST_FIELDS = ("id", "session_id", "seq", "project", "cmd", "cmd_redacted", "start", "end",
               "start_epoch", "end_epoch", "duration_ms", "exit_code", "ok", "cwd",
               "output_truncated", "source", "evidence", "finding_id", "note", "hash")
SEVERITIES = ("info", "low", "medium", "high", "critical")


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def truncate_bytes(s: str | None, max_bytes: int) -> tuple[str, bool]:
    if s is None:
        return "", False
    b = s.encode("utf-8", errors="surrogatepass")
    if max_bytes is None or max_bytes <= 0 or len(b) <= max_bytes:
        return s, False
    return b[:max_bytes].decode("utf-8", errors="ignore"), True


def fts_query(q: str) -> str:
    """Convierte texto libre en una consulta FTS5 segura (AND de frases, prefijo en la última)."""
    toks = [t for t in q.split() if t.strip('"')]
    parts = []
    for i, t in enumerate(toks):
        t = t.replace('"', '""')
        parts.append(f'"{t}"' + ("*" if i == len(toks) - 1 else ""))
    return " ".join(parts)


def _get(obj: Any, name: str, default=None):
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


class Store:
    def __init__(self, path: Path | str | None = None):
        self.path = Path(path) if path else config.db_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.execute("PRAGMA foreign_keys=OFF")
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        with self.lock:
            self.conn.close()

    # ------------------------------------------------------------------ helpers
    def _one(self, sql: str, args: Iterable = ()) -> dict | None:
        r = self.conn.execute(sql, tuple(args)).fetchone()
        return dict(r) if r else None

    def _all(self, sql: str, args: Iterable = ()) -> list[dict]:
        return [dict(r) for r in self.conn.execute(sql, tuple(args)).fetchall()]

    # ------------------------------------------------------------------ ingest_state
    def get_signature(self, key: str) -> str | None:
        with self.lock:
            r = self._one("SELECT signature FROM ingest_state WHERE session_dir=?", (key,))
            return r["signature"] if r else None

    def set_signature(self, key: str, sig: str) -> None:
        with self.lock, self.conn:
            self.conn.execute(
                "INSERT INTO ingest_state(session_dir, signature) VALUES(?,?) "
                "ON CONFLICT(session_dir) DO UPDATE SET signature=excluded.signature", (key, sig))

    def all_signatures(self) -> dict[str, str]:
        with self.lock:
            return {r["session_dir"]: r["signature"] for r in self._all("SELECT * FROM ingest_state")}

    def clear_ingest_state(self) -> None:
        with self.lock, self.conn:
            self.conn.execute("DELETE FROM ingest_state")

    # ------------------------------------------------------------------ projects
    def ensure_project(self, name: str, description: str | None = None) -> str:
        name = config.safe_name(name or config.DEFAULT_PROJECT)
        with self.lock, self.conn:
            self.conn.execute(
                "INSERT OR IGNORE INTO projects(name, description, created_at) VALUES(?,?,?)",
                (name, description, now_iso()))
            if description is not None:
                self.conn.execute("UPDATE projects SET description=? WHERE name=?", (description, name))
        return name

    def get_project(self, name: str) -> dict | None:
        with self.lock:
            return self._one("SELECT * FROM projects WHERE name=?", (name,))

    def list_projects(self) -> list[dict]:
        with self.lock:
            return self._all("""
                SELECT p.*,
                  (SELECT COUNT(*) FROM sessions s WHERE s.project=p.name) AS sessions,
                  (SELECT COUNT(*) FROM commands c WHERE c.project=p.name) AS commands,
                  (SELECT COUNT(*) FROM commands c WHERE c.project=p.name AND c.evidence=1) AS evidence,
                  (SELECT COUNT(*) FROM findings f WHERE f.project=p.name) AS findings,
                  (SELECT MAX(s.last_activity_epoch) FROM sessions s WHERE s.project=p.name) AS last_activity_epoch
                FROM projects p ORDER BY p.name""")

    # ------------------------------------------------------------------ sessions
    def get_session(self, session_id: str) -> dict | None:
        with self.lock:
            return self._one("SELECT * FROM sessions WHERE id=?", (session_id,))

    def list_sessions(self, project: str | None = None, live_minutes: float | None = None) -> list[dict]:
        live_s = (live_minutes if live_minutes is not None else config.load_config().get("live_minutes", 15)) * 60
        sql = ("SELECT s.id, s.project, s.shell, s.host, s.user, s.os, s.pid, s.tty, s.cwd, s.started_at, "
               "s.started_epoch, s.last_activity_epoch, s.closed, s.dir, "
               "(SELECT COUNT(*) FROM commands c WHERE c.session_id=s.id) AS commands, "
               "(SELECT COUNT(*) FROM commands c WHERE c.session_id=s.id AND c.evidence=1) AS evidence "
               "FROM sessions s")
        args: list = []
        if project:
            sql += " WHERE s.project=?"
            args.append(project)
        sql += " ORDER BY s.started_epoch DESC"
        now = time.time()
        with self.lock:
            rows = self._all(sql, args)
        for r in rows:
            r["closed"] = bool(r["closed"])
            r["live"] = (not r["closed"]) and bool(r["last_activity_epoch"]) and (now - r["last_activity_epoch"] < live_s)
        return rows

    def upsert_session(self, meta: dict, session_dir: str, closed: bool,
                       last_activity_epoch: float | None) -> tuple[dict, bool]:
        sid = meta["session_id"]
        project = config.safe_name(meta.get("project") or config.DEFAULT_PROJECT)
        vals = {
            "project": project, "shell": meta.get("shell"), "host": meta.get("host"),
            "user": meta.get("user"), "os": meta.get("os"), "pid": meta.get("pid"),
            "tty": meta.get("tty"), "cwd": meta.get("cwd"), "started_at": meta.get("started_at"),
            "started_epoch": meta.get("started_epoch"), "last_activity_epoch": last_activity_epoch,
            "closed": 1 if closed else 0, "dir": str(session_dir),
            "meta_json": json.dumps(meta, ensure_ascii=False, sort_keys=True),
        }
        with self.lock, self.conn:
            self.ensure_project(project)
            old = self._one("SELECT * FROM sessions WHERE id=?", (sid,))
            if old is None:
                cols = ("id",) + SESSION_FIELDS
                self.conn.execute(
                    f"INSERT INTO sessions({','.join(cols)}) VALUES({','.join('?' * len(cols))})",
                    (sid, *[vals[k] for k in SESSION_FIELDS]))
                changed = True
            else:
                changed = any(old[k] != vals[k] for k in SESSION_FIELDS)
                if changed:
                    self.conn.execute(
                        f"UPDATE sessions SET {','.join(k + '=?' for k in SESSION_FIELDS)} WHERE id=?",
                        (*[vals[k] for k in SESSION_FIELDS], sid))
            return self._one("SELECT * FROM sessions WHERE id=?", (sid,)), changed

    # ------------------------------------------------------------------ commands
    def _command_values(self, session_id: str, project: str, c, prev_hash: str, cfg: dict) -> dict:
        patterns = cfg.get("redact_patterns") or []
        placeholder = cfg.get("redact_placeholder") or "[REDACTED]"
        max_b = int(cfg.get("max_output_bytes") or 0)
        cmd = _get(c, "cmd") or ""
        out_text = _get(c, "output_text") or ""
        out_ansi = _get(c, "output_ansi") or ""
        start_e, end_e = _get(c, "start_epoch"), _get(c, "end_epoch")
        exit_code = _get(c, "exit_code")
        ok = _get(c, "ok")
        h = command_hash(prev_hash, session_id, _get(c, "seq"), cmd, _get(c, "start"), _get(c, "end"),
                         exit_code, out_text)
        t_text, tr1 = truncate_bytes(out_text, max_b)
        t_ansi, tr2 = truncate_bytes(out_ansi, max_b)
        red = compat.redact(t_text, patterns, placeholder)
        return {
            "project": project, "cmd": cmd, "cmd_redacted": compat.redact(cmd, patterns, placeholder),
            "start": _get(c, "start"), "end": _get(c, "end"), "start_epoch": start_e, "end_epoch": end_e,
            "duration_ms": int(round((end_e - start_e) * 1000)) if start_e is not None and end_e is not None else None,
            "exit_code": exit_code, "ok": None if ok is None else (1 if ok else 0), "cwd": _get(c, "cwd"),
            "output_text": t_text, "output_redacted": red, "output_ansi": t_ansi,
            "output_truncated": 1 if (tr1 or tr2) else 0, "source": _get(c, "source") or "recorded",
            "hash": h, "prev_hash": prev_hash,
        }

    def upsert_commands(self, session_id: str, project: str, commands: Iterable,
                        paused_seqs: Iterable[int] = (), cfg: dict | None = None,
                        start_prev: str | None = None) -> list[int]:
        """Upsert por (session_id, seq). Devuelve ids insertados/actualizados (solo si cambió).

        `commands` debe ser la lista completa de la sesión (la cadena empieza en GENESIS), salvo que
        se pase `start_prev` (hash del último comando ya indexado) para anexar.
        """
        cfg = cfg or config.load_config()
        paused = {int(s) for s in (paused_seqs or ())}
        cmds = sorted((c for c in commands if int(_get(c, "seq")) not in paused), key=lambda c: int(_get(c, "seq")))
        changed: list[int] = []
        prev = GENESIS if start_prev is None else start_prev
        with self.lock, self.conn:
            for c in cmds:
                seq = int(_get(c, "seq"))
                vals = self._command_values(session_id, project, c, prev, cfg)
                prev = vals["hash"]
                old = self._one("SELECT * FROM commands WHERE session_id=? AND seq=?", (session_id, seq))
                if old is None:
                    cols = ("session_id", "seq") + CONTENT_FIELDS
                    cur = self.conn.execute(
                        f"INSERT INTO commands({','.join(cols)}) VALUES({','.join('?' * len(cols))})",
                        (session_id, seq, *[vals[k] for k in CONTENT_FIELDS]))
                    changed.append(cur.lastrowid)
                elif any(old[k] != vals[k] for k in CONTENT_FIELDS):
                    self.conn.execute(
                        f"UPDATE commands SET {','.join(k + '=?' for k in CONTENT_FIELDS)} WHERE id=?",
                        (*[vals[k] for k in CONTENT_FIELDS], old["id"]))
                    changed.append(old["id"])
            if paused:
                q = ",".join("?" * len(paused))
                self.conn.execute(f"DELETE FROM commands WHERE session_id=? AND seq IN ({q})",
                                  (session_id, *sorted(paused)))
        return changed

    def apply_marks(self, session_id: str, project: str, marks: Iterable[dict]) -> tuple[list[int], list[int]]:
        """Aplica marks (evidence=1, note, finding). Devuelve (ids de comandos, ids de hallazgos nuevos)."""
        cmd_ids: list[int] = []
        new_findings: list[int] = []
        with self.lock, self.conn:
            for m in marks or []:
                seq = m.get("seq")
                if seq is None:
                    continue
                key = json.dumps([seq, m.get("ts"), m.get("note"), m.get("finding")], ensure_ascii=False)
                if self._one("SELECT 1 FROM marks_applied WHERE session_id=? AND mark_key=?", (session_id, key)):
                    continue
                row = self._one("SELECT id, note, finding_id FROM commands WHERE session_id=? AND seq=?",
                                (session_id, int(seq)))
                if row is None:
                    continue  # aún no indexado (o pausado): se reintenta en el próximo parseo
                note = row["note"]
                mnote = (m.get("note") or "").strip()
                if mnote:
                    if not note:
                        note = mnote
                    elif mnote not in note:
                        note = note + "\n" + mnote
                finding_id = row["finding_id"]
                title = (m.get("finding") or "").strip()
                if title:
                    f = self._one("SELECT id FROM findings WHERE project=? AND title=?", (project, title))
                    if f is None:
                        f = {"id": self.create_finding(project, title)["id"]}
                        new_findings.append(f["id"])
                    finding_id = f["id"]
                self.conn.execute("UPDATE commands SET evidence=1, note=?, finding_id=? WHERE id=?",
                                  (note, finding_id, row["id"]))
                self.conn.execute("INSERT OR IGNORE INTO marks_applied(session_id, mark_key) VALUES(?,?)",
                                  (session_id, key))
                cmd_ids.append(row["id"])
        return cmd_ids, new_findings

    def ingest_parsed(self, session_dir: Path | str, ps, cfg: dict | None = None,
                      last_activity_epoch: float | None = None) -> dict:
        """Ingiere un ParsedSession completo. Devuelve qué cambió (para publicar eventos)."""
        cfg = cfg or config.load_config()
        meta = dict(ps.meta)
        if not meta.get("session_id"):
            meta["session_id"] = Path(session_dir).name
        ends = [_get(c, "end_epoch") or _get(c, "start_epoch") for c in ps.commands]
        cands = [e for e in (last_activity_epoch, meta.get("started_epoch"), *ends) if e]
        la = max(cands) if cands else None
        with self.lock, self.conn:
            sess, s_changed = self.upsert_session(meta, str(session_dir), bool(ps.closed), la)
            cids = self.upsert_commands(sess["id"], sess["project"], ps.commands, ps.paused_seqs, cfg)
            mids, fids = self.apply_marks(sess["id"], sess["project"], ps.marks)
            # Si la sesión cambió de proyecto, sus comandos la siguen.
            self.conn.execute("UPDATE commands SET project=? WHERE session_id=? AND project<>?",
                              (sess["project"], sess["id"], sess["project"]))
        return {"session": sess, "session_changed": s_changed,
                "commands": sorted(set(cids) | set(mids)), "findings": fids}

    def last_hash(self, session_id: str) -> str:
        with self.lock:
            r = self._one("SELECT hash FROM commands WHERE session_id=? ORDER BY seq DESC LIMIT 1", (session_id,))
            return r["hash"] if r else GENESIS

    def next_seq(self, session_id: str) -> int:
        with self.lock:
            r = self._one("SELECT MAX(seq) AS m FROM commands WHERE session_id=?", (session_id,))
            return (r["m"] or 0) + 1

    def get_command(self, cid: int) -> dict | None:
        with self.lock:
            r = self._one("SELECT c.*, s.shell, s.host, s.user, s.os, s.tty FROM commands c "
                          "LEFT JOIN sessions s ON s.id=c.session_id WHERE c.id=?", (cid,))
        if r:
            r["evidence"] = bool(r["evidence"])
            r["ok"] = None if r["ok"] is None else bool(r["ok"])
        return r

    def list_commands(self, project: str | None = None, session: str | None = None, q: str | None = None,
                      evidence: bool | None = None, finding: int | None = None, limit: int = 100,
                      before_id: int | None = None, preview_chars: int = 400) -> list[dict]:
        cols = ", ".join(f"c.{k}" for k in LIST_FIELDS)
        sql = (f"SELECT {cols}, substr(c.output_redacted, 1, ?) AS output_preview, "
               "length(c.output_redacted) AS output_len, s.shell, s.host, s.user, s.os")
        args: list = [preview_chars]
        joins = " FROM commands c LEFT JOIN sessions s ON s.id=c.session_id"
        where: list[str] = []
        if q and fts_query(q):
            sql += ", snippet(commands_fts, -1, '[[', ']]', '…', 16) AS snippet"
            joins += " JOIN commands_fts ON commands_fts.rowid=c.id"
            where.append("commands_fts MATCH ?")
            args.append(fts_query(q))
        if project:
            where.append("c.project=?")
            args.append(project)
        if session:
            where.append("c.session_id=?")
            args.append(session)
        if evidence is not None:
            where.append("c.evidence=?")
            args.append(1 if evidence else 0)
        if finding is not None:
            where.append("c.finding_id=?")
            args.append(int(finding))
        if before_id is not None:
            where.append("c.id<?")
            args.append(int(before_id))
        sql += joins
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY c.id DESC LIMIT ?"
        args.append(max(1, min(int(limit or 100), 1000)))
        with self.lock:
            rows = self._all(sql, args)
        for r in rows:
            r["evidence"] = bool(r["evidence"])
            r["ok"] = None if r["ok"] is None else bool(r["ok"])
        return rows

    def update_command(self, cid: int, **fields) -> dict | None:
        sets, args = [], []
        if "evidence" in fields and fields["evidence"] is not None:
            sets.append("evidence=?")
            args.append(1 if fields["evidence"] else 0)
        if "note" in fields:
            sets.append("note=?")
            args.append(fields["note"])
        if "finding_id" in fields:
            fid = fields["finding_id"]
            if fid is not None:
                fid = int(fid)
                with self.lock:
                    if not self._one("SELECT 1 FROM findings WHERE id=?", (fid,)):
                        raise KeyError(f"finding {fid} no existe")
            sets.append("finding_id=?")
            args.append(fid)
            if fid is not None and "evidence" not in fields:
                sets.append("evidence=1")
        if sets:
            with self.lock, self.conn:
                self.conn.execute(f"UPDATE commands SET {','.join(sets)} WHERE id=?", (*args, cid))
        return self.get_command(cid)

    def export_commands(self, project: str, finding_id: int | None = None,
                        evidence_only: bool = True) -> list[dict]:
        sql = ("SELECT c.*, s.shell, s.host, s.user, s.os, s.tty, s.dir AS session_dir FROM commands c "
               "LEFT JOIN sessions s ON s.id=c.session_id WHERE c.project=?")
        args: list = [project]
        if finding_id is not None:
            sql += " AND c.finding_id=?"
            args.append(int(finding_id))
        elif evidence_only:
            sql += " AND (c.evidence=1 OR c.finding_id IS NOT NULL)"
        sql += " ORDER BY COALESCE(c.start_epoch, 0), c.session_id, c.seq"
        with self.lock:
            return self._all(sql, args)

    def session_chain(self, session_id: str) -> list[dict]:
        with self.lock:
            return self._all("SELECT session_id, seq, hash, prev_hash FROM commands "
                             "WHERE session_id=? ORDER BY seq", (session_id,))

    # ------------------------------------------------------------------ findings
    def create_finding(self, project: str, title: str, severity: str = "info",
                       description: str | None = None) -> dict:
        project = self.ensure_project(project)
        severity = (severity or "info").lower()
        with self.lock, self.conn:
            cur = self.conn.execute(
                "INSERT INTO findings(project, title, severity, description, created_at) VALUES(?,?,?,?,?)",
                (project, title.strip(), severity, description, now_iso()))
            return self.get_finding(cur.lastrowid)

    def get_finding(self, fid: int) -> dict | None:
        with self.lock:
            return self._one("SELECT f.*, (SELECT COUNT(*) FROM commands c WHERE c.finding_id=f.id) "
                             "AS evidence_count FROM findings f WHERE f.id=?", (fid,))

    def list_findings(self, project: str | None = None) -> list[dict]:
        sql = ("SELECT f.*, (SELECT COUNT(*) FROM commands c WHERE c.finding_id=f.id) AS evidence_count "
               "FROM findings f")
        args: list = []
        if project:
            sql += " WHERE f.project=?"
            args.append(project)
        sql += " ORDER BY f.id"
        with self.lock:
            return self._all(sql, args)

    def update_finding(self, fid: int, **fields) -> dict | None:
        allowed = {k: v for k, v in fields.items() if k in ("title", "severity", "description", "project")}
        if "severity" in allowed and allowed["severity"]:
            allowed["severity"] = str(allowed["severity"]).lower()
        if allowed:
            with self.lock, self.conn:
                self.conn.execute(f"UPDATE findings SET {','.join(k + '=?' for k in allowed)} WHERE id=?",
                                  (*allowed.values(), fid))
        return self.get_finding(fid)

    def delete_finding(self, fid: int) -> bool:
        with self.lock, self.conn:
            self.conn.execute("UPDATE commands SET finding_id=NULL WHERE finding_id=?", (fid,))
            cur = self.conn.execute("DELETE FROM findings WHERE id=?", (fid,))
            return cur.rowcount > 0

    # ------------------------------------------------------------------ misc
    def counts(self) -> dict:
        with self.lock:
            return {t: self._one(f"SELECT COUNT(*) AS n FROM {t}")["n"]
                    for t in ("projects", "sessions", "commands", "findings")}
