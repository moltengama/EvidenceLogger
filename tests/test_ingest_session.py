"""parse_session sobre sesiones REALES generadas ejecutando los hooks (tests/fixtures/sessions/*).

- bash_wsl: WSL Ubuntu 24.04, bash 5.2.21, util-linux script 2.39.3, conducida por un pty real.
- ps51_interactive: Windows PowerShell 5.1.26100 en consola conhost real (teclas enviadas con SendKeys).
- ps51_autorun: igual, con EVLOG_PS_AUTORUN=1 (los nativos pasan por evrun).
"""

import json
import shutil
from pathlib import Path

import pytest

from evidencelogger.ingest.session import parse_session

FIX = Path(__file__).parent / "fixtures" / "sessions"


def cmd_by_text(ps, text):
    return [c for c in ps.commands if c.cmd == text]


# --------------------------------------------------------------------------- bash

def test_bash_meta_and_flags():
    ps = parse_session(FIX / "bash_wsl")
    assert ps.meta["shell"] == "bash"
    assert ps.meta["capture"] == "script"
    assert ps.meta["os"] == "wsl"
    assert ps.session_id.startswith("bash-")
    assert ps.closed is True
    assert ps.paused_seqs == set()
    assert [c.seq for c in ps.commands] == list(range(1, len(ps.commands) + 1))


def test_bash_first_line_segmented():
    ps = parse_session(FIX / "bash_wsl")
    c = ps.commands[0]
    assert c.cmd == "echo hola; ls /; false; printf '\\e[31mrojo\\e[0m\\n'"
    assert c.exit_code == 0 and c.ok is True          # el último comando de la línea (printf) da 0
    lines = c.output_text.split("\n")
    assert lines[0] == "hola"
    assert any("bin" in ln and "lib" in ln for ln in lines)   # salida de ls /
    assert lines[-1] == "rojo"
    assert "\x1b" not in c.output_text
    assert "\x1b[31mrojo\x1b[0m" in c.output_ansi
    # sin restos del prompt ni de los marcadores
    assert "[REC]" not in c.output_text and "6973" not in c.output_ansi
    assert c.start.startswith("2026-") and c.start_epoch <= c.end_epoch
    assert c.cwd.endswith("/home")


def test_bash_exit_codes_and_texts():
    ps = parse_session(FIX / "bash_wsl")
    ls = cmd_by_text(ps, "ls /noexiste")[0]
    assert ls.exit_code == 2 and ls.ok is False
    assert "No such file or directory" in ls.output_text
    subs = cmd_by_text(ps, "(exit 7)")
    assert len(subs) == 2 and all(c.exit_code == 7 and c.output_text == "" for c in subs)
    sl = cmd_by_text(ps, "sleep 1.2")[0]
    assert 1150 <= sl.duration_ms <= 3000
    loop = cmd_by_text(ps, "for i in 1 2; do echo linea $i; done")[0]
    assert loop.output_text == "linea 1\nlinea 2"
    cr = cmd_by_text(ps, "printf 'abc\\rXY\\n'")[0]
    assert cr.output_text == "XYc"                     # \r interpretado como un terminal
    q = cmd_by_text(ps, 'echo "comillas \\"x\\" y barra \\ fin"')[0]
    assert q.output_text == 'comillas "x" y barra \\ fin'


def test_bash_pause_and_ev_commands_not_recorded():
    ps = parse_session(FIX / "bash_wsl")
    texts = [c.cmd for c in ps.commands]
    assert not any(t.startswith(("evmark", "evpause", "evresume", "evstatus")) for t in texts)
    assert "echo secreto" not in texts                 # ejecutado con evpause activo
    assert not any("secreto" in c.output_text for c in ps.commands)


def test_bash_marks_resolved():
    ps = parse_session(FIX / "bash_wsl")
    m1, m2 = ps.marks
    assert m1["seq"] == cmd_by_text(ps, "ls /noexiste")[0].seq
    assert m1["note"] == "prueba de marca" and m1["finding"] == "SQLi login"
    # "printf ...; echo marcame; evmark dentro de linea" -> la marca apunta al propio comando
    inline = [c for c in ps.commands if "evmark dentro de linea" in c.cmd][0]
    assert m2["seq"] == inline.seq
    assert "marcame" in inline.output_text


def test_bash_leading_space_command_still_recorded():
    # HISTCONTROL=ignoreboth: no entra en el historial, se usa el primer comando simple
    ps = parse_session(FIX / "bash_wsl")
    c = cmd_by_text(ps, "echo con espacio delante")[0]
    assert c.output_text == "con espacio delante"


# --------------------------------------------------------------------------- PowerShell 5.1

def test_ps_meta():
    ps = parse_session(FIX / "ps51_interactive")
    assert ps.meta["shell"] == "powershell"
    assert ps.meta["capture"] == "ps-transcript"
    assert ps.meta["shell_version"].startswith("5.1")
    assert ps.meta["project"] == "cliente-x"            # evento project
    assert ps.closed is True


