"""Bloques marcados en perfiles de shell (PowerShell 5.1/7 y ~/.bashrc, ~/.zshrc de cada distro WSL).

Reversible e idempotente: el bloque va entre `# >>> evidencelogger >>>` y
`# <<< evidencelogger <<<`; se reemplaza si ya existe y se elimina en uninstall.
La primera vez que se modifica un archivo existente se deja una copia `<archivo>.bak`.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from evidencelogger import config

START = "# >>> evidencelogger >>>"
END = "# <<< evidencelogger <<<"
_BLOCK_RX = re.compile(r"^[ \t]*" + re.escape(START) + r".*?" + re.escape(END) + r"[ \t]*(?:\r?\n)?", re.S | re.M)
PKG_HOOKS = Path(__file__).resolve().parent.parent / "hooks"
LF_SUFFIXES = {".bash", ".zsh", ".sh"}
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


# ------------------------------------------------------------------ bloques
def render_ps_block(root: Path | str) -> str:
    r = str(root).replace("'", "''")
    return "\n".join([
        START,
        "# Generado por `evlog install`; se elimina con `evlog uninstall`.",
        f"$env:EVLOG_ROOT = '{r}'",
        "if (Test-Path -LiteralPath (Join-Path $env:EVLOG_ROOT 'hooks\\evlog.ps1')) {",
        "    . (Join-Path $env:EVLOG_ROOT 'hooks\\evlog.ps1')",
        "}",
        END,
    ])


def render_sh_block(root_wsl: str, shell: str = "bash") -> str:
    r = root_wsl.replace("'", "'\\''")
    hook = "evlog.zsh" if shell == "zsh" else "evlog.bash"
    return "\n".join([
        START,
        "# Generado por `evlog install`; se elimina con `evlog uninstall`.",
        f"export EVLOG_ROOT='{r}'",
        f'case $- in *i*) [ -f "$EVLOG_ROOT/hooks/{hook}" ] && . "$EVLOG_ROOT/hooks/{hook}" ;; esac',
        END,
    ])


def has_block(text: str) -> bool:
    return bool(_BLOCK_RX.search(text or ""))


def remove_block(text: str) -> str:
    return _BLOCK_RX.sub("", text or "")


def insert_block(text: str, block: str, newline: str | None = None) -> str:
    text = text or ""
    nl = newline or ("\r\n" if "\r\n" in text else "\n")
    blk = block.replace("\r\n", "\n").replace("\n", nl)
    m = _BLOCK_RX.search(text)
    if m:
        return text[: m.start()] + blk + nl + _BLOCK_RX.sub("", text[m.end():])
    if text and not text.endswith("\n"):
        text += nl
    return text + blk + nl


# ------------------------------------------------------------------ sistemas de archivos
class LocalFS:
    label = "local"

    def read(self, path: str) -> tuple[str, bool] | None:
        p = Path(path)
        if not p.is_file():
            return None
        b = p.read_bytes()
        bom = b.startswith(b"\xef\xbb\xbf")
        return b.decode("utf-8-sig" if bom else "utf-8", errors="surrogateescape"), bom

    def write(self, path: str, text: str, bom: bool = False) -> None:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        data = text.encode("utf-8", errors="surrogateescape")
        p.write_bytes((b"\xef\xbb\xbf" if bom else b"") + data)

    def backup(self, path: str) -> bool:
        p, b = Path(path), Path(str(path) + ".bak")
        if p.is_file() and not b.exists():
            shutil.copy2(p, b)
            return True
        return False


class WslFS:
    """Archivos de una distro WSL relativos a $HOME (vía `wsl -d <distro> --exec sh -c ...`)."""

    def __init__(self, distro: str):
        self.distro = distro
        self.label = f"wsl:{distro}"

    def _sh(self, script: str, *args: str, data: bytes | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(["wsl.exe", "-d", self.distro, "--exec", "sh", "-c", 'cd "$HOME" && ' + script,
                               "sh", *args], input=data, capture_output=True, timeout=60,
                              creationflags=NO_WINDOW)

    def read(self, path: str) -> tuple[str, bool] | None:
        r = self._sh('[ -f "$1" ] || exit 3; cat "$1"', path)
        if r.returncode == 3:
            return None
        if r.returncode != 0:
            raise OSError(f"{self.label}: no se pudo leer {path}: {r.stderr.decode(errors='replace')}")
        return r.stdout.decode("utf-8", errors="surrogateescape"), False

    def write(self, path: str, text: str, bom: bool = False) -> None:
        r = self._sh('cat > "$1"', path, data=text.replace("\r\n", "\n").encode("utf-8", errors="surrogateescape"))
        if r.returncode != 0:
            raise OSError(f"{self.label}: no se pudo escribir {path}: {r.stderr.decode(errors='replace')}")

    def backup(self, path: str) -> bool:
        r = self._sh('[ -f "$1" ] && [ ! -e "$1.bak" ] && cp -p "$1" "$1.bak" && echo y', path)
        return r.stdout.strip() == b"y"

    def home(self) -> str:
        return self._sh("pwd").stdout.decode(errors="replace").strip()


@dataclass
class Target:
    kind: str            # powershell | pwsh | bash | zsh
    path: str            # ruta absoluta (local) o relativa a $HOME (WSL)
    fs: object
    block: str
    create: bool = True  # crear el archivo si no existe
    newline: str = "\n"
    bom_new: bool = False

    @property
    def label(self) -> str:
        return f"{self.fs.label}:{self.path}"


def apply_target(t: Target, dry_run: bool = False) -> str:
    cur = t.fs.read(t.path)
    if cur is None:
        if not t.create:
            return "skip (no existe)"
        new = insert_block("", t.block, t.newline)
        if not dry_run:
            t.fs.write(t.path, new, t.bom_new)
        return "would-create" if dry_run else "created"
    text, bom = cur
    new = insert_block(text, t.block, t.newline if not text else None)
    if new == text:
        return "unchanged"
    if dry_run:
        return "would-update" if has_block(text) else "would-add"
    t.fs.backup(t.path)
    t.fs.write(t.path, new, bom)
    return "updated" if has_block(text) else "added"


def revert_target(t: Target, dry_run: bool = False) -> str:
    cur = t.fs.read(t.path)
    if cur is None:
        return "skip (no existe)"
    text, bom = cur
    if not has_block(text):
        return "unchanged"
    if not dry_run:
        t.fs.write(t.path, remove_block(text), bom)
    return "would-remove" if dry_run else "removed"


# ------------------------------------------------------------------ descubrimiento
def ps_profile_paths() -> dict[str, str]:
    """{'powershell': ruta, 'pwsh': ruta} del perfil CurrentUserAllHosts (respeta OneDrive)."""
    out = {}
    cmd = "[Console]::OutputEncoding=[Text.Encoding]::UTF8; $PROFILE.CurrentUserAllHosts"
    for kind, exe in (("powershell", "powershell.exe"), ("pwsh", "pwsh.exe")):
        path = shutil.which(exe)
        if not path:
            continue
        try:
            r = subprocess.run([path, "-NoProfile", "-NonInteractive", "-Command", cmd], capture_output=True,
                               timeout=60, creationflags=NO_WINDOW)
        except (OSError, subprocess.SubprocessError):
            continue
        p = r.stdout.decode("utf-8-sig", errors="replace").strip().splitlines()
        if r.returncode == 0 and p and p[-1].strip():
            out[kind] = p[-1].strip()
    return out


def decode_wsl_list(b: bytes) -> list[str]:
    if b"\x00" in b:
        s = b.decode("utf-16-le", errors="ignore")
    else:
        s = b.decode("utf-8", errors="ignore")
    names = [x.strip().strip("﻿").strip("\x00").strip() for x in s.splitlines()]
    return [n for n in names if n and not n.lower().startswith("docker-desktop")]


def wsl_distros() -> list[str]:
    if not shutil.which("wsl.exe"):
        return []
    try:
        r = subprocess.run(["wsl.exe", "-l", "-q"], capture_output=True, timeout=60, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return []
    return decode_wsl_list(r.stdout) if r.returncode == 0 else []


def ps_targets(root: Path, paths: dict[str, str] | None = None) -> list[Target]:
    paths = ps_profile_paths() if paths is None else paths
    blk = render_ps_block(root)
    return [Target(kind, p, LocalFS(), blk, newline="\r\n", bom_new=True) for kind, p in paths.items()]


def wsl_targets(root: Path, distros: list[str] | None = None, fs_factory=WslFS) -> list[Target]:
    distros = wsl_distros() if distros is None else distros
    root_wsl = config.windows_to_wsl_path(root)
    out = []
    for d in distros:
        fs = fs_factory(d)
        out.append(Target("bash", ".bashrc", fs, render_sh_block(root_wsl, "bash"), create=True))
        out.append(Target("zsh", ".zshrc", fs, render_sh_block(root_wsl, "zsh"), create=False))
    return out


def local_sh_targets(root: Path, home: Path | None = None) -> list[Target]:
    """Linux/macOS nativo: ~/.bashrc (se crea si falta) y ~/.zshrc (solo si existe)."""
    home = Path(home or Path.home())
    fs = LocalFS()
    return [
        Target("bash", str(home / ".bashrc"), fs, render_sh_block(str(root), "bash"), create=True),
        Target("zsh", str(home / ".zshrc"), fs, render_sh_block(str(root), "zsh"), create=False),
    ]


# ------------------------------------------------------------------ hooks
def copy_hooks(dest: Path, src: Path = PKG_HOOKS, dry_run: bool = False) -> list[str]:
    copied = []
    if not src.is_dir():
        return copied
    if not dry_run:
        dest.mkdir(parents=True, exist_ok=True)
    for f in sorted(src.iterdir()):
        if not f.is_file() or f.name.startswith(".") or f.suffix in (".pyc",):
            continue
        b = f.read_bytes()
        if f.suffix.lower() in LF_SUFFIXES:
            b = b.replace(b"\r\n", b"\n")
        if not dry_run:
            (dest / f.name).write_bytes(b)
        copied.append(f.name)
    return copied


def remove_hooks(dest: Path, src: Path = PKG_HOOKS, dry_run: bool = False) -> list[str]:
    removed = []
    names = {f.name for f in src.iterdir()} if src.is_dir() else set()
    names |= {"evlog.ps1", "evlog.bash", "evlog.zsh"}
    for n in sorted(names):
        p = dest / n
        if p.is_file():
            if not dry_run:
                p.unlink()
            removed.append(n)
    return removed


def env_has_wsl() -> bool:
    return os.name == "nt" and bool(shutil.which("wsl.exe"))
