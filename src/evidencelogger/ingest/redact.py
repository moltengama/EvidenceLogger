"""Redacción de secretos en comandos y salidas.

``redact(text, patterns, placeholder)``: aplica cada regex en orden.  Si el patrón tiene un grupo con
nombre ``secret`` y ha participado en el match, solo se sustituye ese tramo; si no, el match entero.
Los patrones inválidos se ignoran (no rompen la ingesta).
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Iterable, Optional, Pattern

DEFAULT_PLACEHOLDER = "[REDACTED]"


@lru_cache(maxsize=256)
def _compile(p: str) -> Optional[Pattern]:
    try:
        return re.compile(p)
    except re.error:
        return None


def redact(text: Optional[str], patterns: Iterable[str], placeholder: str = DEFAULT_PLACEHOLDER) -> str:
    if not text:
        return text or ""
    for p in patterns or ():
        rx = _compile(p)
        if rx is None:
            continue
        has_secret = "secret" in rx.groupindex

        def _sub(m: re.Match) -> str:
            if has_secret and m.start("secret") >= 0:
                s, e = m.start("secret") - m.start(), m.end("secret") - m.start()
                if e <= s:
                    return m.group(0)
                g = m.group(0)
                return g[:s] + placeholder + g[e:]
            return placeholder

        text = rx.sub(_sub, text)
    return text
