"""Arranque del daemon con la sesión de Windows (carpeta Inicio del usuario; sin admin)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from evidencelogger import config

VBS_NAME = "EvidenceLogger.vbs"


def startup_dir() -> Path:
    appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def pythonw_path(python: str | None = None) -> str:
    exe = Path(python or sys.executable)
    w = exe.with_name("pythonw.exe")
    return str(w if w.exists() else exe)


def daemon_args(python: str | None = None) -> list[str]:
    return [pythonw_path(python), "-m", "evidencelogger", "daemon", "run"]


def daemon_cmd_line(python: str | None = None) -> str:
    a = daemon_args(python)
    return f'"{a[0]}" ' + " ".join(a[1:])


def _vbs_str(s: str) -> str:
    return '"' + s.replace('"', '""') + '"'


def render_vbs(root: Path | str, python: str | None = None) -> str:
    return "\r\n".join([
        "' EvidenceLogger: arranca el daemon oculto al iniciar sesion (generado por evlog install).",
        "' Se elimina con `evlog uninstall`.",
        'Set sh = CreateObject("WScript.Shell")',
        f'sh.Environment("Process")("EVLOG_ROOT") = {_vbs_str(str(root))}',
        f"sh.Run {_vbs_str(daemon_cmd_line(python))}, 0, False",
        "",
    ])


def write_daemon_cmd(python: str | None = None, dry_run: bool = False) -> Path:
    p = config.state_dir() / "daemon_cmd"
    if not dry_run:
        config.ensure_dirs()
        p.write_text(daemon_cmd_line(python) + "\n", encoding="utf-8")
    return p


def install_startup(root: Path | str, sdir: Path | None = None, python: str | None = None,
                    dry_run: bool = False) -> Path:
    p = Path(sdir or startup_dir()) / VBS_NAME
    if not dry_run:
        p.parent.mkdir(parents=True, exist_ok=True)
        # UTF-16 con BOM: Windows Script Host lo lee correctamente con rutas no ASCII.
        p.write_text(render_vbs(root, python), encoding="utf-16")
    return p


def uninstall_startup(sdir: Path | None = None, dry_run: bool = False) -> bool:
    p = Path(sdir or startup_dir()) / VBS_NAME
    if p.exists():
        if not dry_run:
            p.unlink()
        return True
    return False
