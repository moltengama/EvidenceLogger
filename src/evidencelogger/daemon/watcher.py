"""Sondeo de `sessions/` (sin watchdog: /mnt/c y SMB no son fiables con eventos).

Cada ~1 s recorre sessions/<fecha>/<id>/, calcula una firma (nombre+mtime+size de los
archivos de la sesión) y, si cambió, re-parsea la sesión entera con `parse_session` y hace
upsert. Errores por sesión: se registran y se sigue con la siguiente.
"""

from __future__ import annotations

import getpass
import hashlib
import logging
import os
import platform
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from evidencelogger import config
from evidencelogger.store import compat
from evidencelogger.store.db import LIST_FIELDS, Store

log = logging.getLogger("evidencelogger.watcher")

Publish = Callable[[str, dict], None]


def session_signature(d: Path) -> tuple[str, float]:
    parts, latest = [], 0.0
    for f in sorted(d.iterdir(), key=lambda p: p.name):
        if not f.is_file():
            continue
        st = f.stat()
        parts.append(f"{f.name}:{st.st_size}:{st.st_mtime_ns}")
        latest = max(latest, st.st_mtime)
    return "|".join(parts), latest


def iter_session_dirs(base: Path):
    if not base.is_dir():
        return
    for day in sorted(base.iterdir()):
        if not day.is_dir():
            continue
        for d in sorted(day.iterdir()):
            if d.is_dir() and (d / "session.json").exists():
                yield d


def command_summary(row: dict | None) -> dict | None:
    if not row:
        return None
    out = {k: row.get(k) for k in LIST_FIELDS}
    for k in ("shell", "host", "user", "os"):
        out[k] = row.get(k)
    out["output_preview"] = (row.get("output_redacted") or "")[:400]
    return out


def session_summary(store: Store, session_id: str) -> dict | None:
    s = store.get_session(session_id)
    if not s:
        return None
    for r in store.list_sessions(s["project"]):
        if r["id"] == session_id:
            return r
    return s


class Watcher:
    def __init__(self, store: Store, publish: Publish | None = None, interval: float = 1.0,
                 sessions_dir: Path | None = None):
        self.store = store
        self.publish = publish or (lambda e, d: None)
        self.interval = interval
        self.sessions_dir = Path(sessions_dir) if sessions_dir else config.sessions_dir()
        self._sigs: dict[str, str] = store.all_signatures()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.last_scan: float | None = None
        self.errors: dict[str, str] = {}
        self.scans = 0

    # ------------------------------------------------------------------ ciclo
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="evlog-watcher", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout)

    def _run(self) -> None:
        hist_every = 30
        n = 0
        while not self._stop.is_set():
            try:
                self.scan_once()
                if n % hist_every == 0:
                    self.ingest_history()
            except Exception:  # noqa: BLE001
                log.exception("error en el sondeo")
            n += 1
            self._stop.wait(self.interval)

    # ------------------------------------------------------------------ sesiones
    def scan_once(self, force: bool = False) -> int:
        """Recorre sessions/. Devuelve cuántas sesiones se (re)ingirieron."""
        cfg = config.load_config()
        n = 0
        for d in iter_session_dirs(self.sessions_dir):
            key = str(d)
            try:
                sig, latest = session_signature(d)
                if not force and self._sigs.get(key) == sig:
                    continue
                self.ingest_dir(d, cfg, latest)
                self.store.set_signature(key, sig)
                self._sigs[key] = sig
                self.errors.pop(key, None)
                n += 1
            except Exception as e:  # noqa: BLE001
                if self.errors.get(key) != repr(e):
                    log.exception("error ingiriendo %s", d)
                self.errors[key] = repr(e)
                # Se guarda la firma igualmente para no reintentar en bucle hasta que cambie.
                try:
                    self._sigs[key] = session_signature(d)[0]
                except OSError:
                    pass
        self.last_scan = time.time()
        self.scans += 1
        return n

    def ingest_dir(self, d: Path, cfg: dict | None = None, latest: float | None = None) -> dict:
        ps = compat.parse_session(d)
        res = self.store.ingest_parsed(d, ps, cfg, last_activity_epoch=latest)
        self._publish_result(res)
        return res

    def _publish_result(self, res: dict) -> None:
        sid = res["session"]["id"]
        if res["session_changed"] or res["commands"]:
            self.publish("session", session_summary(self.store, sid))
        for cid in res["commands"]:
            self.publish("command", command_summary(self.store.get_command(cid)))
        for fid in res["findings"]:
            self.publish("finding", {"action": "created", "finding": self.store.get_finding(fid)})

    def reset(self) -> None:
        self.store.clear_ingest_state()
        self._sigs.clear()

    # ------------------------------------------------------------------ history (respaldo)
    def ingest_history(self) -> int:
        cfg = config.load_config()
        total = 0
        for src in cfg.get("history_sources") or []:
            try:
                total += self._ingest_history_source(src, cfg)
            except Exception as e:  # noqa: BLE001
                key = f"history:{src}"
                if self.errors.get(key) != repr(e):
                    log.exception("error leyendo history %s", src)
                self.errors[key] = repr(e)
        return total

    def _ingest_history_source(self, src, cfg: dict) -> int:
        if isinstance(src, str):
            src = {"path": src}
        path = Path(os.path.expandvars(os.path.expanduser(src["path"])))
        if not path.exists():
            return 0
        kind = src.get("kind") or _guess_kind(path)
        key = f"history:{path}"
        offset = int(self.store.get_signature(key) or 0)
        entries, new_off = compat.read_history(path, kind, offset)
        if not entries and new_off == offset:
            return 0
        sid = f"history-{kind}-{hashlib.sha1(str(path).encode()).hexdigest()[:8]}"
        sess = self.store.get_session(sid)
        project = (sess or {}).get("project") or src.get("project") or config.active_project()
        now = time.time()
        meta = {"v": 1, "session_id": sid, "shell": kind, "host": platform.node(), "user": getpass.getuser(),
                "os": "windows" if kind == "powershell" else "wsl", "project": project,
                "started_epoch": (sess or {}).get("started_epoch") or now,
                "started_at": (sess or {}).get("started_at") or _iso(now),
                "capture": "history", "history_path": str(path)}
        with self.store.lock:
            sess, changed = self.store.upsert_session(meta, str(path), False, now)
            seq = self.store.next_seq(sid)
            cmds = []
            for e in entries:
                ts = e.get("ts_epoch") or e.get("start_epoch")
                cmds.append(compat.FallbackCommand(
                    seq=seq, cmd=e.get("cmd", ""), start=e.get("start") or (_iso(ts) if ts else None),
                    start_epoch=ts, cwd=e.get("cwd"), source="history"))
                seq += 1
            ids = self.store.upsert_commands(sid, sess["project"], cmds, (), cfg,
                                             start_prev=self.store.last_hash(sid))
            self.store.set_signature(key, str(new_off))
        self._publish_result({"session": sess, "session_changed": changed, "commands": ids, "findings": []})
        return len(ids)


def _guess_kind(p: Path) -> str:
    n = p.name.lower()
    if "zsh" in n:
        return "zsh"
    if "consolehost" in n or n.endswith(".txt"):
        return "powershell"
    return "bash"


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).astimezone().isoformat(timespec="milliseconds")
