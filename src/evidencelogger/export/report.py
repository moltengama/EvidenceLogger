"""Informe Markdown y HTML autocontenido (CSS embebido estilo terminal, sin recursos externos)."""

from __future__ import annotations

import getpass
import html
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

from evidencelogger import __version__, config
from evidencelogger.store import compat
from evidencelogger.store.db import Store

SEV_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}


@dataclass
class Report:
    project: str
    generated_at: str
    analyst: str
    redacted: bool
    finding_id: int | None
    evidence_only: bool
    findings: list[dict] = field(default_factory=list)
    commands: list[dict] = field(default_factory=list)
    md: str = ""
    html: str = ""

    @property
    def session_ids(self) -> list[str]:
        return sorted({c["session_id"] for c in self.commands})


# ------------------------------------------------------------------ formato
def fmt_ts(iso: str | None, epoch: float | None = None) -> str:
    dt = None
    if iso:
        try:
            dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        except ValueError:
            dt = None
    if dt is None and epoch:
        dt = datetime.fromtimestamp(epoch, timezone.utc).astimezone()
    if dt is None:
        return "?"
    if dt.tzinfo is None:
        dt = dt.astimezone()
    off = dt.strftime("%z")
    off = f"{off[:3]}:{off[3:]}" if off else ""
    ms = f".{dt.microsecond // 1000:03d}" if dt.microsecond else ""
    return f"{dt.strftime('%Y-%m-%d %H:%M:%S')}{ms} {off}".strip()


def fmt_duration(ms: int | None) -> str:
    if ms is None:
        return "?"
    if ms < 1000:
        return f"{ms} ms"
    s = ms / 1000
    if s < 60:
        return f"{s:.2f} s"
    m, s = divmod(int(round(s)), 60)
    if m < 60:
        return f"{m}m {s:02d}s"
    h, m = divmod(m, 60)
    return f"{h}h {m:02d}m {s:02d}s"


def header_line(c: dict) -> str:
    who = f"{c.get('user') or '?'}@{c.get('host') or '?'}"
    exit_s = "?" if c.get("exit_code") is None else str(c.get("exit_code"))
    return (f"[{fmt_ts(c.get('start'), c.get('start_epoch'))}] {who} ({c.get('shell') or '?'}) "
            f"{c.get('cwd') or ''} · exit {exit_s} · {fmt_duration(c.get('duration_ms'))}")


def _fence(text: str) -> str:
    runs = [len(m) for m in re.findall(r"`+", text)]
    return "`" * max(3, (max(runs) + 1) if runs else 3)


# ------------------------------------------------------------------ construcción
def _texts(c: dict, redact: bool, cfg: dict) -> tuple[str, str, str]:
    """(cmd, salida plana, salida ansi) ya redactados si procede."""
    if not redact:
        return c.get("cmd") or "", c.get("output_text") or "", c.get("output_ansi") or ""
    pats, ph = cfg.get("redact_patterns") or [], cfg.get("redact_placeholder") or "[REDACTED]"
    return (compat.redact(c.get("cmd") or "", pats, ph),
            compat.redact(c.get("output_text") or "", pats, ph),
            compat.redact(c.get("output_ansi") or "", pats, ph))


def build_report(store: Store, project: str, finding_id: int | None = None, evidence_only: bool = True,
                 redact: bool = True, analyst: str | None = None, cfg: dict | None = None) -> Report:
    cfg = cfg or config.load_config()
    project = config.safe_name(project)
    if finding_id is not None:
        f = store.get_finding(int(finding_id))
        if not f or f["project"] != project:
            raise KeyError(f"el hallazgo {finding_id} no existe en el proyecto {project}")
        findings = [f]
    else:
        findings = store.list_findings(project)
    findings.sort(key=lambda f: (SEV_ORDER.get((f.get("severity") or "info").lower(), 9), f["id"]))
    rep = Report(project=project, generated_at=datetime.now().astimezone().isoformat(timespec="seconds"),
                 analyst=analyst or cfg.get("analyst") or getpass.getuser(), redacted=redact,
                 finding_id=finding_id, evidence_only=evidence_only, findings=findings,
                 commands=store.export_commands(project, finding_id, evidence_only))
    rep.md = render_md(rep, store, cfg)
    rep.html = render_html(rep, store, cfg)
    return rep


def _groups(rep: Report) -> list[tuple[dict | None, list[dict]]]:
    by_f: dict[int | None, list[dict]] = {}
    for c in rep.commands:
        by_f.setdefault(c.get("finding_id"), []).append(c)
    out = [(f, by_f.pop(f["id"], [])) for f in rep.findings]
    rest = [c for cs in by_f.values() for c in cs]
    rest.sort(key=lambda c: (c.get("start_epoch") or 0, c["session_id"], c["seq"]))
    if rest:
        out.append((None, rest))
    return out


