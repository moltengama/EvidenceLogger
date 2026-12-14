"""Acceso a las funciones de `ingest/` con respaldo mínimo si aún no existen.

El daemon, el store y el export importan siempre desde aquí. Si `evidencelogger.ingest`
está disponible se usa tal cual (contrato de CLAUDE.md); si no, se usan implementaciones
mínimas que respetan la misma interfaz (sin segmentación de salida).
"""

from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

# --------------------------------------------------------------------------- redact
try:  # pragma: no cover - depende del otro agente
    from evidencelogger.ingest.redact import redact as _redact
except Exception:  # noqa: BLE001
    _redact = None


def _fallback_redact(text: str, patterns, placeholder: str = "[REDACTED]") -> str:
    if not text:
        return text
    for pat in patterns or []:
        try:
            rx = re.compile(pat)
        except re.error:
            continue

        def _sub(m: re.Match) -> str:
            if "secret" in rx.groupindex and m.group("secret") is not None:
                s, e = m.span("secret")
                s -= m.start()
                e -= m.start()
                whole = m.group(0)
                return whole[:s] + placeholder + whole[e:]
            return placeholder

        text = rx.sub(_sub, text)
    return text


def redact(text: str, patterns, placeholder: str = "[REDACTED]") -> str:
    if text is None:
        return text
    if _redact is not None:
        return _redact(text, patterns, placeholder)
    return _fallback_redact(text, patterns, placeholder)


# --------------------------------------------------------------------------- ansi
try:  # pragma: no cover
    from evidencelogger.ingest.ansi import ansi_to_html as _ansi_to_html
except Exception:  # noqa: BLE001
    _ansi_to_html = None

_SGR = re.compile(r"\x1b\[[0-9;:]*m")


def ansi_to_html(s: str) -> str:
    if s is None:
        return ""
    if _ansi_to_html is not None:
        return _ansi_to_html(s)
    return html.escape(_SGR.sub("", s))


# --------------------------------------------------------------------------- parse_session
@dataclass
class FallbackCommand:
    seq: int
    cmd: str
    start: str | None = None
    end: str | None = None
    start_epoch: float | None = None
    end_epoch: float | None = None
    exit_code: int | None = None
    ok: bool | None = None
    cwd: str | None = None
    output_text: str = ""
    output_ansi: str = ""
    source: str = "recorded"


@dataclass
class FallbackSession:
    meta: dict
    commands: list = field(default_factory=list)
    marks: list = field(default_factory=list)
    closed: bool = False
    paused_seqs: set = field(default_factory=set)


def _fallback_parse_session(session_dir: Path) -> FallbackSession:
    session_dir = Path(session_dir)
    meta = json.loads((session_dir / "session.json").read_text(encoding="utf-8-sig"))
    ps = FallbackSession(meta=meta)
    p = session_dir / "cmds.jsonl"
    events = []
    if p.exists():
        for line in p.read_text(encoding="utf-8-sig", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                events.append(json.loads(line))
            except ValueError:
                continue
    paused = False
    last_seq = None
    for ev in events:
        t = ev.get("t")
        if t == "cmd":
            seq = int(ev["seq"])
            last_seq = seq
            if paused:
                ps.paused_seqs.add(seq)
            ps.commands.append(FallbackCommand(
                seq=seq, cmd=ev.get("cmd", ""), start=ev.get("start"), end=ev.get("end"),
                start_epoch=ev.get("start_epoch"), end_epoch=ev.get("end_epoch"),
                exit_code=ev.get("exit"), ok=ev.get("ok"), cwd=ev.get("cwd")))
        elif t == "mark":
            m = dict(ev)
            if m.get("seq") is None:
                m["seq"] = last_seq
            if m["seq"] is not None:
                ps.marks.append(m)
        elif t == "project" and ev.get("name"):
            meta["project"] = ev["name"]
        elif t == "pause":
            paused = True
        elif t == "resume":
            paused = False
        elif t == "exit":
            ps.closed = True
    return ps


try:  # pragma: no cover
    from evidencelogger.ingest.session import parse_session as _parse_session
except Exception:  # noqa: BLE001
    _parse_session = None


def parse_session(session_dir: Path):
    if _parse_session is not None:
        return _parse_session(Path(session_dir))
    return _fallback_parse_session(Path(session_dir))


def using_fallback() -> dict:
    return {"parse_session": _parse_session is None, "redact": _redact is None,
            "ansi_to_html": _ansi_to_html is None}


# --------------------------------------------------------------------------- history
try:  # pragma: no cover
    from evidencelogger.ingest.history import read_history as _read_history
except Exception:  # noqa: BLE001
    _read_history = None


def read_history(path, kind: str, offset: int):
    if _read_history is not None:
        return _read_history(path, kind, offset)
    # Respaldo: una línea = un comando; zsh extended history ": 1700000000:0;cmd".
    p = Path(path)
    data = p.read_bytes()
    if offset > len(data):
        offset = 0
    chunk = data[offset:]
    end = chunk.rfind(b"\n")
    if end < 0:
        return [], offset
    out = []
    for raw in chunk[: end + 1].decode("utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line:
            continue
        m = re.match(r"^: (\d+):\d+;(.*)$", line)
        if m:
            out.append({"cmd": m.group(2), "ts_epoch": float(m.group(1))})
        elif not line.startswith("#"):
            out.append({"cmd": line})
    return out, offset + end + 1
