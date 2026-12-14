from evlog_testutil import FakeSession, cmd, evroot, meta, store  # noqa: F401

from evidencelogger.store.db import fts_query, truncate_bytes
from evidencelogger.store.integrity import recompute_chain, verify_chain


def _ingest(store, cmds, marks=(), paused=(), sid="bash-HOST-20261129T101500-1234", project="cliente-x"):
    ps = FakeSession(meta=meta(sid, project), commands=list(cmds), marks=list(marks), paused_seqs=set(paused))
    return store.ingest_parsed(f"/x/{sid}", ps)


def test_schema_wal_and_fts(store):
    assert store.conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    names = {r[0] for r in store.conn.execute("SELECT name FROM sqlite_master")}
    assert {"projects", "sessions", "commands", "findings", "ingest_state", "commands_fts"} <= names


def test_upsert_only_when_changed(store):
    r1 = _ingest(store, [cmd(1, "id"), cmd(2, "whoami", "analyst\n")])
    assert len(r1["commands"]) == 2 and r1["session_changed"]
    r2 = _ingest(store, [cmd(1, "id"), cmd(2, "whoami", "analyst\n")])
    assert r2["commands"] == [] and not r2["session_changed"]
    r3 = _ingest(store, [cmd(1, "id"), cmd(2, "whoami", "analyst\nmore\n"), cmd(3, "ls")])
    assert len(r3["commands"]) == 2
    assert store.counts()["commands"] == 3


def test_annotations_survive_reparse(store):
    _ingest(store, [cmd(1, "id", "uid=0")])
    cid = store.list_commands()[0]["id"]
    f = store.create_finding("cliente-x", "RCE")
    store.update_command(cid, evidence=True, note="mi nota", finding_id=f["id"])
    _ingest(store, [cmd(1, "id", "uid=0(root)")])
    c = store.get_command(cid)
    assert c["evidence"] and c["note"] == "mi nota" and c["finding_id"] == f["id"]
    assert c["output_text"] == "uid=0(root)"


def test_redaction_and_fts(store):
    _ingest(store, [cmd(1, "mysql -u root --password=S3cr3t! -h 10.0.0.5", "Authorization: Bearer abc.def\nok")])
    c = store.list_commands()[0]
    assert "S3cr3t" not in c["cmd_redacted"] and "[REDACTED]" in c["cmd_redacted"]
    full = store.get_command(c["id"])
    assert "abc.def" not in full["output_redacted"] and "abc.def" in full["output_text"]
    assert store.list_commands(q="mysql")
    assert store.list_commands(q="10.0.0.5")
    assert not store.list_commands(q="S3cr3t")  # el índice FTS solo contiene lo redactado
    assert store.list_commands(q='weird "quote')  == []


def test_truncation(store, monkeypatch):
    from evidencelogger import config
    cfg = config.load_config()
    cfg["max_output_bytes"] = 10
    config.save_config(cfg)
    _ingest(store, [cmd(1, "cat big", "á" * 50)])
    c = store.get_command(store.list_commands()[0]["id"])
    assert c["output_truncated"] == 1 and len(c["output_text"].encode()) <= 10
    s, t = truncate_bytes("abc", 10)
    assert (s, t) == ("abc", False)


def test_paused_not_indexed(store):
    _ingest(store, [cmd(1, "id"), cmd(2, "secret-stuff"), cmd(3, "ls")], paused={2})
    seqs = sorted(c["seq"] for c in store.list_commands())
    assert seqs == [1, 3]


def test_marks_create_finding_and_once(store):
    marks = [{"t": "mark", "seq": 2, "note": "evidencia SQLi", "finding": "SQLi login", "ts": "t1"}]
    r = _ingest(store, [cmd(1, "id"), cmd(2, "sqlmap -u x")], marks)
    assert len(r["findings"]) == 1
    c = [x for x in store.list_commands() if x["seq"] == 2][0]
    assert c["evidence"] and c["note"] == "evidencia SQLi" and c["finding_id"] == r["findings"][0]
    # Mismo título -> mismo hallazgo
    marks2 = marks + [{"t": "mark", "seq": 1, "note": None, "finding": "SQLi login", "ts": "t2"}]
    r2 = _ingest(store, [cmd(1, "id"), cmd(2, "sqlmap -u x")], marks2)
    assert r2["findings"] == [] and len(store.list_findings("cliente-x")) == 1
    # Si el analista desmarca en la UI, un re-parseo no vuelve a marcar
    store.update_command(c["id"], evidence=False)
    _ingest(store, [cmd(1, "id"), cmd(2, "sqlmap -u x", "changed")], marks2)
    assert not store.get_command(c["id"])["evidence"]


def test_hash_chain(store):
    cmds = [cmd(1, "a", "x"), cmd(2, "b", "y"), cmd(3, "c", "z")]
    _ingest(store, cmds)
    chain = store.session_chain("bash-HOST-20261129T101500-1234")
    assert verify_chain(chain) == []
    assert [r["hash"] for r in recompute_chain("bash-HOST-20261129T101500-1234", cmds)] == [r["hash"] for r in chain]
    # Cambiar la salida de 2 cambia el hash de 2 y 3
    old = {r["seq"]: r["hash"] for r in chain}
    _ingest(store, [cmd(1, "a", "x"), cmd(2, "b", "Y"), cmd(3, "c", "z")])
    new = {r["seq"]: r["hash"] for r in store.session_chain("bash-HOST-20261129T101500-1234")}
    assert old[1] == new[1] and old[2] != new[2] and old[3] != new[3]
    chain[1]["prev_hash"] = "tampered"
    assert verify_chain(chain)


def test_filters_pagination_and_projects(store):
    _ingest(store, [cmd(i, f"echo {i}") for i in range(1, 8)])
    _ingest(store, [cmd(1, "nmap 10.0.0.1")], sid="pwsh-HOST-20261129T111500-9", project="otro")
    assert {p["name"] for p in store.list_projects()} >= {"cliente-x", "otro"}
    page1 = store.list_commands(project="cliente-x", limit=3)
    page2 = store.list_commands(project="cliente-x", limit=3, before_id=page1[-1]["id"])
    assert len(page1) == 3 and len(page2) == 3 and page1[-1]["id"] > page2[0]["id"]
    assert [c["cmd"] for c in store.list_commands(project="otro")] == ["nmap 10.0.0.1"]
    assert len(store.list_commands(session="pwsh-HOST-20261129T111500-9")) == 1
    sess = store.list_sessions("cliente-x")
    assert sess[0]["commands"] == 7


def test_project_reassignment(store):
    _ingest(store, [cmd(1, "id")])
    _ingest(store, [cmd(1, "id")], project="nuevo")
    assert store.list_commands()[0]["project"] == "nuevo"


def test_findings_crud(store):
    f = store.create_finding("cliente-x", "XSS", "High", "desc")
    assert f["severity"] == "high"
    assert store.update_finding(f["id"], title="XSS reflejado")["title"] == "XSS reflejado"
    _ingest(store, [cmd(1, "curl x")])
    cid = store.list_commands()[0]["id"]
    store.update_command(cid, finding_id=f["id"])
    assert store.get_command(cid)["evidence"]  # asociar a hallazgo implica evidencia
    assert store.list_findings("cliente-x")[0]["evidence_count"] == 1
    assert store.delete_finding(f["id"])
    assert store.get_command(cid)["finding_id"] is None


def test_fts_query_builder():
    assert fts_query("nmap 10.0.0.1") == '"nmap" "10.0.0.1"*'
    assert fts_query('a"b') == '"a""b"*'
    assert fts_query("   ") == ""
