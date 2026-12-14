"""Parser de ``transcript.txt`` (``Start-Transcript -IncludeInvocationHeader``) y emparejado con cmds.jsonl.

Formato real observado (Windows PowerShell 5.1.26100, consola conhost, locale es-ES)::

    **********************
    Inicio de la transcripción de Windows PowerShell        <- cabecera de sesión (varias líneas,
    Hora de inicio: 20261129020249                             incluye "PSVersion: ...")
    ...
    **********************
    [REC] PS C:\\ruta>                                     <- prompt inicial
    **********************
    Hora de inicio del comando: 20261129020253              <- cabecera de comando: UNA línea
    **********************                                     "<etiqueta>: yyyyMMddHHmmss"
    PS>whoami                                               <- siempre "PS>" + línea de comando
    analyst                                                   <- salida
    [REC] PS C:\\ruta>                                     <- prompt siguiente (se elimina)
    ...
    **********************
    Fin de la transcripción de Windows PowerShell
    Hora de finalización: 20261129020322
    **********************

- Las etiquetas están **localizadas** ("Command start time:" en inglés), por eso se detecta la forma
  (línea de 22 asteriscos, una línea ``texto: 14 dígitos``, línea de asteriscos) y no el texto.
- Un Enter vacío no genera cabecera: solo repite la línea de prompt (se elimina con el resto).
- Los comandos ``ev*`` del hook y el ``. evlog.ps1`` tienen cabecera pero no evento ``cmd``: el emparejado
  avanza buscando la siguiente cabecera cuya línea de comando coincide con el texto del evento.
- Validado en real (5.1, consola interactiva): la salida de cmdlets y de ejecutables que escriben en
  stdout (whoami, ipconfig, ping, nslookup...) **sí** aparece; la de programas que escriben con la API
  de consola (WriteConsole) directamente, p. ej. ``cmd /c echo``, **no** aparece (línea vacía).  Para
  esos casos el hook ofrece ``evrun <cmd>`` (pasa la salida por el pipeline).  Los errores (ErrorRecord)
  aparecen **duplicados** en 5.1 (bug conocido del transcript); no se deduplican.
- En sesiones no interactivas (stdin redirigido) PSReadLine falla y ensucia el transcript; el hook no
  graba esas sesiones.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Union

STARS_RE = re.compile(r"^\*{10,}\s*$")
HEADER_RE = re.compile(r"^[^\r\n:]{1,80}:\s*(\d{14})\s*$")
PROMPT_TAGS = ("[REC] ", "[PAUSE] ")
_PLAIN_PROMPT_RE = re.compile(r"^PS [^\r\n]*>\s*$")


@dataclass
class TranscriptSegment:
    start_text: str                      # "20261129020253"
    start: Optional[datetime]            # hora local (naive)
    lines: List[str] = field(default_factory=list)   # contenido tras la cabecera (línea de comando + salida)

    @property
    def command_line(self) -> str:
        if not self.lines:
            return ""
        first = self.lines[0]
        return first[3:] if first.startswith("PS>") else first


def _parse_ts(s: str) -> Optional[datetime]:
    try:
        return datetime.strptime(s, "%Y%m%d%H%M%S")
    except ValueError:
        return None


def parse_transcript(text: str) -> List[TranscriptSegment]:
    """Texto del transcript -> lista de segmentos por cabecera de comando (en orden)."""
    text = text.lstrip("\ufeff")
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    segs: List[TranscriptSegment] = []
    cur: Optional[TranscriptSegment] = None
    i = 0
    n = len(lines)
    while i < n:
        ln = lines[i]
        if STARS_RE.match(ln):
            # cabecera de comando: *** / etiqueta: 14 dígitos / ***
            if i + 2 < n and HEADER_RE.match(lines[i + 1]) and STARS_RE.match(lines[i + 2]):
                m = HEADER_RE.match(lines[i + 1])
                cur = TranscriptSegment(start_text=m.group(1), start=_parse_ts(m.group(1)))
                segs.append(cur)
                i += 3
                continue
            # fin de transcript: *** / texto / etiqueta: 14 dígitos / ***
            if (i + 3 < n and not STARS_RE.match(lines[i + 1]) and HEADER_RE.match(lines[i + 2])
                    and STARS_RE.match(lines[i + 3])):
                cur = None
                i += 4
                continue
            # cabecera de sesión (inicio / reanudación con -Append): bloque largo con PSVersion
            j = i + 1
            while j < n and j - i < 40 and not STARS_RE.match(lines[j]):
                j += 1
            block = lines[i + 1:j]
            if j < n and any(b.startswith("PSVersion:") for b in block):
                cur = None
                i = j + 1
                continue
        if cur is not None:
            cur.lines.append(ln)
        i += 1
    return segs


def read_transcript(path: Union[str, Path]) -> List[TranscriptSegment]:
    try:
        data = Path(path).read_bytes()
    except OSError:
        return []
    if data.startswith(b"\xff\xfe") or data.startswith(b"\xfe\xff"):
        text = data.decode("utf-16", errors="replace")
    else:
        text = data.decode("utf-8-sig", errors="replace")
    return parse_transcript(text)


def _norm(s: str) -> str:
    return " ".join(s.split())


def _is_prompt_line(ln: str) -> bool:
    return ln.startswith(PROMPT_TAGS) or bool(_PLAIN_PROMPT_RE.match(ln))


def segment_output(seg: TranscriptSegment, cmd: str) -> str:
    """Salida de un segmento: sin la(s) línea(s) del comando y sin los prompts finales."""
    body = list(seg.lines)
    ncmd = max(1, cmd.count("\n") + 1) if cmd else 1
    body = body[ncmd:]
    # quitar prompts finales (el siguiente prompt, Enter vacíos, prompts multilínea cortos)
    while True:
        while body and body[-1].strip() == "":
            body.pop()
        k = None
        for idx in range(len(body) - 1, max(-1, len(body) - 5), -1):
            if _is_prompt_line(body[idx]):
                k = idx
        if k is None:
            break
        body = body[:k]
    while body and body[0].strip() == "":
        body.pop(0)
    return "\n".join(ln.rstrip() for ln in body)


def _matches(seg: TranscriptSegment, cmd: str) -> bool:
    first = cmd.split("\n", 1)[0].strip() if cmd else ""
    if not first:
        return False
    cl = _norm(seg.command_line)
    f = _norm(first)
    return cl == f or cl.endswith(f) or (len(f) > 40 and f.startswith(cl[:40]))


def match_outputs(segments: List[TranscriptSegment], cmds: Iterable[dict], lookahead: int = 200) -> Dict[int, str]:
    """Empareja eventos cmd (dicts con seq, cmd, start_epoch) con segmentos -> {seq: salida}."""
    out: Dict[int, str] = {}
    ptr = 0
    for c in sorted(cmds, key=lambda d: d.get("seq") or 0):
        seq = c.get("seq")
        text = c.get("cmd") or ""
        found = None
        for j in range(ptr, min(len(segments), ptr + lookahead)):
            if _matches(segments[j], text):
                found = j
                break
        if found is None:
            continue
        out[seq] = segment_output(segments[found], text)
        ptr = found + 1
    return out
