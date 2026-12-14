"""Utilidades compartidas por los tests de store/api/export/install (sin conftest para no chocar)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from evidencelogger.store import compat

BASE_EPOCH = 1795000000.0


@dataclass
class FakeCmd:
    seq: int
    cmd: str
    start: str | None = None
    end: str | None = None
    start_epoch: float | None = None
    end_epoch: float | None = None
    exit_code: int | None = 0
    ok: bool | None = True
    cwd: str | None = "/home/x"
    output_text: str = ""
    output_ansi: str = ""
    source: str = "recorded"


@dataclass
class FakeSession:
    meta: dict
    commands: list = field(default_factory=list)
    marks: list = field(default_factory=list)
    closed: bool = False
    paused_seqs: set = field(default_factory=set)


def meta(sid="bash-HOST-20261129T101500-1234", project="cliente-x", shell="bash") -> dict:
    return {"v": 1, "session_id": sid, "shell": shell, "shell_version": "5.2", "host": "HOST", "user": "analyst",
            "pid": 1234, "tty": "/dev/pts/3", "os": "wsl", "distro": "Ubuntu",
            "started_at": "2026-11-29T10:15:00.123-05:00", "started_epoch": BASE_EPOCH, "project": project,
            "cwd": "/home/x", "capture": "script", "transcript": "typescript.raw", "timing": None}


def cmd(seq, text, out="", exit_code=0, **kw) -> FakeCmd:
    s = BASE_EPOCH + seq * 10
    return FakeCmd(seq=seq, cmd=text, start=f"2026-11-29T10:15:{seq:02d}.000-05:00",
                   end=f"2026-11-29T10:15:{seq:02d}.500-05:00", start_epoch=s, end_epoch=s + 1.5,
                   exit_code=exit_code, ok=exit_code == 0, output_text=out, output_ansi=kw.pop("ansi", out), **kw)


def write_session(root: Path, sid="bash-HOST-20261129T101500-1234", project="cliente-x", events=(),
                  shell="bash", day="2026-11-29") -> Path:
    d = root / "sessions" / day / sid
    d.mkdir(parents=True, exist_ok=True)
    (d / "session.json").write_text(json.dumps(meta(sid, project, shell)), encoding="utf-8")
    with open(d / "cmds.jsonl", "a", encoding="utf-8") as f:
        for ev in events:
            f.write(json.dumps(ev) + "\n")
    return d


def cmd_event(seq, text, exit_code=0, cwd="/home/x") -> dict:
    s = BASE_EPOCH + seq * 10
    return {"t": "cmd", "seq": seq, "cmd": text, "start": f"2026-11-29T10:15:{seq:02d}.000-05:00",
            "end": f"2026-11-29T10:15:{seq:02d}.500-05:00", "start_epoch": s, "end_epoch": s + 1.5,
            "exit": exit_code, "ok": exit_code == 0, "cwd": cwd}


@pytest.fixture
def evroot(tmp_path, monkeypatch):
    r = tmp_path / "evroot"
    monkeypatch.setenv("EVLOG_ROOT", str(r))
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    # Parser de respaldo determinista (no depende del estado de ingest/).
    monkeypatch.setattr(compat, "_parse_session", None)
    from evidencelogger import config
    config.ensure_dirs()
    return r


@pytest.fixture
def store(evroot):
    from evidencelogger.store.db import Store
    s = Store()
    yield s
    s.close()
