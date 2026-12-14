"""Segmentación de ``typescript.raw`` (``script -f --log-out``) por marcadores OSC del hook bash/zsh.

Marcadores (invisibles en el terminal):

- inicio: ``ESC ] 6973 ; evlog ; S ; <seq> BEL``  (bash lo emite desde PS0; zsh desde preexec)
- fin:    ``ESC ] 6973 ; evlog ; E ; <seq> ; <exit> BEL``  (precmd)

La salida del comando ``seq`` son los bytes entre el **último** ``S;seq`` anterior a ``E;seq`` y ese
``E``.  En bash pueden aparecer ``S;n`` sin ``E`` (comandos ``ev*``, que no se registran; el siguiente
comando reutiliza el mismo ``n``), por eso manda el último ``S``.  Un ``S`` sin ``E`` al final del
archivo (comando aún en curso o shell muerta) se devuelve en ``open_segments``.

También se aceptan ST (``ESC \\``) como terminador del OSC.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Union

MARK_RE = re.compile(rb"\x1b\]6973;evlog;([SE]);(\d+)(?:;(-?\d+))?(?:\x07|\x1b\\)")


@dataclass
class TypescriptSegments:
    segments: Dict[int, bytes] = field(default_factory=dict)       # seq -> bytes de salida
    exits: Dict[int, int] = field(default_factory=dict)            # seq -> exit code del marcador E
    open_segments: Dict[int, bytes] = field(default_factory=dict)  # S sin E (en curso / truncado)


def split_markers(raw: bytes) -> TypescriptSegments:
    res = TypescriptSegments()
    open_at: Dict[int, int] = {}
    last_open = None
    for m in MARK_RE.finditer(raw):
        kind = m.group(1)
        seq = int(m.group(2))
        if kind == b"S":
            open_at[seq] = m.end()
            last_open = seq
        else:
            start = open_at.pop(seq, None)
            if start is not None:
                res.segments[seq] = raw[start:m.start()]
            if m.group(3) is not None:
                try:
                    res.exits[seq] = int(m.group(3))
                except ValueError:
                    pass
            if last_open == seq:
                last_open = None
    if last_open is not None and last_open in open_at and last_open not in res.segments:
        res.open_segments[last_open] = raw[open_at[last_open]:]
    return res


def read_segments(path: Union[str, Path]) -> TypescriptSegments:
    p = Path(path)
    try:
        raw = p.read_bytes()
    except OSError:
        return TypescriptSegments()
    return split_markers(raw)
