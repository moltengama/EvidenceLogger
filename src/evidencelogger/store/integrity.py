"""Hash encadenado por sesión.

hash = sha256(prev_hash + json_canónico{session_id, seq, cmd, start, end, exit_code, sha256(output_text)})

`prev_hash` del primer comando indexado de una sesión es "" (cadena vacía). Se calcula sobre
el comando y la salida ORIGINALES (sin redactar ni truncar), de modo que puede recalcularse
re-parseando los archivos crudos de la sesión.
"""

from __future__ import annotations

import hashlib
import json
from typing import Iterable

GENESIS = ""


def sha256_text(s: str | None) -> str:
    return hashlib.sha256((s or "").encode("utf-8", errors="surrogatepass")).hexdigest()


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def command_hash(prev_hash: str, session_id: str, seq: int, cmd: str, start, end,
                 exit_code, output_text: str | None) -> str:
    payload = canonical({
        "session_id": session_id,
        "seq": int(seq),
        "cmd": cmd or "",
        "start": start,
        "end": end,
        "exit_code": exit_code,
        "output_sha256": sha256_text(output_text),
    })
    return hashlib.sha256(((prev_hash or "") + payload).encode("utf-8", errors="surrogatepass")).hexdigest()


def verify_chain(rows: Iterable[dict]) -> list[str]:
    """Comprueba continuidad prev_hash/hash de una lista ordenada por seq de UNA sesión.

    Devuelve una lista de errores (vacía si la cadena es coherente).
    """
    errors = []
    prev = GENESIS
    for r in rows:
        if (r.get("prev_hash") or "") != prev:
            errors.append(f"{r.get('session_id')}#{r.get('seq')}: prev_hash no encadena")
        prev = r.get("hash") or ""
    return errors


def recompute_chain(session_id: str, commands: Iterable) -> list[dict]:
    """Recalcula la cadena para comandos ParsedCommand-like (ordenados por seq)."""
    out = []
    prev = GENESIS
    for c in commands:
        h = command_hash(prev, session_id, c.seq, c.cmd, c.start, c.end, c.exit_code, c.output_text)
        out.append({"session_id": session_id, "seq": int(c.seq), "hash": h, "prev_hash": prev})
        prev = h
    return out
