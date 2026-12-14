"""Limpieza de salida de terminal grabada (typescript de ``script`` o transcript).

``clean(raw)`` emula lo mínimo de un terminal por líneas:

- ``\\r`` vuelve al inicio de línea (las barras de progreso quedan en su estado final),
  ``\\b`` retrocede, ``\\t`` avanza al siguiente tabulador (8), ``\\n`` (y ``\\r\\n``) nueva línea.
- CSI ``K`` (borrar línea), ``C``/``D``/``G`` (mover cursor en la línea), ``A``/``B`` (subir/bajar
  línea, dentro de lo ya escrito), ``P``/``@``/``X`` (borrar/insertar caracteres), ``m`` (SGR).
  Cualquier otra CSI, OSC (incluidos los marcadores ``6973;evlog`` y 133), DCS y ESC sueltos se quitan.
- Pantalla alternativa (``ESC[?1049h`` / ``?1047h`` / ``?47h`` ... ``l``: vim, less, top, htop...) se
  sustituye por una línea ``[pantalla interactiva omitida]``.

Devuelve ``(text, ansi)``: ``text`` plano y ``ansi`` con solo secuencias SGR normalizadas (para
``ansi.ansi_to_html``).  Espacios al final de línea y líneas vacías finales se eliminan.
"""

from __future__ import annotations

import re
from typing import List, Tuple, Union

from .ansi import DEFAULT, SGRState, apply_sgr, state_to_sgr

ALT_SCREEN_PLACEHOLDER = "[pantalla interactiva omitida]"

_TOKEN_RE = re.compile(
    r"(?P<csi>\x1b\[(?P<cp>[0-?]*)(?P<ci>[ -/]*)(?P<cf>[@-~]))"
    r"|(?P<osc>\x1b\][^\x07\x1b]*(?:\x07|\x1b\\|(?=\x1b)|$))"
    r"|(?P<str>\x1b[PX^_].*?(?:\x1b\\|$))"
    r"|(?P<esc>\x1b[ -/]*[0-~]?)"
    r"|(?P<ctl>[\x00-\x1f\x7f])",
    re.S,
)

_ALT_ON = {"?1049h", "?1047h", "?47h"}
_ALT_OFF = {"?1049l", "?1047l", "?47l"}


