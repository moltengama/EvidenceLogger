"""Ingesta de respaldo desde archivos de historial ("solo comando", sin salida).

``read_history(path, kind, offset) -> (entries, new_offset)``

- ``kind``: ``"psreadline"`` (``%APPDATA%\\Microsoft\\Windows\\PowerShell\\PSReadLine\\ConsoleHost_history.txt``;
  multilínea con acento grave final), ``"bash"`` (``.bash_history``, con o sin líneas ``#<epoch>``
  de ``HISTTIMEFORMAT``) o ``"zsh"`` (``.zsh_history``, formato extendido ``: <epoch>:<dur>;cmd`` o plano).
- ``offset``: byte desde el que leer (el ``new_offset`` de la llamada anterior; 0 la primera vez).
  Solo se consumen líneas completas; en bash un ``#epoch`` sin su comando aún no se consume.
  Si el archivo encogió (rotado/truncado) se vuelve a empezar desde 0.
- Cada entrada: ``{"cmd", "ts", "ts_epoch", "offset", "kind", "source": "history"}``
  (``ts``/``ts_epoch`` = None si el formato no tiene hora).
"""

from __future__ import annotations

import os
import re
from datetime import datetime
from pathlib import Path
from typing import List, Optional, Tuple, Union

_BASH_TS = re.compile(rb"^#(\d{9,11})\s*$")
_ZSH_EXT = re.compile(r"^: (\d{9,11}):(\d+);(.*)$", re.S)


def _iso(epoch: Optional[float]) -> Optional[str]:
    if epoch is None:
        return None
    try:
        return datetime.fromtimestamp(epoch).astimezone().isoformat(timespec="milliseconds")
    except (OverflowError, OSError, ValueError):
        return None


def _entry(cmd: str, epoch: Optional[float], offset: int, kind: str) -> dict:
    return {"cmd": cmd, "ts": _iso(epoch), "ts_epoch": epoch, "offset": offset, "kind": kind,
            "source": "history"}


def _dec(b: bytes) -> str:
    return b.decode("utf-8", errors="replace").rstrip("\r")


def read_history(path: Union[str, Path], kind: str, offset: int = 0) -> Tuple[List[dict], int]:
    p = Path(path)
    try:
        size = os.path.getsize(p)
    except OSError:
        return [], offset
    if offset < 0 or offset > size:
        offset = 0
    if offset == size:
        return [], offset
    with open(p, "rb") as f:
        f.seek(offset)
        data = f.read()
    last_nl = data.rfind(b"\n")
    if last_nl < 0:
        return [], offset
    data = data[:last_nl + 1]
    base = offset
    if base == 0 and data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
        base = 3

    # líneas con su offset absoluto de inicio y fin
    lines = []
    pos = 0
    for raw in data.split(b"\n")[:-1]:
        lines.append((raw, base + pos, base + pos + len(raw) + 1))
        pos += len(raw) + 1

    entries: List[dict] = []
    consumed = base   # offset absoluto hasta donde se ha consumido
    kind = (kind or "").lower()

    if kind in ("psreadline", "powershell", "ps"):
        buf: List[str] = []
        start_off = None
        for raw, s, e in lines:
            t = _dec(raw)
            if start_off is None:
                start_off = s
            if t.endswith("`"):
                buf.append(t[:-1])
                continue
            buf.append(t)
            cmd = "\n".join(buf)
            if cmd.strip():
                entries.append(_entry(cmd, None, start_off, "psreadline"))
            buf, start_off = [], None
            consumed = e
    elif kind == "zsh":
        buf = []
        start_off = None
        for raw, s, e in lines:
            t = _dec(raw)
            if start_off is None:
                start_off = s
            if t.endswith("\\"):          # continuación de comando multilínea
                buf.append(t[:-1])
                continue
            buf.append(t)
            whole = "\n".join(buf)
            m = _ZSH_EXT.match(whole)
            if m:
                cmd, ep = m.group(3), float(m.group(1))
            else:
                cmd, ep = whole, None
            if cmd.strip():
                entries.append(_entry(cmd, ep, start_off, "zsh"))
            buf, start_off = [], None
            consumed = e
    else:  # bash
        pending_ts: Optional[float] = None
        pending_off: Optional[int] = None
        for raw, s, e in lines:
            m = _BASH_TS.match(raw)
            if m:
                pending_ts = float(m.group(1))
                pending_off = s
                continue
            t = _dec(raw)
            if t.strip():
                entries.append(_entry(t, pending_ts, pending_off if pending_off is not None else s, "bash"))
            pending_ts, pending_off = None, None
            consumed = e
        # un "#epoch" final sin comando: no se consume (se releerá con su comando)
        if pending_off is None and lines:
            consumed = lines[-1][2]
    return entries, consumed
