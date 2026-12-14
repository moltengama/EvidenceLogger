"""Comando `evlog`."""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from datetime import datetime
from pathlib import Path

from evidencelogger import __version__, config


# ------------------------------------------------------------------ utilidades de proceso
def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        try:
            code = wintypes.DWORD()
            ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
            return bool(ok) and code.value == 259  # STILL_ACTIVE
        finally:
            k32.CloseHandle(h)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def pid_file() -> Path:
    return config.state_dir() / "daemon.pid"


def read_pid() -> int | None:
    try:
        return int(pid_file().read_text().strip())
    except (OSError, ValueError):
        return None


def port() -> int:
    return int(config.load_config().get("port") or config.DEFAULT_PORT)


def token() -> str:
    from evidencelogger.daemon.app import load_or_create_token
    return load_or_create_token()


def api(path: str, method: str = "GET", body: dict | None = None, timeout: float = 5):
    req = urllib.request.Request(f"http://127.0.0.1:{port()}{path}", method=method,
                                 headers={"X-Evlog-Token": token(), "Content-Type": "application/json"},
                                 data=json.dumps(body).encode() if body is not None else None)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def daemon_running() -> bool:
    try:
        api("/api/status", timeout=2)
        return True
    except (urllib.error.URLError, OSError, ValueError):
        return False


def _store():
    from evidencelogger.store.db import Store
    config.ensure_dirs()
    return Store()


def _print_report(rows) -> None:
    for label, action in rows:
        print(f"  {action:<18} {label}")


# ------------------------------------------------------------------ daemon
def daemon_run(args) -> int:
    import uvicorn
    from evidencelogger.daemon.app import create_app

    config.ensure_dirs()
    logf = config.state_dir() / "daemon.log"
    console = sys.stderr is not None
    if sys.stdout is None or sys.stderr is None:  # pythonw
        fh = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
        sys.stdout = sys.stdout or fh
        sys.stderr = sys.stderr or fh
    handlers: list[logging.Handler] = [logging.FileHandler(logf, encoding="utf-8")]
    if console:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=handlers)
    p = args.port or port()
    old = read_pid()
    if old and old != os.getpid() and pid_alive(old) and daemon_running():
        print(f"El daemon ya está en marcha (pid {old}).", file=sys.stderr)
        return 1
    pid_file().write_text(str(os.getpid()))
    try:
        app = create_app(port=p, start_watcher=True)
        uvicorn.run(app, host="127.0.0.1", port=p, log_config=None, access_log=False, log_level="info")
    finally:
        if read_pid() == os.getpid():
            try:
                pid_file().unlink()
            except OSError:
                pass
    return 0


def daemon_start(args=None, wait: float = 15) -> int:
    if daemon_running():
        print(f"El daemon ya está en marcha (pid {read_pid()}).")
        return 0
    from evidencelogger.install.startup import daemon_args
    env = dict(os.environ, EVLOG_ROOT=str(config.root()))
    flags = 0
    if os.name == "nt":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    subprocess.Popen(daemon_args(), env=env, creationflags=flags, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True,
                     start_new_session=(os.name != "nt"))
    t0 = time.time()
    while time.time() - t0 < wait:
        if daemon_running():
            print(f"Daemon iniciado (pid {read_pid()}) en http://127.0.0.1:{port()}/")
            return 0
        time.sleep(0.3)
    print(f"El daemon no responde; revisa {config.state_dir() / 'daemon.log'}", file=sys.stderr)
    return 1


def daemon_stop(args=None) -> int:
    pid = read_pid()
    if not pid or not pid_alive(pid):
        print("El daemon no está en marcha.")
        try:
            pid_file().unlink()
        except OSError:
            pass
        return 0
    os.kill(pid, signal.SIGTERM)
    for _ in range(50):
        if not pid_alive(pid):
            break
        time.sleep(0.1)
    try:
        pid_file().unlink()
    except OSError:
        pass
    print(f"Daemon detenido (pid {pid}).")
    return 0