class _Screen:
    __slots__ = ("lines", "row", "col", "state")

    def __init__(self):
        self.lines: List[Tuple[list, list]] = [([], [])]   # (chars, states)
        self.row = 0
        self.col = 0
        self.state: SGRState = DEFAULT

    def _cur(self):
        return self.lines[self.row]

    def write(self, text: str):
        chars, states = self._cur()
        n = len(text)
        col = self.col
        if col > len(chars):
            pad = col - len(chars)
            chars.extend(" " * pad)
            states.extend([DEFAULT] * pad)
        end = col + n
        if col == len(chars):
            chars.extend(text)
            states.extend([self.state] * n)
        else:
            chars[col:end] = list(text)
            states[col:end] = [self.state] * n
        self.col = end

    def newline(self):
        self.row += 1
        if self.row >= len(self.lines):
            self.lines.append(([], []))
        self.col = 0

    def tab(self):
        target = (self.col // 8 + 1) * 8
        chars, _ = self._cur()
        if target > len(chars) or self.col >= len(chars):
            self.write(" " * (target - self.col))
        else:
            self.col = target

    def erase_line(self, mode: int):
        chars, states = self._cur()
        if mode == 0:
            del chars[self.col:]
            del states[self.col:]
        elif mode == 1:
            for i in range(min(self.col + 1, len(chars))):
                chars[i] = " "
                states[i] = DEFAULT
        else:
            chars.clear()
            states.clear()

    def delete_chars(self, n: int):
        chars, states = self._cur()
        del chars[self.col:self.col + n]
        del states[self.col:self.col + n]

    def insert_chars(self, n: int):
        chars, states = self._cur()
        if self.col <= len(chars):
            chars[self.col:self.col] = [" "] * n
            states[self.col:self.col] = [DEFAULT] * n

    def erase_chars(self, n: int):
        chars, states = self._cur()
        for i in range(self.col, min(self.col + n, len(chars))):
            chars[i] = " "
            states[i] = DEFAULT

    def render(self) -> Tuple[str, str]:
        text_lines = []
        ansi_lines = []
        for chars, states in self.lines:
            # quitar espacios finales sin estilo de fondo
            k = len(chars)
            while k and chars[k - 1] == " " and (states[k - 1].bg is None and not states[k - 1].inverse):
                k -= 1
            text_lines.append("".join(chars[:k]).rstrip(" "))
            parts = []
            cur = DEFAULT
            for i in range(k):
                st = states[i]
                if st != cur:
                    if cur != DEFAULT:
                        parts.append("\x1b[0m")
                    seq = state_to_sgr(st)
                    if seq:
                        parts.append(seq)
                    cur = st
                parts.append(chars[i])
            if cur != DEFAULT:
                parts.append("\x1b[0m")
            ansi_lines.append("".join(parts))
        while text_lines and text_lines[-1] == "":
            text_lines.pop()
            ansi_lines.pop()
        return "\n".join(text_lines), "\n".join(ansi_lines)


def _int(p: str, default: int) -> int:
    p = p.split(";")[0].lstrip("?")
    try:
        return int(p) if p else default
    except ValueError:
        return default


def clean(raw: Union[str, bytes]) -> Tuple[str, str]:
    """Salida cruda de terminal -> ``(texto_plano, texto_con_solo_SGR)``."""
    if isinstance(raw, (bytes, bytearray)):
        raw = bytes(raw).decode("utf-8", errors="replace")
    if not raw:
        return "", ""
    # Camino rápido: sin escapes ni controles raros
    if "\x1b" not in raw and "\r" not in raw and "\b" not in raw and "\t" not in raw:
        lines = [ln.rstrip(" ") for ln in raw.split("\n")]
        while lines and lines[-1] == "":
            lines.pop()
        t = "\n".join(lines)
        return t, t

    scr = _Screen()
    in_alt = False
    pos = 0
    for m in _TOKEN_RE.finditer(raw):
        if m.start() > pos and not in_alt:
            scr.write(raw[pos:m.start()])
        pos = m.end()
        kind = m.lastgroup
        if kind == "csi" or m.group("csi"):
            params, inter, final = m.group("cp"), m.group("ci"), m.group("cf")
            pi = params + final
            if pi in _ALT_ON:
                if not in_alt:
                    in_alt = True
                    if scr.lines[scr.row][0]:
                        scr.newline()
                    scr.write(ALT_SCREEN_PLACEHOLDER)
                    scr.newline()
                continue
            if pi in _ALT_OFF:
                in_alt = False
                continue
            if in_alt or inter:
                continue
            if final == "m":
                if not params.startswith(("?", ">", "<", "=")):
                    scr.state = apply_sgr(scr.state, params)
            elif final == "K":
                scr.erase_line(_int(params, 0))
            elif final == "C":
                scr.col += max(1, _int(params, 1))
            elif final == "D":
                scr.col = max(0, scr.col - max(1, _int(params, 1)))
            elif final == "G":
                scr.col = max(0, _int(params, 1) - 1)
            elif final == "A":
                scr.row = max(0, scr.row - max(1, _int(params, 1)))
            elif final == "B":
                for _ in range(max(1, _int(params, 1))):
                    scr.row += 1
                    if scr.row >= len(scr.lines):
                        scr.lines.append(([], []))
            elif final == "P":
                scr.delete_chars(max(1, _int(params, 1)))
            elif final == "@":
                scr.insert_chars(max(1, _int(params, 1)))
            elif final == "X":
                scr.erase_chars(max(1, _int(params, 1)))
            elif final == "E":
                for _ in range(max(1, _int(params, 1))):
                    scr.newline()
            # H/f/J y el resto: ignorados (no tiene sentido posicionar en un log)
            continue
        if in_alt:
            continue
        if kind == "ctl":
            c = m.group("ctl")
            if c == "\n":
                scr.newline()
            elif c == "\r":
                # \r\n es un salto normal; \r solo -> volver al principio
                if raw.startswith("\n", pos):
                    continue
                scr.col = 0
            elif c == "\b":
                scr.col = max(0, scr.col - 1)
            elif c == "\t":
                scr.tab()
            # BEL y demás controles: fuera
            continue
        # osc / str / esc: se descartan (ESC 7/8, =, >, (B ...)
    if pos < len(raw) and not in_alt:
        scr.write(raw[pos:])
    return scr.render()


def clean_text(raw: Union[str, bytes]) -> str:
    return clean(raw)[0]
