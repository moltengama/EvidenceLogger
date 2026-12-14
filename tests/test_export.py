import json
import zipfile

from evlog_testutil import cmd_event, evroot, store, write_session  # noqa: F401

from evidencelogger.daemon.watcher import Watcher
from evidencelogger.export.bundle import export_bundle, verify
from evidencelogger.export.report import build_report, fmt_duration, header_line

SID = "bash-HOST-20261129T101500-1234"


def _setup(evroot, store):
    d = write_session(evroot, events=[
        cmd_event(1, "id"),
        cmd_event(2, "mysql -u root --password=hunter2 -h 10.0.0.5", exit_code=1),
        {"t": "mark", "seq": 2, "note": "credenciales por defecto", "finding": "Credenciales débiles", "ts": "a"},
        cmd_event(3, "echo ```fence```"),
        {"t": "mark", "seq": 3, "note": None, "finding": None, "ts": "b"},
    ])
    (d / "typescript.raw").write_bytes(b"raw bytes \x1b[31mred\x1b[0m")
    Watcher(store).scan_once()
    return d


def test_report_contents(evroot, store):
    _setup(evroot, store)
    rep = build_report(store, "cliente-x", analyst="ana")
    assert len(rep.commands) == 2 and rep.session_ids == [SID]
    md = rep.md
    assert "Analista:** ana" in md and "Credenciales débiles" in md
    assert "hunter2" not in md and "[REDACTED]" in md
    assert "analyst@HOST (bash) /home/x · exit 1 · 1.50 s" in md
    assert "$ echo ```fence```" in md and "````console" in md
    assert "<style>" in rep.html and "hunter2" not in rep.html and "<script" not in rep.html.lower()
    raw = build_report(store, "cliente-x", redact=False)
    assert "hunter2" in raw.md
    allc = build_report(store, "cliente-x", evidence_only=False)
    assert len(allc.commands) == 3


def test_report_by_finding(evroot, store):
    _setup(evroot, store)
    f = store.list_findings("cliente-x")[0]
    rep = build_report(store, "cliente-x", finding_id=f["id"])
    assert [c["seq"] for c in rep.commands] == [2]


def test_header_format():
    c = {"start": "2026-11-29T10:15:00.123-05:00", "user": "u", "host": "h", "shell": "pwsh", "cwd": "C:\\x",
         "exit_code": 0, "duration_ms": 61000}
    assert header_line(c) == "[2026-11-29 10:15:00.123 -05:00] u@h (pwsh) C:\\x · exit 0 · 1m 01s"
    assert fmt_duration(250) == "250 ms"


def test_bundle_and_verify(evroot, store, tmp_path):
    _setup(evroot, store)
    r = export_bundle(store, "cliente-x")
    with zipfile.ZipFile(r["zip_path"]) as z:
        names = set(z.namelist())
        man = json.loads(z.read("manifest.json"))
    assert {"report.md", "report.html", "manifest.json", f"raw/{SID}/session.json",
            f"raw/{SID}/cmds.jsonl", f"raw/{SID}/typescript.raw"} <= names
    assert len(man["commands"]) == 2 and man["redacted"] is True
    v = verify(r["zip_path"])
    assert v["ok"], v
    assert v["commands_checked"] == 2 and v["reparsed_sessions"] == 1

    # Manipulación: cambiar un archivo crudo -> falla el sha256
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(r["zip_path"]) as zin, zipfile.ZipFile(bad, "w") as zout:
        for n in zin.namelist():
            data = zin.read(n)
            if n.endswith("cmds.jsonl"):
                data = data.replace(b"hunter2", b"hunter3")
            zout.writestr(n, data)
    v2 = verify(bad)
    assert not v2["ok"] and f"raw/{SID}/cmds.jsonl" in v2["files_bad"]
    assert v2["commands_bad"]  # el hash recalculado del comando 2 ya no coincide

    # Manipulación coherente del manifest (actualizar sha256) sigue detectándose por la cadena
    bad2 = tmp_path / "bad2.zip"
    import hashlib
    with zipfile.ZipFile(bad) as zin, zipfile.ZipFile(bad2, "w") as zout:
        m = json.loads(zin.read("manifest.json"))
        for n in zin.namelist():
            if n != "manifest.json":
                zout.writestr(n, zin.read(n))
                m["files"][n] = hashlib.sha256(zin.read(n)).hexdigest()
        zout.writestr("manifest.json", json.dumps(m))
    v3 = verify(bad2)
    assert not v3["ok"] and not v3["files_bad"] and v3["commands_bad"]


def test_export_unknown_finding(evroot, store):
    _setup(evroot, store)
    import pytest
    with pytest.raises(KeyError):
        export_bundle(store, "cliente-x", finding_id=999)