def daemon_status(args=None) -> int:
    pid = read_pid()
    up = daemon_running()
    print(f"daemon: {'en marcha' if up else 'parado'}" + (f" (pid {pid})" if pid and up else ""))
    if up:
        st = api("/api/status")
        print(f"  url: http://127.0.0.1:{st['port']}/   comandos: {st['counts']['commands']}   "
              f"sesiones: {st['counts']['sessions']}")
    return 0 if up else 3


# ------------------------------------------------------------------ comandos
def cmd_install(args) -> int:
    from evidencelogger.install import run_install
    print(f"Instalando EvidenceLogger (raíz {config.root()})" + (" [dry-run]" if args.dry_run else ""))
    _print_report(run_install(dry_run=args.dry_run, wsl=not args.no_wsl, with_startup=not args.no_startup))
    if not args.dry_run:
        cuando = "al iniciar sesión en Windows" if os.name == "nt" else "al abrir una terminal nueva"
        print("Abre una terminal NUEVA para empezar a grabar (la actual no se graba). "
              f"El daemon se inicia solo {cuando}, o con `evlog daemon start`.")
    return 0


def cmd_uninstall(args) -> int:
    from evidencelogger.install import run_uninstall
    if not args.dry_run and not args.keep_daemon:
        daemon_stop()
    print("Desinstalando (los datos de sessions/, db/ y exports/ se conservan)" +
          (" [dry-run]" if args.dry_run else ""))
    _print_report(run_uninstall(dry_run=args.dry_run, wsl=not args.no_wsl))
    return 0


def cmd_open(args) -> int:
    if not daemon_running() and daemon_start() != 0:
        return 1
    url = f"http://127.0.0.1:{port()}/?token={token()}"
    try:
        opened = webbrowser.open(url)
    except Exception:  # noqa: BLE001
        opened = False
    if opened and os.name == "nt":
        print(f"Dashboard: http://127.0.0.1:{port()}/")
    else:
        # En Linux webbrowser.open() puede devolver True aunque falle (gio/xdg-open), y en SSH no hay
        # navegador: se muestra siempre la URL con token. En las evidencias queda redactado (`token=`).
        print("Abre esta URL en el navegador (por SSH: ssh -L "
              f"{port()}:127.0.0.1:{port()} <host>):")
        print(f"  {url}")
    return 0


def cmd_status(args) -> int:
    print(f"EvidenceLogger {__version__}")
    print(f"  raíz:     {config.root()}")
    print(f"  proyecto: {config.active_project()}")
    print(f"  pausa:    {'SÍ (no se graba)' if config.is_paused() else 'no'}")
    up = daemon_running()
    print(f"  daemon:   {'en marcha' if up else 'parado'}" + (f" (pid {read_pid()})" if up else ""))
    st = _store()
    c = st.counts()
    print(f"  índice:   {c['projects']} proyectos, {c['sessions']} sesiones, {c['commands']} comandos, "
          f"{c['findings']} hallazgos")
    from evidencelogger.store import compat
    fb = [k for k, v in compat.using_fallback().items() if v]
    if fb:
        print(f"  aviso:    usando respaldo para {', '.join(fb)} (ingest/ no disponible)")
    return 0


def cmd_project(args) -> int:
    st = _store()
    if args.action == "new":
        name = st.ensure_project(args.name, args.description)
        print(f"Proyecto creado: {name}")
        if args.use:
            config.set_active_project(name)
            print(f"Proyecto activo: {name}")
    elif args.action == "use":
        name = config.set_active_project(args.name)
        st.ensure_project(name)
        print(f"Proyecto activo: {name} (ventanas nuevas; en las abiertas usa `evproject {name}`)")
    else:
        active = config.active_project()
        st.ensure_project(active)
        for p in st.list_projects():
            mark = "*" if p["name"] == active else " "
            print(f"{mark} {p['name']:<24} sesiones={p['sessions']:<4} comandos={p['commands']:<6} "
                  f"evidencias={p['evidence']:<4} hallazgos={p['findings']}")
    return 0


