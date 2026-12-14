import os
import pytest
from pathlib import Path

from evlog_testutil import evroot  # noqa: F401

from evidencelogger.install import profiles, run_install, run_uninstall, startup
from evidencelogger.install.profiles import (END, START, LocalFS, apply_target, decode_wsl_list, has_block,
                                             insert_block, remove_block, render_ps_block, render_sh_block)


class FakeWslFS(LocalFS):
    """Simula el $HOME de una distro en una carpeta temporal."""

    homes: dict = {}

    def __init__(self, distro):
        self.distro = distro
        self.label = f"wsl:{distro}"
        self.home = self.homes[distro]

    def _p(self, path):
        return str(self.home / path)

    def read(self, path):
        return super().read(self._p(path))

    def write(self, path, text, bom=False):
        super().write(self._p(path), text.replace("\r\n", "\n"), False)

    def backup(self, path):
        return super().backup(self._p(path))


def test_block_insert_remove_idempotent():
    blk = render_sh_block("/mnt/c/Users/x/EvidenceLogger")
    orig = "alias ll='ls -l'\nexport A=1"
    t1 = insert_block(orig, blk)
    assert t1.count(START) == 1 and t1.startswith("alias ll")
    assert insert_block(t1, blk) == t1
    t2 = insert_block(t1, blk.replace("x/Evid", "y/Evid"))
    assert t2.count(START) == 1 and "/Users/y/" in t2
    back = remove_block(t2)
    assert not has_block(back) and back.rstrip("\n") == orig
    assert remove_block(back) == back


def test_ps_block_crlf_and_quotes():
    blk = render_ps_block(r"C:\Users\o'neil\EvidenceLogger")
    assert r"'C:\Users\o''neil\EvidenceLogger'" in blk
    t = insert_block("Set-Alias g git\r\n", blk)
    assert t.startswith("Set-Alias g git\r\n" + START)
    assert all(line.endswith("\r") or line == "" for line in t.split("\n")[:-1])


def test_decode_wsl_list():
    raw = "Ubuntu\r\ndocker-desktop\r\nDebian\r\n".encode("utf-16-le")
    assert decode_wsl_list(raw) == ["Ubuntu", "Debian"]
    assert decode_wsl_list(b"Ubuntu\n") == ["Ubuntu"]


def test_install_uninstall_roundtrip(evroot, tmp_path):
    ps51 = tmp_path / "Docs" / "WindowsPowerShell" / "profile.ps1"
    ps51.parent.mkdir(parents=True)
    ps51.write_bytes(b"\xef\xbb\xbfSet-Alias g git\r\n")
    ps7 = tmp_path / "OneDrive" / "Documents" / "PowerShell" / "profile.ps1"  # no existe aún
    ubuntu = tmp_path / "wsl-ubuntu"
    ubuntu.mkdir()
    (ubuntu / ".bashrc").write_text("export PATH=$PATH:~/bin\n", encoding="utf-8")
    (ubuntu / ".zshrc").write_text("# zsh\n", encoding="utf-8")
    debian = tmp_path / "wsl-debian"
    debian.mkdir()
    FakeWslFS.homes = {"Ubuntu": ubuntu, "Debian": debian}
    hooks_src = tmp_path / "pkg_hooks"
    hooks_src.mkdir()
    (hooks_src / "evlog.ps1").write_bytes(b"# ps\r\n")
    (hooks_src / "evlog.bash").write_bytes(b"echo a\r\necho b\r\n")
    (hooks_src / "evlog.zsh").write_bytes(b"echo z\r\n")
    sdir = tmp_path / "Startup"
    kw = dict(ps_paths={"powershell": str(ps51), "pwsh": str(ps7)}, distros=["Ubuntu", "Debian"],
              startup_dir=sdir, fs_factory=FakeWslFS, hooks_src=hooks_src, native=False)

    dry = run_install(dry_run=True, **kw)
    assert not (sdir / startup.VBS_NAME).exists() and not has_block(ps51.read_text(encoding="utf-8-sig"))
    assert any(a == "would-add" for _, a in dry)

    rep = dict((k, v) for k, v in run_install(**kw))
    assert rep[f"local:{ps51}"] == "added" and rep[f"local:{ps7}"] == "created"
    assert rep["wsl:Debian:.zshrc"].startswith("skip")
    t51 = ps51.read_bytes()
    assert t51.startswith(b"\xef\xbb\xbf") and b"$env:EVLOG_ROOT = '" + str(evroot).encode() + b"'" in t51
    assert (ps51.parent / "profile.ps1.bak").read_bytes() == b"\xef\xbb\xbfSet-Alias g git\r\n"
    assert ps7.read_bytes().startswith(b"\xef\xbb\xbf")
    bashrc = (ubuntu / ".bashrc").read_text(encoding="utf-8")
    from evidencelogger import config
    assert f"export EVLOG_ROOT='{config.windows_to_wsl_path(evroot)}'" in bashrc and "evlog.bash" in bashrc
    assert "evlog.zsh" in (ubuntu / ".zshrc").read_text(encoding="utf-8")
    assert (debian / ".bashrc").exists() and not (debian / ".zshrc").exists()
    # hooks copiados, bash/zsh con LF
    assert (evroot / "hooks" / "evlog.bash").read_bytes() == b"echo a\necho b\n"
    assert (evroot / "hooks" / "evlog.ps1").read_bytes() == b"# ps\r\n"
    # arranque
    vbs = (sdir / startup.VBS_NAME).read_text(encoding="utf-16")
    assert "daemon run" in vbs and str(evroot) in vbs and ", 0, False" in vbs
    assert "evidencelogger daemon run" in (evroot / "state" / "daemon_cmd").read_text(encoding="utf-8")

    # idempotente
    again = dict(run_install(**kw))
    assert again[f"local:{ps51}"] == "unchanged" and again["wsl:Ubuntu:.bashrc"] == "unchanged"
    assert ps51.read_text(encoding="utf-8-sig").count(START) == 1

    # uninstall
    un = dict(run_uninstall(**kw))
    assert un[f"local:{ps51}"] == "removed"
    assert ps51.read_bytes() == b"\xef\xbb\xbfSet-Alias g git\r\n"
    assert (ubuntu / ".bashrc").read_text(encoding="utf-8") == "export PATH=$PATH:~/bin\n"
    assert (ubuntu / ".zshrc").read_text(encoding="utf-8") == "# zsh\n"
    assert not (sdir / startup.VBS_NAME).exists()
    assert not (evroot / "hooks" / "evlog.bash").exists()
    assert not (evroot / "state" / "daemon_cmd").exists()
    assert (evroot / "sessions").is_dir()  # datos intactos