def render_md(rep: Report, store: Store, cfg: dict) -> str:
    L = [f"# Informe de evidencias — {rep.project}", "",
         f"- **Proyecto:** {rep.project}",
         f"- **Fecha:** {fmt_ts(rep.generated_at)}",
         f"- **Analista:** {rep.analyst}",
         f"- **Comandos incluidos:** {len(rep.commands)} "
         f"({'solo evidencias' if rep.evidence_only else 'todos'}; "
         f"{'salida redactada' if rep.redacted else 'SIN redactar'})",
         f"- **Sesiones:** {len(rep.session_ids)}",
         f"- **Generado por:** EvidenceLogger {__version__}", ""]
    L += ["## Resumen de hallazgos", ""]
    if rep.findings:
        L += ["| # | Hallazgo | Severidad | Evidencias |", "|---|---|---|---|"]
        for f in rep.findings:
            title = (f["title"] or "").replace("|", "\\|")
            L.append(f"| {f['id']} | {title} | {f.get('severity') or 'info'} | {f.get('evidence_count', 0)} |")
    else:
        L.append("_Sin hallazgos registrados._")
    L.append("")
    for f, cmds in _groups(rep):
        if f is None:
            L += ["## Sin hallazgo asociado", ""]
        else:
            L += [f"## Hallazgo {f['id']}: {f['title']}", "", f"**Severidad:** {f.get('severity') or 'info'}", ""]
            if f.get("description"):
                L += [f["description"], ""]
            if not cmds:
                L += ["_Sin evidencias asociadas._", ""]
        for i, c in enumerate(cmds, 1):
            cmd, out, _ = _texts(c, rep.redacted, cfg)
            body = f"$ {cmd}\n{out.rstrip()}" if out.strip() else f"$ {cmd}"
            fence = _fence(body)
            L += [f"### Evidencia {c['id']} — {c['session_id']} #{c['seq']}", "",
                  f"`{header_line(c)}`", ""]
            if c.get("note"):
                L += [f"> {line}" for line in c["note"].splitlines()] + [""]
            L += [f"{fence}console", body, fence, ""]
            if c.get("output_truncated"):
                L += ["_Salida truncada en la BD; el original completo está en raw/._", ""]
            L += [f"SHA-256 (cadena): `{c.get('hash')}`", ""]
    return "\n".join(L).rstrip() + "\n"


CSS = """
:root{--bg:#0d1117;--panel:#161b22;--fg:#c9d1d9;--mut:#8b949e;--acc:#58a6ff;--bd:#30363d}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);
font:15px/1.5 -apple-system,"Segoe UI",Roboto,sans-serif}main{max-width:1100px;margin:0 auto;padding:24px}
h1,h2,h3{color:#fff}h2{border-bottom:1px solid var(--bd);padding-bottom:6px;margin-top:40px}
.cover{border:1px solid var(--bd);background:var(--panel);border-radius:8px;padding:20px 24px}
.cover dl{display:grid;grid-template-columns:max-content 1fr;gap:4px 16px;margin:0}.cover dt{color:var(--mut)}
table{border-collapse:collapse;width:100%}th,td{border:1px solid var(--bd);padding:6px 10px;text-align:left}
th{background:var(--panel)}.sev{font-weight:600;text-transform:uppercase;font-size:12px;padding:2px 8px;border-radius:10px}
.sev-critical{background:#8b0000;color:#fff}.sev-high{background:#da3633;color:#fff}.sev-medium{background:#d29922;color:#000}
.sev-low{background:#1f6feb;color:#fff}.sev-info{background:#30363d;color:#fff}
.ev{border:1px solid var(--bd);border-radius:8px;margin:18px 0;overflow:hidden}
.ev-h{background:var(--panel);padding:8px 12px;font:12.5px/1.4 Consolas,"Cascadia Mono",Menlo,monospace;color:var(--mut)}
.ev-h b{color:var(--fg)}.note{padding:8px 12px;border-left:3px solid var(--acc);background:#0b2747;margin:0}
pre.term{margin:0;padding:12px;background:#010409;color:#e6edf3;overflow-x:auto;white-space:pre-wrap;
word-break:break-word;font:13px/1.45 Consolas,"Cascadia Mono",Menlo,monospace}
.prompt{color:#3fb950;font-weight:bold}.cmd{color:#fff;font-weight:bold}
.hash{padding:6px 12px;font:11.5px Consolas,monospace;color:var(--mut);border-top:1px solid var(--bd);word-break:break-all}
.trunc{color:#d29922;padding:4px 12px;font-size:12px}
.ansi-bold{font-weight:bold}.ansi-dim,.ansi-faint{opacity:.7}.ansi-italic{font-style:italic}
.ansi-underline{text-decoration:underline}.ansi-strike{text-decoration:line-through}
"""

