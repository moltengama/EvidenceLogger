"""Servidor mock (solo stdlib) para probar el dashboard web sin el daemon real.

    python tests/web_mock/mock_server.py [--port N] [--interval S]

Sirve src/evidencelogger/web/ en / y emula la API de evlogd con datos ficticios.
Escucha solo en 127.0.0.1. Emite por SSE un comando nuevo cada `--interval` segundos.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import itertools
import json
import mimetypes
import queue
import random
import socket
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

WEB = Path(__file__).resolve().parents[2] / "src" / "evidencelogger" / "web"
TZ = timezone(timedelta(hours=-5))
LOCK = threading.RLock()
CLIENTS: list[queue.Queue] = []

STATE: dict = {"active": "cliente-x", "paused": False}
PROJECTS = [
    {"name": "cliente-x", "description": "Pentest externo/interno Cliente X", "created_at": "2026-11-27T09:00:00-05:00"},
    {"name": "lab-htb", "description": "Laboratorio", "created_at": "2026-11-20T18:00:00-05:00"},
]
SESSIONS: list[dict] = []
COMMANDS: list[dict] = []
FINDINGS: list[dict] = []
_cid = itertools.count(1)
_fid = itertools.count(1)


def iso(dt: datetime) -> str:
    return dt.isoformat(timespec="milliseconds")


def esc(s: str) -> str:
    return html.escape(s, quote=False)


def span(cls: str, s: str) -> str:
    return f'<span class="{cls}">{esc(s)}</span>'


NMAP_TXT = """Starting Nmap 7.94SVN ( https://nmap.org ) at 2026-11-29 10:16 -05
Nmap scan report for 10.10.20.15
Host is up (0.0021s latency).
Not shown: 995 closed tcp ports (reset)
PORT     STATE SERVICE       VERSION
22/tcp   open  ssh           OpenSSH 8.9p1 Ubuntu 3ubuntu0.6 (Ubuntu Linux; protocol 2.0)
80/tcp   open  http          Apache httpd 2.4.52 ((Ubuntu))
443/tcp  open  ssl/http      Apache httpd 2.4.52
3306/tcp open  mysql         MySQL 8.0.35-0ubuntu0.22.04.1
8080/tcp open  http-proxy    Jetty 9.4.z-SNAPSHOT
Service Info: OS: Linux; CPE: cpe:/o:linux:linux_kernel

Service detection performed. Please report any incorrect results at https://nmap.org/submit/ .
Nmap done: 1 IP address (1 host up) scanned in 14.82 seconds"""

GOBUSTER_TXT = """===============================================================
Gobuster v3.6
===============================================================
[+] Url:                     http://10.10.20.15
[+] Wordlist:                /usr/share/wordlists/dirb/common.txt
[+] Status codes:            200,204,301,302,307,401,403
===============================================================
/.htaccess            (Status: 403) [Size: 277]
/admin                (Status: 301) [Size: 314] [--> http://10.10.20.15/admin/]
/backup               (Status: 301) [Size: 315] [--> http://10.10.20.15/backup/]
/index.php            (Status: 200) [Size: 10918]
/login.php            (Status: 200) [Size: 2034]
/server-status        (Status: 403) [Size: 277]
/uploads              (Status: 301) [Size: 316] [--> http://10.10.20.15/uploads/]
Progress: 4614 / 4615 (99.98%)
==============================================================="""


def gobuster_html() -> str:
    out = []
    for line in GOBUSTER_TXT.split("\n"):
        if "(Status: 200)" in line:
            out.append(span("ansi-fg-2 ansi-bold", line))
        elif "(Status: 301)" in line:
            out.append(span("ansi-fg-4", line))
        elif "(Status: 403)" in line:
            out.append(span("ansi-fg-1", line))
        elif line.startswith("[+]"):
            out.append(span("ansi-fg-3", "[+]") + esc(line[3:]))
        else:
            out.append(span("ansi-dim", line) if line.startswith("=") else esc(line))
    return "\n".join(out)


LS_TXT = "total 24\ndrwxr-xr-x 4 kali kali 4096 nov 29 10:20 .\ndrwxr-xr-x 9 kali kali 4096 nov 29 09:58 ..\n-rwxr-xr-x 1 kali kali 8312 nov 29 10:21 exploit.py\ndrwxr-xr-x 2 kali kali 4096 nov 29 10:19 loot\n-rw-r--r-- 1 kali kali  913 nov 29 10:20 notas.txt"
LS_HTML = "\n".join([
    "total 24",
    "drwxr-xr-x 4 kali kali 4096 nov 29 10:20 " + span("ansi-fg-12 ansi-bold", "."),
    "drwxr-xr-x 9 kali kali 4096 nov 29 09:58 " + span("ansi-fg-12 ansi-bold", ".."),
    "-rwxr-xr-x 1 kali kali 8312 nov 29 10:21 " + span("ansi-fg-10 ansi-bold", "exploit.py"),
    "drwxr-xr-x 2 kali kali 4096 nov 29 10:19 " + span("ansi-fg-12 ansi-bold", "loot")
    + ' <span style="color:#ff8700">(256c)</span> ' + span("ansi-inverse", " inverse ") + " " + span("ansi-bg-1 ansi-fg-15", " ERR ") + " " + span("ansi-underline ansi-italic", "subrayado"),
    "-rw-r--r-- 1 kali kali  913 nov 29 10:20 notas.txt",
])

CURL_TXT = """HTTP/1.1 200 OK
Date: Sun, 29 Nov 2026 15:25:01 GMT
Server: Apache/2.4.52 (Ubuntu)
Set-Cookie: PHPSESSID=8f2c1e0b9a7d; path=/
Content-Type: text/html; charset=UTF-8

<html><body><h1>Welcome admin</h1><script>alert('xss-no-debe-ejecutarse')</script></body></html>"""

BASE = datetime(2026, 11, 29, 9, 58, 0, tzinfo=TZ)


def add_session(sid, shell, host, user, os_, started, project="cliente-x", closed=False, live=False):
    s = {"id": sid, "project": project, "shell": shell, "host": host, "user": user, "os": os_,
         "started_at": iso(started), "started_epoch": started.timestamp(),
         "last_activity_epoch": started.timestamp(), "closed": closed, "live": live, "commands": 0,
         "cwd": "/home/kali" if shell != "powershell" else "C:\\Users\\analyst"}
    SESSIONS.append(s)
    return s


def add_cmd(sess, cmd, start, dur_ms, exit_code, cwd, text, html_=None, evidence=False, finding=None, note=None, source="recorded"):
    with LOCK:
        cid = next(_cid)
        seq = sess["commands"] + 1
        sess["commands"] = seq
        end = start + timedelta(milliseconds=dur_ms)
        sess["last_activity_epoch"] = end.timestamp()
        prev = next((c["hash"] for c in reversed(COMMANDS) if c["session_id"] == sess["id"]), "0" * 64)
        h = hashlib.sha256((prev + json.dumps({"session_id": sess["id"], "seq": seq, "cmd": cmd, "start": iso(start), "end": iso(end), "exit_code": exit_code, "out": hashlib.sha256(text.encode()).hexdigest()}, sort_keys=True)).encode()).hexdigest()
        c = {"id": cid, "session_id": sess["id"], "seq": seq, "project": sess["project"], "cmd": cmd,
             "start": iso(start), "end": iso(end), "start_epoch": start.timestamp(), "end_epoch": end.timestamp(),
             "duration_ms": dur_ms, "exit_code": exit_code, "ok": exit_code == 0, "cwd": cwd,
             "evidence": evidence, "finding_id": finding, "note": note, "source": source,
             "output_text": text, "output_html": html_ if html_ is not None else esc(text),
             "output_truncated": False, "hash": h, "prev_hash": prev}
        COMMANDS.append(c)
        return c


def seed():
    f1 = {"id": next(_fid), "project": "cliente-x", "title": "Directorio /backup expuesto", "severity": "high",
          "description": "El directorio /backup es accesible sin autenticación y lista ficheros .sql.", "created_at": "2026-11-29T10:30:00-05:00"}
    f2 = {"id": next(_fid), "project": "cliente-x", "title": "MySQL expuesto a la red", "severity": "medium",
          "description": "", "created_at": "2026-11-29T10:31:00-05:00"}
    f3 = {"id": next(_fid), "project": "cliente-x", "title": "Banner de versión de Apache", "severity": "info",
          "description": "Server: Apache/2.4.52", "created_at": "2026-11-29T10:32:00-05:00"}
    FINDINGS.extend([f1, f2, f3])

    ps = add_session("powershell-WS01-20261129T095800-4412", "powershell", "WS01", "analyst", "windows", BASE, closed=True)
    t = BASE + timedelta(seconds=12)
    add_cmd(ps, "whoami /all", t, 412, 0, "C:\\Users\\analyst\\Documents\\cliente-x",
            "USER INFORMATION\n----------------\n\nUser Name   SID\n=========== ==============================================\nws01\\analyst S-1-5-21-3623811015-3361044348-30300820-1013")
    add_cmd(ps, "Test-NetConnection 10.10.20.15 -Port 445", t + timedelta(seconds=40), 21043, 1, "C:\\Users\\analyst\\Documents\\cliente-x",
            "WARNING: TCP connect to (10.10.20.15 : 445) failed\n\nComputerName           : 10.10.20.15\nRemoteAddress          : 10.10.20.15\nRemotePort             : 445\nTcpTestSucceeded       : False")
    add_cmd(ps, "Get-ChildItem Env: | Select-Object Name", t + timedelta(minutes=2), 88, 0, "C:\\Users\\analyst",
            "Name\n----\nALLUSERSPROFILE\nAPPDATA\nCOMPUTERNAME\nUSERNAME", source="history")

    bash = add_session("bash-KALI-20261129T101500-1234", "bash", "kali", "kali", "wsl", BASE + timedelta(minutes=17), live=True)
    t = BASE + timedelta(minutes=17, seconds=5)
    add_cmd(bash, "whoami", t, 6, 0, "/home/kali/cliente-x", "kali")
    add_cmd(bash, "nmap -sV -T4 10.10.20.15", t + timedelta(seconds=20), 14820, 0, "/home/kali/cliente-x", NMAP_TXT,
            evidence=True, finding=f2["id"], note="Puertos 3306 y 8080 abiertos desde la VPN del cliente")
    add_cmd(bash, "gobuster dir -u http://10.10.20.15 -w /usr/share/wordlists/dirb/common.txt", t + timedelta(minutes=1), 63211, 0,
            "/home/kali/cliente-x", GOBUSTER_TXT, gobuster_html(), evidence=True, finding=f1["id"])
    add_cmd(bash, "curl -s http://10.10.20.15/backup/ | grep -o 'href=\"[^\"]*\"'", t + timedelta(minutes=3), 341, 0,
            "/home/kali/cliente-x", 'href="?C=N;O=D"\nhref="db_2026-11-01.sql"\nhref="site.tar.gz"', evidence=True, finding=f1["id"])
    add_cmd(bash, "curl -i http://10.10.20.15/login.php", t + timedelta(minutes=4), 220, 0, "/home/kali/cliente-x", CURL_TXT,
            evidence=True, finding=f3["id"])
    add_cmd(bash, "mysql -h 10.10.20.15 -u root -p[REDACTED]", t + timedelta(minutes=5), 3020, 1, "/home/kali/cliente-x",
            "ERROR 1045 (28000): Access denied for user 'root'@'10.10.14.3' (using password: YES)",
            span("ansi-fg-1 ansi-bold", "ERROR 1045 (28000)") + esc(": Access denied for user 'root'@'10.10.14.3' (using password: YES)"))
    add_cmd(bash, "ls -la --color=always", t + timedelta(minutes=6), 9, 0, "/home/kali/cliente-x", LS_TXT, LS_HTML)
    add_cmd(bash, "cat /etc/shadow", t + timedelta(minutes=7), 4, 1, "/home/kali/cliente-x",
            "cat: /etc/shadow: Permission denied")

    zsh = add_session("zsh-KALI-20261129T103000-2290", "zsh", "kali", "root", "linux", BASE + timedelta(minutes=32), live=True)
    t = BASE + timedelta(minutes=32, seconds=3)
    add_cmd(zsh, "id", t, 3, 0, "/root", "uid=0(root) gid=0(root) groups=0(root)")
    add_cmd(zsh, "python3 -m http.server 8000", t + timedelta(seconds=30), 305000, 130, "/root/www",
            "Serving HTTP on 0.0.0.0 port 8000 (http://0.0.0.0:8000/) ...\n10.10.20.15 - - [29/Nov/2026 10:31:12] \"GET /shell.sh HTTP/1.1\" 200 -\n^C\nKeyboard interrupt received, exiting.")
    # Muchos comandos para probar paginación
    for i in range(120):
        add_cmd(zsh, f"ffuf -u http://10.10.20.15/FUZZ -w words.txt -mc 200 -t 40  # lote {i}", t + timedelta(minutes=6, seconds=i * 7),
                900 + i * 13, 0 if i % 9 else 1, "/root/www", f":: Progress: [{i * 40}/4615] :: Job [1/1] :: 312 req/sec :: Duration: [0:00:0{i % 10}] ::")

    lab = add_session("bash-KALI-20261128T200000-777", "bash", "kali", "kali", "wsl", datetime(2026, 11, 28, 20, 0, tzinfo=TZ), project="lab-htb", closed=True)
    add_cmd(lab, "nmap -p- --min-rate 5000 10.129.1.10", datetime(2026, 11, 28, 20, 0, 30, tzinfo=TZ), 41000, 0, "/home/kali/htb", "22/tcp open ssh\n80/tcp open http")


LIVE_CMDS = [
    ("whoami", 5, 0, "kali", None),
    ("nmap -p 8080 --script http-title 10.10.20.15", 3200, 0, "PORT     STATE SERVICE\n8080/tcp open  http-proxy\n|_http-title: Jenkins [Jenkins]", None),
    ("gobuster vhost -u http://cliente-x.local -w subdomains.txt", 8800, 0, "Found: dev.cliente-x.local Status: 200 [Size: 1532]",
     span("ansi-fg-2", "Found:") + " dev.cliente-x.local " + span("ansi-fg-3", "Status: 200") + " [Size: 1532]"),
    ("cat loot/creds.txt", 2, 1, "cat: loot/creds.txt: No such file or directory", None),
]


def ticker(interval: float):
    i = 0
    while True:
        time.sleep(interval)
        sess = next(s for s in SESSIONS if s["id"].startswith("bash-KALI-20261129"))
        cmd, dur, ex, out, h = LIVE_CMDS[i % len(LIVE_CMDS)]
        i += 1
        with LOCK:
            last = max(c["end_epoch"] for c in COMMANDS if c["project"] == "cliente-x")
        now = datetime.fromtimestamp(last, TZ) + timedelta(seconds=random.randint(3, 40), milliseconds=dur)
        c = add_cmd(sess, cmd, now - timedelta(milliseconds=dur), dur, ex, "/home/kali/cliente-x", out, h)
        broadcast("command", list_item(c))
        broadcast("session", sess)


def broadcast(event: str, data: dict):
    msg = f"event: {event}\ndata: {json.dumps(data)}\n\n".encode()
    with LOCK:
        for q in list(CLIENTS):
            q.put(msg)


def list_item(c: dict) -> dict:
    d = {k: v for k, v in c.items() if k not in ("output_text", "output_html", "hash", "prev_hash", "output_truncated")}
    d["preview"] = next((ln for ln in c["output_text"].splitlines() if ln.strip()), "")[:200]
    return d


def finding_out(f: dict) -> dict:
    return {**f, "evidence_count": sum(1 for c in COMMANDS if c["finding_id"] == f["id"] and c["evidence"])}


def session_by_id(sid):
    return next((s for s in SESSIONS if s["id"] == sid), None)


class Handler(BaseHTTPRequestHandler):
    server_version = "evlog-mock/1"

    def log_message(self, fmt, *args):  # silencioso salvo errores
        pass

    # ---------------------------------------------------------- helpers
    def send_json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}") if n else {}

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[-1] for k, v in parse_qs(u.query).items()}
        p = u.path
        if p == "/api/status":
            with LOCK:
                live = sum(1 for s in SESSIONS if s["live"])
            return self.send_json({"active_project": STATE["active"], "paused": STATE["paused"], "live_sessions": live, "version": "mock"})
        if p == "/api/projects":
            return self.send_json(PROJECTS)
        if p == "/api/sessions":
            with LOCK:
                return self.send_json([s for s in SESSIONS if not q.get("project") or s["project"] == q["project"]])
        if p == "/api/commands":
            return self.list_commands(q)
        if p.startswith("/api/commands/"):
            cid = int(p.rsplit("/", 1)[1])
            c = next((c for c in COMMANDS if c["id"] == cid), None)
            if not c:
                return self.send_json({"detail": "no existe"}, 404)
            return self.send_json({**list_item(c), **{k: c[k] for k in ("output_text", "output_html", "output_truncated", "hash", "prev_hash")}, "session": session_by_id(c["session_id"])})
        if p == "/api/findings":
            return self.send_json([finding_out(f) for f in FINDINGS if not q.get("project") or f["project"] == q["project"]])
        if p == "/api/events":
            return self.sse()
        if p.startswith("/api/exports/"):
            name = unquote(p.rsplit("/", 1)[1])
            body = f"Informe mock: {name}\n".encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", f'attachment; filename="{name}"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        return self.static(p)

    def list_commands(self, q):
        limit = int(q.get("limit") or 100)
        with LOCK:
            items = [c for c in COMMANDS if (not q.get("project") or c["project"] == q["project"])]
            if q.get("session"):
                items = [c for c in items if c["session_id"] == q["session"]]
            if q.get("evidence") in ("1", "true"):
                items = [c for c in items if c["evidence"]]
            if q.get("finding"):
                items = [c for c in items if str(c["finding_id"]) == q["finding"]]
            if q.get("q"):
                words = q["q"].lower().split()
                items = [c for c in items if all(w in (c["cmd"] + "\n" + c["output_text"]).lower() for w in words)]
            items.sort(key=lambda c: (c["start_epoch"], c["id"]), reverse=True)
            if q.get("before_id"):
                b = int(q["before_id"])
                idx = next((i for i, c in enumerate(items) if c["id"] == b), None)
                items = items[idx + 1:] if idx is not None else []
            page = items[:limit]
            nxt = page[-1]["id"] if len(items) > limit else None
            return self.send_json({"items": [list_item(c) for c in page], "next_before_id": nxt})

    def sse(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        q: queue.Queue = queue.Queue()
        with LOCK:
            CLIENTS.append(q)
        try:
            self.wfile.write(b"retry: 3000\n: hola\n\n")
            self.wfile.flush()
            while True:
                try:
                    msg = q.get(timeout=15)
                except queue.Empty:
                    msg = b": ping\n\n"
                self.wfile.write(msg)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            with LOCK:
                if q in CLIENTS:
                    CLIENTS.remove(q)

    def static(self, p):
        if p in ("", "/"):
            p = "/index.html"
        f = (WEB / p.lstrip("/")).resolve()
        if WEB not in f.parents or not f.is_file():
            return self.send_json({"detail": "Not Found"}, 404)
        data = f.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", (mimetypes.guess_type(f.name)[0] or "application/octet-stream") + ("; charset=utf-8" if f.suffix in (".html", ".js", ".css") else ""))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        p = urlparse(self.path).path
        b = self.body()
        if p == "/api/projects":
            name = (b.get("name") or "").strip()
            if not name or any(x["name"] == name for x in PROJECTS):
                return self.send_json({"detail": "nombre inválido o duplicado"}, 400)
            pr = {"name": name, "description": b.get("description") or "", "created_at": iso(datetime.now(TZ))}
            PROJECTS.append(pr)
            return self.send_json(pr, 201)
        if p == "/api/projects/active":
            STATE["active"] = b["name"]
            broadcast("status", {"active_project": b["name"]})
            return self.send_json({"active_project": b["name"]})
        if p == "/api/findings":
            f = {"id": next(_fid), "project": b["project"], "title": b["title"], "severity": b.get("severity", "info"),
                 "description": b.get("description", ""), "created_at": iso(datetime.now(TZ))}
            FINDINGS.append(f)
            broadcast("finding", finding_out(f))
            return self.send_json(finding_out(f), 201)
        if p == "/api/export":
            stamp = datetime.now(TZ).strftime("%Y%m%dT%H%M%S")
            base = f"{b.get('project')}-{('f' + str(b['finding_id'])) if b.get('finding_id') else 'todo'}-{stamp}"
            return self.send_json({"zip": base + ".zip", "md": base + ".md", "html": base + ".html"})
        return self.send_json({"detail": "Not Found"}, 404)

    def do_PATCH(self):
        p = urlparse(self.path).path
        b = self.body()
        if p.startswith("/api/commands/"):
            cid = int(p.rsplit("/", 1)[1])
            c = next((c for c in COMMANDS if c["id"] == cid), None)
            if not c:
                return self.send_json({"detail": "no existe"}, 404)
            for k in ("evidence", "note", "finding_id"):
                if k in b:
                    c[k] = b[k]
            broadcast("command", list_item(c))
            return self.send_json(list_item(c))
        if p.startswith("/api/findings/"):
            fid = int(p.rsplit("/", 1)[1])
            f = next((f for f in FINDINGS if f["id"] == fid), None)
            if not f:
                return self.send_json({"detail": "no existe"}, 404)
            for k in ("title", "severity", "description"):
                if k in b:
                    f[k] = b[k]
            broadcast("finding", finding_out(f))
            return self.send_json(finding_out(f))
        return self.send_json({"detail": "Not Found"}, 404)

    def do_DELETE(self):
        p = urlparse(self.path).path
        if p.startswith("/api/findings/"):
            fid = int(p.rsplit("/", 1)[1])
            FINDINGS[:] = [f for f in FINDINGS if f["id"] != fid]
            for c in COMMANDS:
                if c["finding_id"] == fid:
                    c["finding_id"] = None
            broadcast("finding", {"id": fid, "deleted": True, "project": STATE["active"]})
            return self.send_json({"ok": True})
        return self.send_json({"detail": "Not Found"}, 404)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--interval", type=float, default=6.0)
    a = ap.parse_args()
    random.seed(1)
    seed()
    port = a.port or free_port()
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    srv.daemon_threads = True
    threading.Thread(target=ticker, args=(a.interval,), daemon=True).start()
    print(f"mock evlogd en http://127.0.0.1:{port}/", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