def find_session_dir(session_id: str) -> Path | None:
    base = config.sessions_dir()
    for d in base.glob(f"*/{session_id}"):
        if d.is_dir():
            return d
    return None


def cmd_mark(args) -> int:
    if args.session:
        d = find_session_dir(args.session)
        if not d:
            print(f"No se encuentra la sesión {args.session}", file=sys.stderr)
            return 1
    else:
        env = os.environ.get("EVLOG_SESSION_DIR")
        if not env:
            print("Indica --session ID o ejecuta desde una ventana grabada (EVLOG_SESSION_DIR).", file=sys.stderr)
            return 1
        d = Path(env)
        if not d.is_dir() and env.startswith("/mnt/"):
            d = Path(f"{env[5].upper()}:/{env[7:]}")
    ev = {"t": "mark", "seq": args.seq, "note": " ".join(args.note) or None, "finding": args.finding,
          "ts": datetime.now().astimezone().isoformat(timespec="milliseconds")}
    with open(d / "cmds.jsonl", "ab") as f:
        f.write((json.dumps(ev, ensure_ascii=False) + "\n").encode("utf-8"))
    print(f"Marcado {'último comando' if args.seq is None else f'comando {args.seq}'} de {d.name}")
    return 0


def cmd_pause(args) -> int:
    config.set_paused(True)
    print("Grabación global en PAUSA (ventanas nuevas y comandos no se graban). `evlog resume` para reanudar.")
    return 0


def cmd_resume(args) -> int:
    config.set_paused(False)
    print("Grabación reanudada.")
    return 0


def _scan(st) -> None:
    from evidencelogger.daemon.watcher import Watcher
    Watcher(st).scan_once()


def cmd_export(args) -> int:
    from evidencelogger.export.bundle import export_bundle
    st = _store()
    _scan(st)
    try:
        r = export_bundle(st, args.project, args.finding, evidence_only=not args.all, redact=not args.no_redact,
                          out_dir=Path(args.out) if args.out else None)
    except KeyError as e:
        print(str(e), file=sys.stderr)
        return 1
    print(f"{r['commands']} comandos de {r['sessions']} sesiones")
    for k in ("zip_path", "md_path", "html_path"):
        print(f"  {r[k]}")
    return 0


def cmd_verify(args) -> int:
    from evidencelogger.export.bundle import verify
    r = verify(args.zip)
    print(f"{'OK' if r['ok'] else 'FALLO'}: {r['zip']}")
    print(f"  archivos correctos: {r['files_ok']}  alterados: {len(r['files_bad'])}  faltan: {len(r['missing'])}"
          f"  extra: {len(r['extra'])}")
    print(f"  comandos recalculados: {r['commands_checked']} (sesiones re-parseadas: {r['reparsed_sessions']})")
    for k in ("files_bad", "missing", "extra", "chain_errors", "commands_bad", "notes"):
        for x in r[k]:
            print(f"  [{k}] {x}")
    if args.json:
        print(json.dumps(r, indent=2, ensure_ascii=False))
    return 0 if r["ok"] else 1


def cmd_reindex(args) -> int:
    from evidencelogger.daemon.watcher import Watcher
    if args.full:
        if daemon_running():
            print("Detén el daemon antes de `reindex --full` (evlog daemon stop).", file=sys.stderr)
            return 1
        for suf in ("", "-wal", "-shm"):
            p = Path(str(config.db_path()) + suf)
            if p.exists():
                p.unlink()
        print("BD eliminada (se pierden hallazgos/notas creados en la UI que no vengan de evmark).")
    st = _store()
    w = Watcher(st)
    w.reset()
    n = w.scan_once(force=True)
    print(f"Reindexadas {n} sesiones; {st.counts()['commands']} comandos en el índice.")
    for k, e in w.errors.items():
        print(f"  error {k}: {e}", file=sys.stderr)
    return 0


