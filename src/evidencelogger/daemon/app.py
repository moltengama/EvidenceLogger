"""API local (FastAPI) + SSE + dashboard estático. Solo 127.0.0.1, protegida con token."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import secrets
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse

from evidencelogger import __version__, config
from evidencelogger.daemon.events import EventBus, format_sse
from evidencelogger.daemon.watcher import Watcher, command_summary, session_summary
from evidencelogger.store import compat
from evidencelogger.store.db import Store

log = logging.getLogger("evidencelogger.app")

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
COOKIE = "evlog_token"
HEADER = "X-Evlog-Token"
# En Windows mimetypes lee el registro y puede devolver text/plain para .js (rompe con nosniff).
MEDIA_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
               ".mjs": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
               ".json": "application/json", ".svg": "image/svg+xml", ".png": "image/png",
               ".ico": "image/x-icon", ".woff2": "font/woff2", ".map": "application/json"}


def load_or_create_token() -> str:
    p = config.state_dir() / "token"
    try:
        tok = p.read_text(encoding="utf-8-sig").strip()
        if tok:
            return tok
    except OSError:
        pass
    config.ensure_dirs()
    tok = secrets.token_urlsafe(32)
    p.write_text(tok, encoding="utf-8")
    return tok


def _bool(v: str | None) -> bool | None:
    if v is None or v == "":
        return None
    return v.lower() in ("1", "true", "yes", "si", "sí", "on")


def create_app(store: Store | None = None, bus: EventBus | None = None, watcher: Watcher | None = None,
               token: str | None = None, port: int | None = None, start_watcher: bool = False) -> FastAPI:
    config.ensure_dirs()
    cfg = config.load_config()
    port = int(port or cfg.get("port") or config.DEFAULT_PORT)
    store = store or Store()
    bus = bus or EventBus()
    watcher = watcher or Watcher(store, bus.publish)
    token = token or load_or_create_token()
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        if start_watcher:
            watcher.start()
        try:
            yield
        finally:
            if start_watcher:
                watcher.stop()

    app = FastAPI(title="EvidenceLogger", version=__version__, docs_url=None, redoc_url=None, openapi_url=None,
                  lifespan=lifespan)
    app.state.store, app.state.bus, app.state.watcher, app.state.token = store, bus, watcher, token

    # ------------------------------------------------------------------ seguridad
    @app.middleware("http")
    async def guard(request: Request, call_next):
        host = (request.headers.get("host") or "").lower()
        if host not in allowed_hosts:
            return JSONResponse({"detail": "host no permitido"}, status_code=421)
        path = request.url.path
        qtok = request.query_params.get("token")
        if path == "/" and qtok:
            if not secrets.compare_digest(qtok, token):
                return HTMLResponse("<h1>401</h1><p>Token inválido. Usa <code>evlog open</code>.</p>", 401)
            resp = RedirectResponse("/", status_code=303)
            resp.set_cookie(COOKIE, token, httponly=True, samesite="strict", path="/")
            return resp
        given = request.headers.get(HEADER) or request.cookies.get(COOKIE) or ""
        if not given or not secrets.compare_digest(given, token):
            if path.startswith("/api/"):
                return JSONResponse({"detail": "token requerido"}, status_code=401)
            return HTMLResponse("<h1>EvidenceLogger</h1><p>Acceso protegido. Abre el dashboard con "
                                "<code>evlog open</code>.</p>", status_code=401)
        resp = await call_next(request)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        return resp

    # ------------------------------------------------------------------ status / projects
    @app.get("/api/status")
    def status():
        c = config.load_config()
        return {"version": __version__, "root": str(config.root()), "active_project": config.active_project(),
                "paused": config.is_paused(), "port": port, "live_minutes": c.get("live_minutes", 15),
                "counts": store.counts(), "ingest_fallback": compat.using_fallback(),
                "watcher": {"last_scan": watcher.last_scan, "scans": watcher.scans,
                            "errors": dict(watcher.errors)},
                "sse_clients": bus.subscribers}

    @app.get("/api/projects")
    def projects():
        active = config.active_project()
        store.ensure_project(active)
        rows = store.list_projects()
        for r in rows:
            r["active"] = r["name"] == active
        return rows

    @app.post("/api/projects")
    def create_project(body: dict = Body(...)):
        name = (body.get("name") or "").strip()
        if not name:
            raise HTTPException(400, "name requerido")
        name = store.ensure_project(name, body.get("description"))
        if body.get("activate"):
            config.set_active_project(name)
        p = store.get_project(name)
        bus.publish("project", p)
        return p

    @app.post("/api/projects/active")
    def set_active(body: dict = Body(...)):
        name = (body.get("name") or "").strip()
        if not name:
            raise HTTPException(400, "name requerido")
        name = config.set_active_project(name)
        store.ensure_project(name)
        bus.publish("project", {"active": name})
        return {"active": name}

    # ------------------------------------------------------------------ sessions / commands
    @app.get("/api/sessions")
    def sessions(project: str | None = None):
        return store.list_sessions(project or None)

    @app.get("/api/commands")
    def commands(project: str | None = None, session: str | None = None, q: str | None = None,
                 evidence: str | None = None, finding: int | None = None, limit: int = 100,
                 before_id: int | None = None):
        return store.list_commands(project or None, session or None, q or None, _bool(evidence), finding,
                                   limit, before_id)

    @app.get("/api/commands/{cid}")
    def command(cid: int, raw: str | None = None):
        c = store.get_command(cid)
        if not c:
            raise HTTPException(404, "comando no encontrado")
        cfgc = config.load_config()
        ansi = c.get("output_ansi") or ""
        if not _bool(raw):
            ansi = compat.redact(ansi, cfgc.get("redact_patterns") or [], cfgc.get("redact_placeholder") or "[REDACTED]")
        if ansi:
            c["output_html"] = compat.ansi_to_html(ansi)
        else:
            import html as _h
            c["output_html"] = _h.escape(c.get("output_text" if _bool(raw) else "output_redacted") or "")
        return c

    @app.patch("/api/commands/{cid}")
    def patch_command(cid: int, body: dict = Body(...)):
        if not store.get_command(cid):
            raise HTTPException(404, "comando no encontrado")
        fields = {k: body[k] for k in ("evidence", "note", "finding_id") if k in body}
        try:
            c = store.update_command(cid, **fields)
        except KeyError as e:
            raise HTTPException(400, str(e)) from None
        bus.publish("command", command_summary(c))
        return c

    # ------------------------------------------------------------------ findings
    @app.get("/api/findings")
    def findings(project: str | None = None):
        return store.list_findings(project or None)

    @app.post("/api/findings")
    def create_finding(body: dict = Body(...)):
        title = (body.get("title") or "").strip()
        if not title:
            raise HTTPException(400, "title requerido")
        f = store.create_finding(body.get("project") or config.active_project(), title,
                                 body.get("severity") or "info", body.get("description"))
        for cid in body.get("command_ids") or []:
            if store.get_command(int(cid)):
                store.update_command(int(cid), finding_id=f["id"])
                bus.publish("command", command_summary(store.get_command(int(cid))))
        f = store.get_finding(f["id"])
        bus.publish("finding", {"action": "created", "finding": f})
        return f

    @app.patch("/api/findings/{fid}")
    def patch_finding(fid: int, body: dict = Body(...)):
        if not store.get_finding(fid):
            raise HTTPException(404, "hallazgo no encontrado")
        f = store.update_finding(fid, **body)
        bus.publish("finding", {"action": "updated", "finding": f})
        return f

    @app.delete("/api/findings/{fid}")
    def delete_finding(fid: int):
        if not store.delete_finding(fid):
            raise HTTPException(404, "hallazgo no encontrado")
        bus.publish("finding", {"action": "deleted", "finding": {"id": fid}})
        return {"deleted": fid}

    # ------------------------------------------------------------------ events (SSE)
    @app.get("/api/events")
    async def events(request: Request, max_events: int | None = None):
        q = bus.subscribe()

        async def gen():
            sent = 0
            try:
                yield ": connected\n\n"
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        item = await asyncio.wait_for(q.get(), timeout=15)
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
                        continue
                    yield format_sse(item)
                    sent += 1
                    if max_events and sent >= max_events:
                        break
            finally:
                bus.unsubscribe(q)

        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    # ------------------------------------------------------------------ export
    @app.post("/api/export")
    def export(body: dict = Body(...)):
        from evidencelogger.export.bundle import export_bundle
        project = body.get("project") or config.active_project()
        try:
            res = export_bundle(store, project, body.get("finding_id"),
                                evidence_only=bool(body.get("evidence_only", True)),
                                redact=bool(body.get("redact", True)))
        except KeyError as e:
            raise HTTPException(404, str(e)) from None
        return {k: res[k] for k in ("zip", "md", "html", "commands", "sessions")}

    @app.get("/api/exports")
    def list_exports():
        d = config.exports_dir()
        return sorted((p.name for p in d.iterdir() if p.is_file()), reverse=True) if d.is_dir() else []

    @app.get("/api/exports/{name}")
    def get_export(name: str):
        if not re.fullmatch(r"[A-Za-z0-9._-]+", name) or name.startswith("."):
            raise HTTPException(400, "nombre inválido")
        p = config.exports_dir() / name
        if not p.is_file():
            raise HTTPException(404, "no existe")
        media = {"zip": "application/zip", "md": "text/markdown; charset=utf-8",
                 "html": "text/html; charset=utf-8"}.get(p.suffix.lstrip("."), "application/octet-stream")
        return FileResponse(p, media_type=media, filename=name if p.suffix == ".zip" else None)

    # ------------------------------------------------------------------ estático
    @app.get("/")
    def index():
        f = WEB_DIR / "index.html"
        if f.is_file():
            return FileResponse(f, media_type="text/html; charset=utf-8", headers={"Cache-Control": "no-cache"})
        return HTMLResponse("<h1>EvidenceLogger</h1><p>Dashboard no instalado (falta web/index.html).</p>")

    @app.get("/{path:path}")
    def static(path: str):
        if path.startswith("api/"):
            raise HTTPException(404, "no encontrado")
        base = WEB_DIR.resolve()
        f = (base / path).resolve()
        if base not in f.parents or not f.is_file():
            raise HTTPException(404, "no encontrado")
        return FileResponse(f, media_type=MEDIA_TYPES.get(f.suffix.lower()), headers={"Cache-Control": "no-cache"})

    return app


# Estas funciones auxiliares se reexportan para que el CLI las use.
__all__ = ["create_app", "load_or_create_token", "session_summary"]
