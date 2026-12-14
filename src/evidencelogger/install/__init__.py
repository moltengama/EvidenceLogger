"""Instalación/desinstalación (perfiles + hooks + arranque). Sin admin; reversible."""

from __future__ import annotations

import os
from pathlib import Path

from evidencelogger import config
from evidencelogger.install import profiles, startup


def _targets(root: Path, wsl: bool, ps_paths, distros, fs_factory, native: bool | None = None,
             home: Path | None = None) -> list:
    if native is None:
        native = os.name != "nt"
    if native:
        # Linux/macOS: perfiles locales de bash/zsh; ni PowerShell ni WSL.
        return profiles.local_sh_targets(root, home)
    t = profiles.ps_targets(root, ps_paths)
    if wsl:
        t += profiles.wsl_targets(root, distros, fs_factory or profiles.WslFS)
    return t


def run_install(dry_run: bool = False, wsl: bool = True, with_startup: bool = True, ps_paths: dict | None = None,
                distros: list | None = None, startup_dir: Path | None = None, fs_factory=None,
                hooks_src: Path | None = None, python: str | None = None, native: bool | None = None,
                home: Path | None = None) -> list[tuple[str, str]]:
    root = config.root()
    if native is None:
        native = os.name != "nt"
    report: list[tuple[str, str]] = []
    if not dry_run:
        config.ensure_dirs()
    copied = profiles.copy_hooks(config.hooks_dir(), hooks_src or profiles.PKG_HOOKS, dry_run)
    report.append((f"hooks -> {config.hooks_dir()}", ", ".join(copied) or "AVISO: no hay hooks en el paquete"))
    for t in _targets(root, wsl, ps_paths, distros, fs_factory, native, home):
        try:
            report.append((t.label, profiles.apply_target(t, dry_run)))
        except Exception as e:  # noqa: BLE001
            report.append((t.label, f"ERROR: {e}"))
    report.append((str(startup.write_daemon_cmd(python, dry_run)), startup.daemon_cmd_line(python)))
    # En Linux/macOS no hay carpeta Inicio: el daemon lo lanzan los hooks al abrir una terminal.
    if with_startup and not native:
        p = startup.install_startup(root, startup_dir, python, dry_run)
        report.append((str(p), "would-create" if dry_run else "created"))
    return report


def run_uninstall(dry_run: bool = False, wsl: bool = True, ps_paths: dict | None = None,
                  distros: list | None = None, startup_dir: Path | None = None, fs_factory=None,
                  hooks_src: Path | None = None, native: bool | None = None,
                  home: Path | None = None) -> list[tuple[str, str]]:
    root = config.root()
    if native is None:
        native = os.name != "nt"
    report: list[tuple[str, str]] = []
    for t in _targets(root, wsl, ps_paths, distros, fs_factory, native, home):
        try:
            report.append((t.label, profiles.revert_target(t, dry_run)))
        except Exception as e:  # noqa: BLE001
            report.append((t.label, f"ERROR: {e}"))
    sdir = Path(startup_dir or startup.startup_dir())
    if not native or (sdir / startup.VBS_NAME).exists():  # en Linux limpia el .vbs de versiones anteriores
        removed = startup.uninstall_startup(startup_dir, dry_run)
        report.append((str(sdir / startup.VBS_NAME), "removed" if removed else "unchanged"))
    dc = config.state_dir() / "daemon_cmd"
    if dc.exists():
        if not dry_run:
            dc.unlink()
        report.append((str(dc), "removed"))
    rm = profiles.remove_hooks(config.hooks_dir(), hooks_src or profiles.PKG_HOOKS, dry_run)
    report.append((f"hooks en {config.hooks_dir()}", ", ".join(rm) or "unchanged"))
    return report
