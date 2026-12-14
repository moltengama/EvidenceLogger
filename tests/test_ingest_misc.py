from pathlib import Path

from evidencelogger.config import DEFAULT_CONFIG
from evidencelogger.ingest.history import read_history
from evidencelogger.ingest.ps_transcript import match_outputs, parse_transcript, read_transcript
from evidencelogger.ingest.redact import redact

FIX = Path(__file__).parent / "fixtures"
PATS = DEFAULT_CONFIG["redact_patterns"]
PH = DEFAULT_CONFIG["redact_placeholder"]


# --------------------------------------------------------------------------- redact

def test_redact_secret_group_only():
    assert redact("mysql -u root -p S3cr3t! -h db", PATS, PH) == "mysql -u root -p [REDACTED] -h db"
    assert redact("curl -H 'Authorization: Bearer abc.def'", PATS, PH) == "curl -H 'Authorization: [REDACTED]"
    assert redact("password=hunter2&x=1", PATS, PH) == "password=[REDACTED]&x=1"
    assert redact("nada que ver", PATS, PH) == "nada que ver"


def test_redact_whole_match_and_bad_pattern():
    assert redact("AKIAABCDEFGHIJKLMNOP x", [r"AKIA[0-9A-Z]{16}", "(["], "***") == "*** x"
    assert redact("", PATS, PH) == ""
    assert redact(None, PATS, PH) == ""


# --------------------------------------------------------------------------- history

def test_bash_history_real_with_timestamps():
    p = FIX / "history" / "bash_history_ts"
    entries, off = read_history(p, "bash", 0)
    assert off == p.stat().st_size
    assert entries[0]["cmd"].startswith("echo hola; ls /")
    assert entries[0]["ts_epoch"] > 1.7e9 and entries[0]["ts"].startswith("2026-")
    again, off2 = read_history(p, "bash", off)
    assert again == [] and off2 == off


def test_bash_history_incremental_and_pending_ts(tmp_path):
    p = tmp_path / "h"
    p.write_bytes(b"ls\n#1795000000\n")
    e, off = read_history(p, "bash", 0)
    assert [x["cmd"] for x in e] == ["ls"] and e[0]["ts"] is None
    assert off == 3                          # "#epoch" sin comando no se consume
    with open(p, "ab") as f:
        f.write(b"id\nwhoami")              # "whoami" sin \n aún no se lee
    e, off = read_history(p, "bash", off)
    assert [(x["cmd"], x["ts_epoch"]) for x in e] == [("id", 1795000000.0)]
    p.write_bytes(b"x\n")                    # truncado -> vuelve a 0
    e, off = read_history(p, "bash", off)
    assert [x["cmd"] for x in e] == ["x"]


def test_psreadline_history_multiline(tmp_path):
    p = tmp_path / "ConsoleHost_history.txt"
    p.write_bytes("whoami\r\nGet-Process |`\r\n  Select -First 1\r\ncmd /c echo ñ\r\n".encode("utf-8"))
    e, off = read_history(p, "psreadline", 0)
    assert [x["cmd"] for x in e] == ["whoami", "Get-Process |\n  Select -First 1", "cmd /c echo ñ"]
    assert off == p.stat().st_size


def test_zsh_history_extended(tmp_path):
    p = tmp_path / ".zsh_history"
    p.write_bytes(b": 1795000000:0;ls -la\n: 1795000005:2;for i in 1 2; do\\\necho $i\\\ndone\nplain\n")
    e, _ = read_history(p, "zsh", 0)
    assert e[0]["cmd"] == "ls -la" and e[0]["ts_epoch"] == 1795000000.0
    assert e[1]["cmd"] == "for i in 1 2; do\necho $i\ndone"
    assert e[2]["cmd"] == "plain" and e[2]["ts"] is None


def test_history_missing_file(tmp_path):
    assert read_history(tmp_path / "nope", "bash", 7) == ([], 7)


# --------------------------------------------------------------------------- ps_transcript

def test_ps_transcript_real_structure():
    segs = read_transcript(FIX / "sessions" / "ps51_interactive" / "transcript.txt")
    cls = [s.command_line for s in segs]
    assert "whoami" in cls and "evpause" in cls and "evresume" not in cls   # evresume reabre el transcript
    assert all(s.start is not None for s in segs)
    # las cabeceras de inicio/fin de transcript (localizadas) no generan segmentos ni contenido
    assert not any("PSVersion" in "\n".join(s.lines) for s in segs)


def test_ps_transcript_english_headers_and_empty_enter():
    text = (
        "**********************\nWindows PowerShell transcript start\nStart time: 20261129101500\n"
        "PSVersion: 5.1.1\n**********************\n[REC] PS C:\\>\n"
        "**********************\nCommand start time: 20261129101501\n**********************\n"
        "PS>Get-Thing\nline 1\nline 2\n[REC] PS C:\\>\n[REC] PS C:\\>\n"
        "**********************\nCommand start time: 20261129101502\n**********************\n"
        "PS>evmark x\n[REC] PS C:\\>\n"
        "**********************\nCommand start time: 20261129101503\n**********************\n"
        "PS>foo\n>> bar\nout\n\n[PAUSE] PS C:\\>\n"
        "**********************\nWindows PowerShell transcript end\nEnd time: 20261129101509\n"
        "**********************\n"
    )
    segs = parse_transcript(text)
    assert [s.start_text for s in segs] == ["20261129101501", "20261129101502", "20261129101503"]
    out = match_outputs(segs, [{"seq": 1, "cmd": "Get-Thing"}, {"seq": 2, "cmd": "foo\nbar"},
                               {"seq": 3, "cmd": "never-ran"}])
    assert out == {1: "line 1\nline 2", 2: "out"}
