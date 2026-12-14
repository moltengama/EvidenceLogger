import json
import threading
import time

import pytest
from evlog_testutil import cmd_event, evroot, store, write_session  # noqa: F401
from fastapi.testclient import TestClient

from evidencelogger.daemon.app import create_app
from evidencelogger.daemon.events import EventBus
from evidencelogger.daemon.watcher import Watcher

BASE = "http://127.0.0.1:8765"
TOKEN = "t0k3n-test"


@pytest.fixture
def ctx(evroot, store):
    bus = EventBus()
    w = Watcher(store, bus.publish)
    app = create_app(store=store, bus=bus, watcher=w, token=TOKEN, port=8765)
    client = TestClient(app, base_url=BASE, headers={"X-Evlog-Token": TOKEN})
    write_session(evroot, events=[cmd_event(1, "id"), cmd_event(2, "curl -H 'Authorization: Bearer zzz' http://x")])
    w.scan_once()
    return client, bus, w, evroot


def test_auth_and_host(ctx):
    client, *_ = ctx
    anon = TestClient(client.app, base_url=BASE)
    assert anon.get("/api/status").status_code == 401
    assert anon.get("/api/status", headers={"X-Evlog-Token": "bad"}).status_code == 401
    evil = TestClient(client.app, base_url="http://evil.example:8765", headers={"X-Evlog-Token": TOKEN})
    assert evil.get("/api/status").status_code == 421
    other_port = TestClient(client.app, base_url="http://127.0.0.1:9999", headers={"X-Evlog-Token": TOKEN})
    assert other_port.get("/api/status").status_code == 421
    assert client.get("/api/status").status_code == 200
    lh = TestClient(client.app, base_url="http://localhost:8765", headers={"X-Evlog-Token": TOKEN})
    assert lh.get("/api/status").status_code == 200


def test_token_cookie_login(ctx):
    client, *_ = ctx
    anon = TestClient(client.app, base_url=BASE)
    assert anon.get("/?token=nope", follow_redirects=False).status_code == 401
    r = anon.get(f"/?token={TOKEN}", follow_redirects=False)
    assert r.status_code == 303 and "evlog_token" in r.headers["set-cookie"]
    assert "httponly" in r.headers["set-cookie"].lower()
    anon.cookies.set("evlog_token", TOKEN)
    assert anon.get("/api/status").status_code == 200
    assert anon.get("/").status_code == 200


def test_static_no_traversal(ctx):
    client, *_ = ctx
    assert client.get("/../config.py").status_code == 404
    assert client.get("/%2e%2e/config.py").status_code == 404


def test_projects_sessions_commands(ctx):
    client, *_ = ctx
    st = client.get("/api/status").json()
    assert st["counts"]["commands"] == 2
    assert client.post("/api/projects", json={"name": "Nuevo Proy", "description": "d"}).json()["name"] == "Nuevo-Proy"
    assert client.post("/api/projects/active", json={"name": "cliente-x"}).json() == {"active": "cliente-x"}
    projs = {p["name"]: p for p in client.get("/api/projects").json()}
    assert projs["cliente-x"]["active"] and projs["cliente-x"]["commands"] == 2
    sess = client.get("/api/sessions", params={"project": "cliente-x"}).json()
    assert len(sess) == 1 and sess[0]["commands"] == 2
    cmds = client.get("/api/commands", params={"project": "cliente-x"}).json()
    assert [c["seq"] for c in cmds] == [2, 1]
    assert "zzz" not in cmds[0]["cmd_redacted"]
    assert client.get("/api/commands", params={"q": "curl"}).json()[0]["seq"] == 2
    assert client.get("/api/commands", params={"limit": 1, "before_id": cmds[0]["id"]}).json()[0]["seq"] == 1
    one = client.get(f"/api/commands/{cmds[0]['id']}").json()
    assert "output_html" in one
    assert client.get("/api/commands/99999").status_code == 404


def test_patch_and_findings(ctx):
    client, *_ = ctx
    cid = client.get("/api/commands").json()[0]["id"]
    f = client.post("/api/findings", json={"project": "cliente-x", "title": "SQLi", "severity": "high"}).json()
    r = client.patch(f"/api/commands/{cid}", json={"evidence": True, "note": "n1", "finding_id": f["id"]}).json()
    assert r["evidence"] is True and r["note"] == "n1" and r["finding_id"] == f["id"]
    assert client.get("/api/commands", params={"evidence": "1"}).json()[0]["id"] == cid
    assert client.get("/api/commands", params={"finding": f["id"]}).json()[0]["id"] == cid
    assert client.patch(f"/api/commands/{cid}", json={"finding_id": 9999}).status_code == 400
    assert client.patch(f"/api/findings/{f['id']}", json={"title": "SQLi blind"}).json()["title"] == "SQLi blind"
    fl = client.get("/api/findings", params={"project": "cliente-x"}).json()
    assert fl[0]["evidence_count"] == 1
    assert client.delete(f"/api/findings/{f['id']}").status_code == 200
    assert client.delete(f"/api/findings/{f['id']}").status_code == 404
    assert client.get(f"/api/commands/{cid}").json()["finding_id"] is None


def test_export_endpoints(ctx):
    client, *_ = ctx
    cid = client.get("/api/commands").json()[0]["id"]
    client.patch(f"/api/commands/{cid}", json={"evidence": True})
    r = client.post("/api/export", json={"project": "cliente-x", "evidence_only": True, "redact": True}).json()
    assert r["zip"].endswith(".zip") and r["commands"] == 1
    z = client.get(f"/api/exports/{r['zip']}")
    assert z.status_code == 200 and z.content[:2] == b"PK"
    assert "Informe" in client.get(f"/api/exports/{r['html']}").text
    assert client.get("/api/exports/..%5Cconfig.json").status_code in (400, 404)
    assert r["zip"] in client.get("/api/exports").json()


def test_sse_receives_event(ctx):
    client, bus, w, root = ctx
    got = []

    def publisher():
        for _ in range(100):
            if bus.subscribers:
                break
            time.sleep(0.02)
        bus.publish("finding", {"action": "created", "finding": {"id": 1}})

    th = threading.Thread(target=publisher)
    th.start()
    with client.stream("GET", "/api/events", params={"max_events": 1}) as r:
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("text/event-stream")
        for line in r.iter_lines():
            got.append(line)
    th.join()
    assert "event: finding" in got
    data = [json.loads(x[6:]) for x in got if x.startswith("data: ")]
    assert data[0]["finding"]["id"] == 1
