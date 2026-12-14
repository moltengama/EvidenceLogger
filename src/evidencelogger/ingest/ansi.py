"""Modelo de atributos SGR (colores/estilos ANSI) y conversión a HTML.

``ansi_to_html(s)`` recibe texto con secuencias SGR (``ESC[...m``; el resto de secuencias de escape y
controles se descartan) y devuelve HTML **escapado** con ``<span>`` por cada tramo con estilo.

Clases CSS que debe definir el dashboard (web/style.css):

==========================  ===========================================================
``ansi-fg-0`` .. ``-7``      color de texto 30-37 (negro, rojo, verde, amarillo, azul, magenta, cian, blanco)
``ansi-fg-8`` .. ``-15``     colores brillantes 90-97 (y ``1;3x`` NO se convierte: se usa ``ansi-bold``)
``ansi-bg-0`` .. ``-15``     fondo 40-47 / 100-107
``ansi-bold``                negrita (1)
``ansi-dim``                 tenue (2)  -> p. ej. ``opacity:.7``
``ansi-italic``              cursiva (3)
``ansi-underline``           subrayado (4)
``ansi-blink``               parpadeo (5/6) -> se recomienda no animar
``ansi-inverse``             vídeo inverso (7). Los colores ya vienen intercambiados en las clases/estilos;
                             si un lado era el color por defecto se añade ``ansi-fg-inverse`` (texto del
                             color de fondo por defecto) y/o ``ansi-bg-inverse`` (fondo del color de texto
                             por defecto).
``ansi-hidden``              oculto (8) -> ``visibility:hidden`` u opacidad baja
``ansi-strike``              tachado (9)
==========================  ===========================================================

Los colores 256 (``38;5;n`` con n>=16) y truecolor (``38;2;r;g;b``) se emiten como
``style="color:#rrggbb"`` / ``style="background-color:#rrggbb"`` en el mismo ``<span>``.
Los colores 0-15 pedidos con ``38;5;n`` usan las clases ``ansi-fg-n``.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, replace
from typing import Optional, Tuple, Union

# fg/bg: None (por defecto) | int 0..15 (paleta, clase CSS) | ("rgb", r, g, b)
Color = Union[None, int, Tuple[str, int, int, int]]


@dataclass(frozen=True)
class SGRState:
    fg: Color = None
    bg: Color = None
    bold: bool = False
    dim: bool = False
    italic: bool = False
    underline: bool = False
    blink: bool = False
    inverse: bool = False
    hidden: bool = False
    strike: bool = False

    def is_default(self) -> bool:
        return self == DEFAULT


DEFAULT = SGRState()

_CUBE = (0, 95, 135, 175, 215, 255)


def color256_to_rgb(n: int) -> Tuple[int, int, int]:
    """Color de la paleta xterm-256 (16..255) a RGB."""
    if n < 16:
        base = [(0, 0, 0), (205, 49, 49), (13, 188, 121), (229, 229, 16), (36, 114, 200), (188, 63, 188),
                (17, 168, 205), (229, 229, 229), (102, 102, 102), (241, 76, 76), (35, 209, 139),
                (245, 245, 67), (59, 142, 234), (214, 112, 214), (41, 184, 219), (255, 255, 255)]
        return base[n]
    if n < 232:
        n -= 16
        return _CUBE[n // 36], _CUBE[(n // 6) % 6], _CUBE[n % 6]
    g = 8 + (n - 232) * 10
    return g, g, g


def _ext_color(nums: list, i: int) -> Tuple[Color, int]:
    """Parsea 38/48 extendido a partir de nums[i] (el 5/2). Devuelve (color, índice siguiente)."""
    if i >= len(nums):
        return None, i
    mode = nums[i]
    if mode == 5 and i + 1 < len(nums):
        n = nums[i + 1]
        if n is None:
            return None, i + 2
        n = max(0, min(255, n))
        if n < 16:
            return n, i + 2
        r, g, b = color256_to_rgb(n)
        return ("rgb", r, g, b), i + 2
    if mode == 2 and i + 3 < len(nums):
        r, g, b = (max(0, min(255, x or 0)) for x in nums[i + 1:i + 4])
        return ("rgb", r, g, b), i + 4
    return None, i + 1


def apply_sgr(state: SGRState, params: str) -> SGRState:
    """Aplica los parámetros de una secuencia ``ESC[<params>m`` al estado."""
    if params == "" or params == "0":
        return DEFAULT
    # Subparámetros con ':' (p. ej. 38:2::r:g:b, 4:3) -> se tratan como separados por ';'
    if ":" in params:
        parts = []
        for p in params.split(";"):
            if ":" in p:
                sub = [x for x in p.split(":")]
                if sub[0] in ("38", "48", "58") and len(sub) >= 2 and sub[1] == "2" and len(sub) >= 6:
                    sub = [sub[0], "2"] + sub[-3:]          # descarta el id de espacio de color
                elif sub[0] == "4":
                    sub = ["4" if (len(sub) < 2 or sub[1] not in ("0",)) else "24"]
                parts.extend(sub)
            else:
                parts.append(p)
    else:
        parts = params.split(";")
    nums = []
    for p in parts:
        try:
            nums.append(int(p) if p != "" else 0)
        except ValueError:
            nums.append(None)
    s = state
    i = 0
    while i < len(nums):
        n = nums[i]
        i += 1
        if n is None:
            continue
        if n == 0:
            s = DEFAULT
        elif n == 1:
            s = replace(s, bold=True)
        elif n == 2:
            s = replace(s, dim=True)
        elif n == 3:
            s = replace(s, italic=True)
        elif n == 4:
            s = replace(s, underline=True)
        elif n in (5, 6):
            s = replace(s, blink=True)
        elif n == 7:
            s = replace(s, inverse=True)
        elif n == 8:
            s = replace(s, hidden=True)
        elif n == 9:
            s = replace(s, strike=True)
        elif n == 21:
            s = replace(s, underline=True)
        elif n == 22:
            s = replace(s, bold=False, dim=False)
        elif n == 23:
            s = replace(s, italic=False)
        elif n == 24:
            s = replace(s, underline=False)
        elif n == 25:
            s = replace(s, blink=False)
        elif n == 27:
            s = replace(s, inverse=False)
        elif n == 28:
            s = replace(s, hidden=False)
        elif n == 29:
            s = replace(s, strike=False)
        elif 30 <= n <= 37:
            s = replace(s, fg=n - 30)
        elif n == 38:
            c, i = _ext_color(nums, i)
            s = replace(s, fg=c)
        elif n == 39:
            s = replace(s, fg=None)
        elif 40 <= n <= 47:
            s = replace(s, bg=n - 40)
        elif n == 48:
            c, i = _ext_color(nums, i)
            s = replace(s, bg=c)
        elif n == 49:
            s = replace(s, bg=None)
        elif n == 58:
            _, i = _ext_color(nums, i)   # color de subrayado: ignorado
        elif 90 <= n <= 97:
            s = replace(s, fg=n - 90 + 8)
        elif 100 <= n <= 107:
            s = replace(s, bg=n - 100 + 8)
    return s


def _color_sgr(c: Color, base: int) -> str:
    if isinstance(c, int):
        if c < 8:
            return str(base + c)
        return str(base + 60 + c - 8)
    _, r, g, b = c
    return f"{base + 8};2;{r};{g};{b}"


def state_to_sgr(s: SGRState) -> str:
    """Secuencia SGR mínima que lleva del estado por defecto a ``s`` ("" si es el por defecto)."""
    if s == DEFAULT:
        return ""
    p = []
    if s.bold:
        p.append("1")
    if s.dim:
        p.append("2")
    if s.italic:
        p.append("3")
    if s.underline:
        p.append("4")
    if s.blink:
        p.append("5")
    if s.inverse:
        p.append("7")
    if s.hidden:
        p.append("8")
    if s.strike:
        p.append("9")
    if s.fg is not None:
        p.append(_color_sgr(s.fg, 30))
    if s.bg is not None:
        p.append(_color_sgr(s.bg, 40))
    return "\x1b[" + ";".join(p) + "m"


# --------------------------------------------------------------------------- HTML

_SGR_RE = re.compile(r"\x1b\[([0-9;:]*)m")
_OTHER_ESC_RE = re.compile(
    r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?"      # OSC
    r"|\x1b[PX^_].*?(?:\x1b\\|$)"              # DCS/SOS/PM/APC
    r"|\x1b\[[0-?]*[ -/]*[@-~]"                # CSI no-SGR
    r"|\x1b[ -/]*[0-~]"                        # ESC x
    r"|\x1b",
    re.S,
)
_CTRL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def _rgb_hex(c) -> str:
    return "#%02x%02x%02x" % (c[1], c[2], c[3])


def _span_open(s: SGRState) -> str:
    classes = []
    styles = []
    fg, bg = s.fg, s.bg
    if s.inverse:
        classes.append("ansi-inverse")
        fg, bg = bg, fg
        if fg is None:
            classes.append("ansi-fg-inverse")
        if bg is None:
            classes.append("ansi-bg-inverse")
    if isinstance(fg, int):
        classes.append(f"ansi-fg-{fg}")
    elif fg is not None:
        styles.append("color:" + _rgb_hex(fg))
    if isinstance(bg, int):
        classes.append(f"ansi-bg-{bg}")
    elif bg is not None:
        styles.append("background-color:" + _rgb_hex(bg))
    for flag in ("bold", "dim", "italic", "underline", "blink", "hidden", "strike"):
        if getattr(s, flag):
            classes.append("ansi-" + flag)
    out = "<span"
    if classes:
        out += ' class="' + " ".join(classes) + '"'
    if styles:
        out += ' style="' + ";".join(styles) + '"'
    return out + ">"


def strip_ansi(s: str) -> str:
    """Quita todas las secuencias de escape y controles (salvo \\n y \\t)."""
    s = _SGR_RE.sub("", s)
    s = _OTHER_ESC_RE.sub("", s)
    return _CTRL_RE.sub("", s)


def ansi_to_html(s: str) -> str:
    """Texto con SGR -> HTML escapado con ``<span class="ansi-...">`` (ver docstring del módulo)."""
    if not s:
        return ""
    out = []
    state = DEFAULT
    open_span = False
    pos = 0

    def emit_text(t: str):
        t = _OTHER_ESC_RE.sub("", t)
        t = _CTRL_RE.sub("", t)
        if t:
            out.append(html.escape(t, quote=False))

    for m in _SGR_RE.finditer(s):
        if m.start() > pos:
            emit_text(s[pos:m.start()])
        pos = m.end()
        new = apply_sgr(state, m.group(1))
        if new != state:
            if open_span:
                out.append("</span>")
                open_span = False
            state = new
            if state != DEFAULT:
                out.append(_span_open(state))
                open_span = True
    if pos < len(s):
        emit_text(s[pos:])
    if open_span:
        out.append("</span>")
    return "".join(out)