def cmd_import_history(args) -> int:
    from evidencelogger.daemon.watcher import Watcher
    st = _store()
    w = Watcher(st)
    if args.path:
        n = w._ingest_history_source({"path": args.path, "kind": args.kind, "project": args.project}, config.load_config())
    else:
        n = w.ingest_history()
    print(f"Importados {n} comandos de history.")
    for k, e in w.errors.items():
        print(f"  error {k}: {e}", file=sys.stderr)
    return 0


# ------------------------------------------------------------------ parser
def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="evlog", description="EvidenceLogger: grabación automática de evidencias")
    ap.add_argument("--version", action="version", version=f"evlog {__version__}")
    sp = ap.add_subparsers(dest="command", required=True)

    p = sp.add_parser("install", help="instala hooks en perfiles PS/WSL y arranque con Windows")
    p.add_argument("--no-wsl", action="store_true")
    p.add_argument("--no-startup", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_install)

    p = sp.add_parser("uninstall", help="revierte install (no borra datos)")
    p.add_argument("--no-wsl", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--keep-daemon", action="store_true", help="no detener el daemon")
    p.set_defaults(func=cmd_uninstall)

    p = sp.add_parser("daemon", help="gestiona el daemon local")
    dsp = p.add_subparsers(dest="action", required=True)
    r = dsp.add_parser("run", help="en primer plano")
    r.add_argument("--port", type=int)
    r.set_defaults(func=daemon_run)
    dsp.add_parser("start", help="en segundo plano (oculto)").set_defaults(func=daemon_start)
    dsp.add_parser("stop").set_defaults(func=daemon_stop)
    dsp.add_parser("status").set_defaults(func=daemon_status)

    sp.add_parser("open", help="abre el dashboard en el navegador").set_defaults(func=cmd_open)
    sp.add_parser("status", help="estado general").set_defaults(func=cmd_status)

    p = sp.add_parser("project", help="proyectos")
    psp = p.add_subparsers(dest="action", required=True)
    n = psp.add_parser("new")
    n.add_argument("name")
    n.add_argument("--description")
    n.add_argument("--use", action="store_true", help="y activarlo")
    u = psp.add_parser("use")
    u.add_argument("name")
    psp.add_parser("list")
    p.set_defaults(func=cmd_project)

    p = sp.add_parser("mark", help="marca el último comando de una sesión como evidencia")
    p.add_argument("--session", help="session_id (por defecto $EVLOG_SESSION_DIR)")
    p.add_argument("--seq", type=int, help="seq concreto (por defecto el último)")
    p.add_argument("--finding", help="título del hallazgo a asociar (se crea si no existe)")
    p.add_argument("note", nargs="*")
    p.set_defaults(func=cmd_mark)

    sp.add_parser("pause", help="pausa global").set_defaults(func=cmd_pause)
    sp.add_parser("resume", help="reanuda").set_defaults(func=cmd_resume)

    p = sp.add_parser("export", help="genera informe md/html + zip")
    p.add_argument("project")
    p.add_argument("--finding", type=int)
    p.add_argument("--all", action="store_true", help="todos los comandos, no solo evidencias")
    p.add_argument("--no-redact", action="store_true")
    p.add_argument("--out", help="carpeta de salida (por defecto <root>/exports)")
    p.set_defaults(func=cmd_export)

    p = sp.add_parser("verify", help="verifica un zip exportado")
    p.add_argument("zip")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_verify)

    p = sp.add_parser("reindex", help="re-ingiere todas las sesiones")
    p.add_argument("--full", action="store_true", help="borra la BD y la reconstruye")
    p.set_defaults(func=cmd_reindex)

    p = sp.add_parser("import-history", help="ingesta de history (config history_sources o --path)")
    p.add_argument("--path")
    p.add_argument("--kind", choices=["bash", "zsh", "powershell"])
    p.add_argument("--project")
    p.set_defaults(func=cmd_import_history)
    return ap


def main(argv: list[str] | None = None) -> int:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except (AttributeError, ValueError):
            pass
    args = build_parser().parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    sys.exit(main())
