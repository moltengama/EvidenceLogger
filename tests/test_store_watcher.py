import json
import os

from evlog_testutil import cmd_event, evroot, store, write_session  # noqa: F401

from evidencelogger.daemon.watcher import Watcher


def test_watcher_ingests_and_detects_changes(evroot, store):
    events = []
    w = Watcher(store, lambda e, d: events.append((e, d)))
    d = write_session(evroot, events=[cmd_event(1, "id"), cmd_event(2, "whoami")])
    assert w.scan_once() == 1
    assert store.counts()["commands"] == 2
    assert {e for e, _ in events} == {"session", "command"}
    events.clear()
    assert w.scan_once() == 0 and events == []
    with open(d / "cmds.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(cmd_event(3, "ls -la")) + "\n")
        f.write(json.dumps({"t": "mark", "seq": None, "note": "n", "finding": "F1", "ts": "x"}) + "\n")
    os.utime(d / "cmds.jsonl", None)
    assert w.scan_once() == 1
    kinds = [e for e, _ in events]
    assert "finding" in kinds and kinds.count("command") == 1
    c = [x for x in store.list_commands() if x["seq"] == 3][0]
    assert c["evidence"] and c["finding_id"]


def test_watcher_tolerates_broken_session(evroot, store):
    bad = evroot / "sessions" / "2026-11-29" / "broken"
    bad.mkdir(parents=True)
    (bad / "session.json").write_text("{not json", encoding="utf-8")
    write_session(evroot, events=[cmd_event(1, "id")])
    w = Watcher(store)
    assert w.scan_once() == 1
    assert str(bad) in w.errors
    # Signatures persisten: un watcher nuevo no re-ingiere
    assert Watcher(store).scan_once() == 0


def test_pause_events_skip_commands(evroot, store):
    write_session(evroot, events=[cmd_event(1, "id"), {"t": "pause", "ts": "x"}, cmd_event(2, "secret"),
                                  {"t": "resume", "ts": "y"}, cmd_event(3, "ls"), {"t": "exit", "ts": "z"}])
    Watcher(store).scan_once()
    assert sorted(c["seq"] for c in store.list_commands()) == [1, 3]
    assert store.list_sessions()[0]["closed"] is True


def test_history_ingest(evroot, store, tmp_path, monkeypatch):
    from evidencelogger import config
    from evidencelogger.store import compat
    monkeypatch.setattr(compat, "_read_history", None)
    h = tmp_path / ".bash_history"
    h.write_text("ls\nid\n", encoding="utf-8")
    cfg = config.load_config()
    cfg["history_sources"] = [{"path": str(h), "kind": "bash", "project": "hist"}]
    config.save_config(cfg)
    w = Watcher(store)
    assert w.ingest_history() == 2
    assert w.ingest_history() == 0
    with open(h, "a", encoding="utf-8") as f:
        f.write("whoami\n")
    assert w.ingest_history() == 1
    rows = store.list_commands(project="hist")
    assert [r["cmd"] for r in rows] == ["whoami", "id", "ls"] and rows[0]["source"] == "history"
    from evidencelogger.store.integrity import verify_chain
    assert verify_chain(store.session_chain(rows[0]["session_id"])) == []
