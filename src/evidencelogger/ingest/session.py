"""Parseo completo de una carpeta de sesión (contrato entre ``ingest/`` y el daemon).

    from evidencelogger.ingest.session import parse_session
    ps = parse_session(Path(session_dir))

- ``ps.meta``: dict de session.json; ``project`` actualizado con el último evento ``project``.
- ``ps.commands``: ``ParsedCommand`` ordenados por seq (si un seq aparece repetido gana el último).
- ``ps.marks``: eventos ``mark``; ``seq`` resuelto (``null`` -> último comando registrado antes de la
  marca en el archivo; queda ``None`` solo si no había ningún comando).
- ``ps.closed``: hubo evento ``exit``.
- ``ps.paused_seqs``: comandos registrados entre ``pause`` y ``resume``.  Los hooks actuales NO escriben
  eventos ``cmd`` durante una pausa (y PowerShell para el transcript), así que normalmente está vacío;
  se mantiene por si otro escritor los registra.
- ``ps.events``: todos los eventos válidos en orden (útil para depurar).

Es idempotente y tolerante: líneas JSON corruptas o a medio escribir se ignoran; un session.json
ausente o ilegible lanza ``FileNotFoundError`` / ``ValueError`` (el daemon debe reintentar más tarde).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Set, Union

from . import ps_transcript, termclean, typescript


@dataclass
class ParsedCommand:
    seq: int
    cmd: str
    start: Optional[str]
    end: Optional[str]
    start_epoch: Optional[float]
    end_epoch: Optional[float]
    exit_code: Optional[int]
    ok: Optional[bool]
    cwd: Optional[str]
    output_text: str = ""
    output_ansi: str = ""
    source: str = "recorded"

    @property
    def duration_ms(self) -> Optional[int]:
        if self.start_epoch is None or self.end_epoch is None:
            return None
        return max(0, int(round((self.end_epoch - self.start_epoch) * 1000)))


@dataclass
class ParsedSession:
    dir: Path
    meta: dict
    commands: List[ParsedCommand] = field(default_factory=list)
    marks: List[dict] = field(default_factory=list)
    closed: bool = False
    paused_seqs: Set[int] = field(default_factory=set)
    events: List[dict] = field(default_factory=list)

    @property
    def session_id(self) -> str:
        return self.meta.get("session_id") or self.dir.name


def read_meta(session_dir: Union[str, Path]) -> dict:
    p = Path(session_dir) / "session.json"
    data = p.read_bytes()          # FileNotFoundError si falta
    try:
        meta = json.loads(data.decode("utf-8-sig", errors="replace"))
    except ValueError as e:
        raise ValueError(f"session.json ilegible en {session_dir}: {e}") from e
    if not isinstance(meta, dict):
        raise ValueError(f"session.json no es un objeto en {session_dir}")
    return meta


def read_events(path: Union[str, Path]) -> List[dict]:
    try:
        data = Path(path).read_bytes()
    except OSError:
        return []
    text = data.decode("utf-8-sig", errors="replace")
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if isinstance(ev, dict) and "t" in ev:
            out.append(ev)
    return out


def _to_int(v) -> Optional[int]:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _to_float(v) -> Optional[float]:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _epoch_from_iso(s) -> Optional[float]:
    if not s:
        return None
    try:
        return datetime.fromisoformat(str(s)).timestamp()
    except ValueError:
        return None


def parse_session(session_dir: Union[str, Path]) -> ParsedSession:
    d = Path(session_dir)
    meta = read_meta(d)
    events = read_events(d / "cmds.jsonl")
    ps = ParsedSession(dir=d, meta=dict(meta), events=events)

    cmds: Dict[int, dict] = {}
    paused = False
    last_seq: Optional[int] = None
    for ev in events:
        t = ev.get("t")
        if t == "cmd":
            seq = _to_int(ev.get("seq"))
            if seq is None:
                continue
            cmds[seq] = ev
            last_seq = seq
            if paused:
                ps.paused_seqs.add(seq)
        elif t == "mark":
            m = dict(ev)
            seq = _to_int(m.get("seq"))
            m["seq"] = seq if seq is not None else last_seq
            ps.marks.append(m)
        elif t == "project":
            name = ev.get("name")
            if name:
                ps.meta["project"] = str(name)
        elif t == "pause":
            paused = True
        elif t == "resume":
            paused = False
        elif t == "exit":
            ps.closed = True

    outputs: Dict[int, str] = {}
    capture = meta.get("capture")
    transcript = meta.get("transcript")
    if capture == "script" or (transcript or "").endswith(".raw"):
        segs = typescript.read_segments(d / (transcript or "typescript.raw"))
        for seq in cmds:
            raw = segs.segments.get(seq)
            if raw is None:
                raw = segs.open_segments.get(seq)
            if raw is not None:
                outputs[seq] = raw.decode("utf-8", errors="replace")
    elif capture == "ps-transcript" or (transcript or "").endswith(".txt"):
        segs = ps_transcript.read_transcript(d / (transcript or "transcript.txt"))
        outputs = ps_transcript.match_outputs(segs, cmds.values())

    for seq in sorted(cmds):
        ev = cmds[seq]
        text, ansi = termclean.clean(outputs.get(seq, ""))
        exit_code = _to_int(ev.get("exit"))
        ok = ev.get("ok")
        if not isinstance(ok, bool):
            ok = None if exit_code is None else exit_code == 0
        se = _to_float(ev.get("start_epoch"))
        ee = _to_float(ev.get("end_epoch"))
        if se is None:
            se = _epoch_from_iso(ev.get("start"))
        if ee is None:
            ee = _epoch_from_iso(ev.get("end"))
        ps.commands.append(ParsedCommand(
            seq=seq,
            cmd=str(ev.get("cmd") or ""),
            start=ev.get("start"),
            end=ev.get("end"),
            start_epoch=se,
            end_epoch=ee,
            exit_code=exit_code,
            ok=ok,
            cwd=ev.get("cwd"),
            output_text=text,
            output_ansi=ansi,
        ))
    return ps
