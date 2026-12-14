"""Rutas y configuración compartidas por todos los módulos.

Raíz de datos (EVLOG_ROOT, por defecto %USERPROFILE%\\EvidenceLogger):

    <root>/
      config.json                 configuración editable (ver DEFAULT_CONFIG)
      state/project               nombre del proyecto activo (texto plano, lo leen los hooks)
      state/paused                si existe -> no se graban ventanas nuevas ni comandos
      state/token                 token de la API local (lo crea el daemon)
      state/daemon.pid            PID del daemon
      hooks/                      copia instalada de los hooks (los perfiles apuntan aquí)
      sessions/<YYYY-MM-DD>/<session_id>/   una carpeta por ventana
          session.json  cmds.jsonl  transcript.txt | typescript.raw + typescript.timing
      db/evidence.db              índice SQLite (reconstruible desde sessions/)
      exports/                    informes generados
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

DEFAULT_PORT = 8765
DEFAULT_PROJECT = "default"

DEFAULT_CONFIG: dict = {
    "port": DEFAULT_PORT,
    # Patrones regex de redacción aplicados a comandos y salidas al indexar/exportar.
    # El grupo con nombre "secret" (si existe) es lo que se reemplaza; si no, el match entero.
    "redact_patterns": [
        r"(?i)(?:-p|--pass(?:word)?|-pass|--secret|--token|--api-key)[ =](?P<secret>\S+)",
        r"(?i)(?:authorization|x-api-key|cookie):\s*(?P<secret>[^\r\n]+)",
        r"(?i)(?:password|passwd|pwd|token|secret|api_key|apikey)\s*[=:]\s*(?P<secret>[^\s&\"']+)",
        r"(?i)bearer\s+(?P<secret>[A-Za-z0-9\-._~+/]+=*)",
    ],
    "redact_placeholder": "[REDACTED]",
    # Tamaño máximo de salida que se guarda en la BD por comando (el raw completo queda en disco).
    "max_output_bytes": 1_000_000,
    # Minutos sin actividad para considerar una sesión "inactiva" en el dashboard.
    "live_minutes": 15,
    # Archivos de history para la ingesta de respaldo ("solo comando").
    "history_sources": [],
}

_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


def safe_name(name: str) -> str:
    """Normaliza un nombre de proyecto para usarlo en archivos."""
    name = _SAFE_NAME.sub("-", name.strip()).strip("-.")
    return name or DEFAULT_PROJECT


def root() -> Path:
    env = os.environ.get("EVLOG_ROOT")
    if env:
        return Path(env)
    if os.name == "nt":
        return Path(os.environ.get("USERPROFILE") or Path.home()) / "EvidenceLogger"
    # Linux/macOS: fuera de $HOME/EvidenceLogger, que suele ser donde se clona el repo.
    xdg = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(xdg) / "evidencelogger"


def state_dir() -> Path:
    return root() / "state"


def sessions_dir() -> Path:
    return root() / "sessions"


def hooks_dir() -> Path:
    return root() / "hooks"


def db_path() -> Path:
    return root() / "db" / "evidence.db"


def exports_dir() -> Path:
    return root() / "exports"


def ensure_dirs() -> None:
    for d in (state_dir(), sessions_dir(), hooks_dir(), db_path().parent, exports_dir()):
        d.mkdir(parents=True, exist_ok=True)


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    p = root() / "config.json"
    if p.exists():
        try:
            cfg.update(json.loads(p.read_text(encoding="utf-8-sig")))
        except (OSError, ValueError):
            pass
    return cfg


def save_config(cfg: dict) -> None:
    ensure_dirs()
    (root() / "config.json").write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")


def active_project() -> str:
    p = state_dir() / "project"
    try:
        name = p.read_text(encoding="utf-8-sig").strip()
    except OSError:
        name = ""
    return safe_name(name) if name else DEFAULT_PROJECT


def set_active_project(name: str) -> str:
    ensure_dirs()
    name = safe_name(name)
    # Sin BOM y sin salto final: lo leen bash y PowerShell.
    (state_dir() / "project").write_bytes(name.encode("utf-8"))
    return name


def is_paused() -> bool:
    return (state_dir() / "paused").exists()


def set_paused(paused: bool) -> None:
    ensure_dirs()
    p = state_dir() / "paused"
    if paused:
        p.write_text("1", encoding="utf-8")
    elif p.exists():
        p.unlink()


def windows_to_wsl_path(p: str | Path) -> str:
    r"""C:\Users\x -> /mnt/c/Users/x"""
    s = str(p).replace("\\", "/")
    m = re.match(r"^([A-Za-z]):/(.*)$", s)
    if not m:
        return s
    return f"/mnt/{m.group(1).lower()}/{m.group(2)}"