def test_apply_target_unchanged_without_block_file(tmp_path):
    p = tmp_path / "x.rc"
    t = profiles.Target("bash", str(p), LocalFS(), render_sh_block("/r"), create=False)
    assert apply_target(t).startswith("skip") and not p.exists()


def test_startup_paths(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    assert startup.startup_dir() == tmp_path / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    line = startup.daemon_cmd_line(str(tmp_path / "python.exe"))
    assert line.endswith("-m evidencelogger daemon run")
    assert END in render_ps_block(Path("C:/x"))


def test_install_native_linux(tmp_path, monkeypatch):
    evroot = tmp_path / "data"
    monkeypatch.setenv("EVLOG_ROOT", str(evroot))
    home = tmp_path / "home"
    home.mkdir()
    (home / ".bashrc").write_text("alias ll='ls -l'\n", encoding="utf-8")
    hooks_src = tmp_path / "pkg_hooks"
    hooks_src.mkdir()
    (hooks_src / "evlog.bash").write_bytes(b"echo a\n")
    sdir = tmp_path / "AppData" / "Startup"
    kw = dict(native=True, home=home, startup_dir=sdir, hooks_src=hooks_src)

    rep = dict(run_install(**kw))
    assert rep[f"local:{home / '.bashrc'}"] == "added"
    assert rep[f"local:{home / '.zshrc'}"].startswith("skip")
    assert not any("powershell" in k or k.startswith("wsl:") for k in rep)
    assert not sdir.exists()  # sin .vbs fuera de Windows
    bashrc = (home / ".bashrc").read_text(encoding="utf-8")
    assert f"export EVLOG_ROOT='{evroot}'" in bashrc and "evlog.bash" in bashrc

    # Un .vbs de una versión anterior se limpia en uninstall.
    sdir.mkdir(parents=True)
    (sdir / startup.VBS_NAME).write_text("x", encoding="utf-16")
    un = dict(run_uninstall(**kw))
    assert un[f"local:{home / '.bashrc'}"] == "removed"
    assert (home / ".bashrc").read_text(encoding="utf-8") == "alias ll='ls -l'\n"
    assert not (sdir / startup.VBS_NAME).exists()


@pytest.mark.skipif(os.name == "nt", reason="ruta por defecto de Linux/macOS")
def test_default_root_linux_not_home_evidencelogger(monkeypatch, tmp_path):
    from evidencelogger import config
    monkeypatch.delenv("EVLOG_ROOT", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    assert config.root() == tmp_path / "xdg" / "evidencelogger"