_ANSI_COLORS = [("black", "#484f58", "#6e7681"), ("red", "#ff7b72", "#ffa198"), ("green", "#3fb950", "#56d364"),
                ("yellow", "#d29922", "#e3b341"), ("blue", "#58a6ff", "#79c0ff"), ("magenta", "#bc8cff", "#d2a8ff"),
                ("cyan", "#39c5cf", "#56d4dd"), ("white", "#b1bac4", "#ffffff")]


def _ansi_css() -> str:
    # Clases de ingest/ansi.py: ansi-fg-0..15 / ansi-bg-0..15 (0-7 normales, 8-15 brillantes).
    out = []
    for i, (_name, normal, bright) in enumerate(_ANSI_COLORS):
        out.append(f".ansi-fg-{i}{{color:{normal}}}.ansi-fg-{i + 8}{{color:{bright}}}")
        out.append(f".ansi-bg-{i}{{background:{normal}}}.ansi-bg-{i + 8}{{background:{bright}}}")
    out.append(".ansi-fg-inverse{color:#010409}.ansi-bg-inverse{background:#e6edf3}"
               ".ansi-hidden{visibility:hidden}")
    return "\n".join(out)


def _e(s) -> str:
    return html.escape("" if s is None else str(s))


def render_html(rep: Report, store: Store, cfg: dict) -> str:
    P = ["<!doctype html><html lang='es'><head><meta charset='utf-8'>",
         "<meta name='viewport' content='width=device-width,initial-scale=1'>",
         f"<title>Evidencias — {_e(rep.project)}</title><style>{CSS}{_ansi_css()}</style></head><body><main>",
         f"<h1>Informe de evidencias — {_e(rep.project)}</h1><section class='cover'><dl>",
         f"<dt>Proyecto</dt><dd>{_e(rep.project)}</dd>",
         f"<dt>Fecha</dt><dd>{_e(fmt_ts(rep.generated_at))}</dd>",
         f"<dt>Analista</dt><dd>{_e(rep.analyst)}</dd>",
         f"<dt>Comandos</dt><dd>{len(rep.commands)} ({'solo evidencias' if rep.evidence_only else 'todos'}; "
         f"{'salida redactada' if rep.redacted else '<b>SIN redactar</b>'})</dd>",
         f"<dt>Sesiones</dt><dd>{len(rep.session_ids)}</dd>",
         f"<dt>Herramienta</dt><dd>EvidenceLogger {_e(__version__)}</dd></dl></section>",
         "<h2>Resumen de hallazgos</h2>"]
    if rep.findings:
        P.append("<table><tr><th>#</th><th>Hallazgo</th><th>Severidad</th><th>Evidencias</th></tr>")
        for f in rep.findings:
            sev = (f.get("severity") or "info").lower()
            P.append(f"<tr><td>{f['id']}</td><td><a href='#f{f['id']}'>{_e(f['title'])}</a></td>"
                     f"<td><span class='sev sev-{_e(sev)}'>{_e(sev)}</span></td><td>{f.get('evidence_count', 0)}</td></tr>")
        P.append("</table>")
    else:
        P.append("<p><i>Sin hallazgos registrados.</i></p>")
    for f, cmds in _groups(rep):
        if f is None:
            P.append(f"<h2>Sin hallazgo asociado</h2>")
        else:
            sev = (f.get("severity") or "info").lower()
            P.append(f"<h2 id='f{f['id']}'>Hallazgo {f['id']}: {_e(f['title'])} "
                     f"<span class='sev sev-{_e(sev)}'>{_e(sev)}</span></h2>")
            if f.get("description"):
                P.append("<p>" + _e(f["description"]).replace("\n", "<br>") + "</p>")
            if not cmds:
                P.append("<p><i>Sin evidencias asociadas.</i></p>")
        for c in cmds:
            cmd, out, ansi = _texts(c, rep.redacted, cfg)
            out_html = compat.ansi_to_html(ansi) if ansi else _e(out)
            P.append(f"<div class='ev' id='c{c['id']}'><div class='ev-h'><b>Evidencia {c['id']}</b> · "
                     f"{_e(c['session_id'])} #{c['seq']}<br>{_e(header_line(c))}</div>")
            if c.get("note"):
                P.append("<p class='note'>" + _e(c["note"]).replace("\n", "<br>") + "</p>")
            P.append(f"<pre class='term'><span class='prompt'>$</span> <span class='cmd'>{_e(cmd)}</span>\n{out_html}</pre>")
            if c.get("output_truncated"):
                P.append("<div class='trunc'>Salida truncada en la BD; el original completo está en raw/.</div>")
            P.append(f"<div class='hash'>SHA-256 (cadena): {_e(c.get('hash'))}</div></div>")
    P.append("</main></body></html>\n")
    return "\n".join(P)
