from pathlib import Path

from evidencelogger.ingest import termclean, typescript
from evidencelogger.ingest.ansi import ansi_to_html, strip_ansi
from evidencelogger.ingest.termclean import ALT_SCREEN_PLACEHOLDER, clean

FIX = Path(__file__).parent / "fixtures" / "sessions"


def test_plain_fast_path():
    assert clean("a  \nb\n\n") == ("a\nb", "a\nb")
    assert clean(b"x\n") == ("x", "x")
    assert clean("") == ("", "")


def test_cr_progress_bar_and_backspace():
    t, _ = clean("10%\r50%\r100%\r\ndone\r\n")
    assert t == "100%\ndone"
    t, _ = clean("abc\b\bX\n")
    assert t == "aXc"


def test_erase_line_and_cursor_moves():
    t, _ = clean("hello world\r\x1b[Kbye\n")
    assert t == "bye"
    t, _ = clean("abcdef\x1b[3D\x1b[KXY\n")
    assert t == "abcXY"
    t, _ = clean("ab\x1b[5Gc\n")
    assert t == "ab  c"
    t, _ = clean("abcdef\r\x1b[2P\n")
    assert t == "cdef"


def test_sgr_preserved_only_in_ansi():
    t, a = clean("\x1b[1;31mERR\x1b[0m ok\x1b]0;title\x07\n")
    assert t == "ERR ok"
    assert a == "\x1b[1;31mERR\x1b[0m ok"


def test_osc_markers_and_bracketed_paste_removed():
    raw = "\x1b[?2004l\r\x1b]6973;evlog;S;1\x07\x1b]133;C\x07hola\r\n"
    assert clean(raw)[0] == "hola"


def test_alt_screen_omitted():
    raw = "antes\r\n\x1b[?1049h\x1b[H\x1b[2Jvim stuff\x1b[10;1H~\x1b[?1049ldespues\r\n"
    t, _ = clean(raw)
    assert t.split("\n") == ["antes", ALT_SCREEN_PLACEHOLDER, "despues"]


def test_tabs_expand():
    assert clean("a\tb\n")[0] == "a       b"


def test_real_typescript_segments():
    raw = (FIX / "bash_wsl" / "typescript.raw").read_bytes()
    segs = typescript.split_markers(raw)
    assert segs.exits[2] == 2               # ls /noexiste
    assert 1 in segs.segments and 7 in segs.segments
    text, ansi = termclean.clean(segs.segments[1])
    assert text.startswith("hola\n")
    # bash emite S sin E para comandos ev*; manda el último S antes de E
    assert b"S;3" in raw and clean(segs.segments[3])[0].startswith("comillas")


def test_ansi_to_html_classes_and_escape():
    h = ansi_to_html("\x1b[31m<rojo>\x1b[0m & \x1b[1;94mX\x1b[0m")
    assert h == '<span class="ansi-fg-1">&lt;rojo&gt;</span> &amp; <span class="ansi-fg-12 ansi-bold">X</span>'


def test_ansi_to_html_256_truecolor_bg_inverse():
    h = ansi_to_html("\x1b[38;5;208ma\x1b[48;2;1;2;3mb\x1b[0m")
    assert '<span style="color:#ff8700">a</span>' in h
    assert 'style="color:#ff8700;background-color:#010203"' in h
    h = ansi_to_html("\x1b[38;5;3mx\x1b[0m")
    assert 'class="ansi-fg-3"' in h
    h = ansi_to_html("\x1b[7mi\x1b[27m")
    assert 'ansi-inverse' in h and 'ansi-fg-inverse' in h and 'ansi-bg-inverse' in h
    h = ansi_to_html("\x1b[33;44;4;3;9;2mz")
    for cls in ("ansi-fg-3", "ansi-bg-4", "ansi-underline", "ansi-italic", "ansi-strike", "ansi-dim"):
        assert cls in h
    assert h.endswith("</span>")


def test_ansi_to_html_drops_other_escapes():
    assert ansi_to_html("a\x1b[2Kb\x1b]0;t\x07c\x07") == "abc"
    assert strip_ansi("\x1b[31ma\x1b[0m\x1b[?25l") == "a"