def test_ps_outputs_matched_to_commands():
    ps = parse_session(FIX / "ps51_interactive")
    d = {c.cmd: c for c in ps.commands}
    assert d["Get-Date -Format o"].output_text.startswith("2026-11-29T")
    assert d["whoami"].output_text.strip() != ""
    assert d['Write-Output "linea1"; Write-Output "linea2"'].output_text == "linea1\nlinea2"
    gi = d["Get-Item C:\\noexiste"]
    assert gi.ok is False and gi.exit_code == 1 and "noexiste" in gi.output_text
    ex = d["cmd /c exit 3"]
    assert ex.exit_code == 3 and ex.ok is False
    # cmd /c echo escribe con WriteConsole: Windows PowerShell 5.1 no lo transcribe
    assert d["cmd /c echo hola-cmd"].output_text == ""
    # evrun lo arregla (y el texto del comando se guarda sin el prefijo evrun)
    assert d["cmd /c echo hola-evrun"].output_text == "hola-evrun"
    assert d['Write-Host "acentos: canción ñ" -ForegroundColor Green'].output_text == "acentos: canción ñ"
    # salida de nativo pasada por el pipeline (Select-Object) sí queda; sin líneas vacías ni prompt
    assert d["ipconfig | Select-Object -First 4"].output_text.startswith("Configuración IP de Windows")
    # tiempo del hook en el prompt (Measure-Command { prompt }) < 100 ms
    ms = float(d["(Measure-Command { prompt }).TotalMilliseconds"].output_text.replace(",", "."))
    assert ms < 100
    for c in ps.commands:
        assert "[REC]" not in c.output_text
        assert "Hora de inicio del comando" not in c.output_text


def test_ps_pause_and_marks():
    ps = parse_session(FIX / "ps51_interactive")
    texts = [c.cmd for c in ps.commands]
    assert 'Write-Output "secreto"' not in texts
    assert not any("secreto" in c.output_text for c in ps.commands)
    assert len(ps.marks) == 1
    m = ps.marks[0]
    assert m["finding"] == "Hallazgo X" and m["note"] == "prueba de marca"
    assert [c for c in ps.commands if c.seq == m["seq"]][0].cmd.startswith("Write-Output")


def test_ps_autorun_captures_native_output():
    ps = parse_session(FIX / "ps51_autorun")
    d = {}
    for c in ps.commands:
        d.setdefault(c.cmd, c)
    assert d["whoami"].output_text.strip() != ""
    assert d["hostname"].output_text.strip() != ""
    assert "127.0.0.1" in d["ping -n 1 127.0.0.1"].output_text
    assert "127.0.0.1" in d["nslookup localhost 127.0.0.1"].output_text
    assert d["cmd /c exit 4"].exit_code == 4
    assert d["Get-Date -Format yyyy"].output_text == "2026"


# --------------------------------------------------------------------------- robustez

def test_idempotent_and_partial_lines(tmp_path):
    src = FIX / "bash_wsl"
    dst = tmp_path / "s"
    shutil.copytree(src, dst)
    a = parse_session(dst)
    b = parse_session(dst)
    assert [(c.seq, c.output_text) for c in a.commands] == [(c.seq, c.output_text) for c in b.commands]
    # una línea a medio escribir al final no rompe nada
    with open(dst / "cmds.jsonl", "ab") as f:
        f.write(b'{"t":"cmd","seq":99,"cmd":"incomp')
    c = parse_session(dst)
    assert len(c.commands) == len(a.commands)


def test_mark_null_seq_and_project(tmp_path):
    d = tmp_path / "s"
    d.mkdir()
    (d / "session.json").write_text(json.dumps({"v": 1, "session_id": "bash-h-1", "shell": "bash",
                                                "capture": "script", "transcript": "typescript.raw",
                                                "project": "a"}), encoding="utf-8")
    ev = [
        {"t": "mark", "seq": None, "note": "antes", "finding": None, "ts": "x"},
        {"t": "cmd", "seq": 1, "cmd": "id", "start": "2026-11-29T10:00:00.000-05:00",
         "end": "2026-11-29T10:00:01.000-05:00", "exit": 0, "ok": True, "cwd": "/"},
        {"t": "pause", "ts": "x"},
        {"t": "cmd", "seq": 2, "cmd": "pw", "start_epoch": 5.0, "end_epoch": 6.0, "exit": 1, "cwd": "/"},
        {"t": "resume", "ts": "x"},
        {"t": "mark", "seq": None, "note": "n", "finding": "F", "ts": "x"},
        {"t": "project", "name": "b", "ts": "x"},
    ]
    (d / "cmds.jsonl").write_text("\n".join(json.dumps(e) for e in ev) + "\n", encoding="utf-8")
    (d / "typescript.raw").write_bytes(b"x\x1b]6973;evlog;S;1\x07uid=0\r\n\x1b]6973;evlog;E;1;0\x07$ ")
    ps = parse_session(d)
    assert ps.meta["project"] == "b"
    assert ps.marks[0]["seq"] is None and ps.marks[1]["seq"] == 2
    assert ps.paused_seqs == {2}
    assert ps.commands[0].output_text == "uid=0"
    assert ps.commands[0].start_epoch is not None and ps.commands[0].duration_ms == 1000
    assert ps.commands[1].ok is False and ps.commands[1].duration_ms == 1000
    assert ps.closed is False


def test_missing_session_json(tmp_path):
    with pytest.raises(FileNotFoundError):
        parse_session(tmp_path)
