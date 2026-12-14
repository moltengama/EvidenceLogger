"""ZIP de evidencias: report.md, report.html, raw/<session_id>/..., manifest.json (+ verify)."""

from __future__ import annotations

import json
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path

from evidencelogger import __version__, config
from evidencelogger.export.report import build_report
from evidencelogger.store import compat
from evidencelogger.store.db import Store
from evidencelogger.store.integrity import recompute_chain, sha256_bytes, verify_chain

MANIFEST = "manifest.json"


def export_bundle(store: Store, project: str, finding_id: int | None = None, evidence_only: bool = True,
                  redact: bool = True, out_dir: Path | None = None, analyst: str | None = None) -> dict:
    """Genera <out>/<base>.zip, .md y .html. Devuelve {zip, md, html} (nombres) y rutas."""
    out_dir = Path(out_dir) if out_dir else config.exports_dir()
    out_dir.mkdir(parents=True, exist_ok=True)
    rep = build_report(store, project, finding_id, evidence_only, redact, analyst)
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    base = f"{rep.project}-{stamp}" + (f"-F{finding_id}" if finding_id is not None else "")
    n = 1
    while (out_dir / f"{base}.zip").exists():
        n += 1
        base = f"{rep.project}-{stamp}-{n}" + (f"-F{finding_id}" if finding_id is not None else "")

    files: dict[str, bytes] = {
        "report.md": rep.md.encode("utf-8"),
        "report.html": rep.html.encode("utf-8"),
    }
    sessions_meta = []
    for sid in rep.session_ids:
        s = store.get_session(sid)
        if not s:
            continue
        sessions_meta.append({"id": sid, "project": s["project"], "shell": s["shell"], "host": s["host"],
                              "user": s["user"], "started_at": s["started_at"]})
        d = Path(s["dir"] or "")
        if d.is_dir():
            for f in sorted(d.iterdir()):
                if f.is_file():
                    files[f"raw/{sid}/{f.name}"] = f.read_bytes()
        elif d.is_file():  # history: el "dir" es el propio archivo
            files[f"raw/{sid}/{d.name}"] = d.read_bytes()

    exported = {(c["session_id"], c["seq"]) for c in rep.commands}
    chains = {}
    for sid in rep.session_ids:
        chains[sid] = [dict(r, exported=(sid, r["seq"]) in exported) for r in store.session_chain(sid)]

    manifest = {
        "tool": f"EvidenceLogger {__version__}",
        "generated_at": rep.generated_at,
        "project": rep.project,
        "analyst": rep.analyst,
        "finding_id": finding_id,
        "evidence_only": evidence_only,
        "redacted": redact,
        "hash_algorithm": "sha256(prev_hash + canonical_json{session_id,seq,cmd,start,end,exit_code,output_sha256})",
        "files": {name: sha256_bytes(b) for name, b in sorted(files.items())},
        "sessions": sessions_meta,
        "commands": [{"id": c["id"], "session_id": c["session_id"], "seq": c["seq"], "hash": c["hash"],
                      "prev_hash": c["prev_hash"], "finding_id": c["finding_id"]} for c in rep.commands],
        "chains": chains,
    }
    zip_path = out_dir / f"{base}.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, b in files.items():
            z.writestr(name, b)
        z.writestr(MANIFEST, json.dumps(manifest, indent=2, ensure_ascii=False))
    (out_dir / f"{base}.md").write_bytes(files["report.md"])
    (out_dir / f"{base}.html").write_bytes(files["report.html"])
    return {"zip": zip_path.name, "md": f"{base}.md", "html": f"{base}.html",
            "zip_path": str(zip_path), "md_path": str(out_dir / f"{base}.md"),
            "html_path": str(out_dir / f"{base}.html"), "commands": len(rep.commands),
            "sessions": len(rep.session_ids)}


def verify(zip_path: Path | str) -> dict:
    """Recalcula sha256 de cada archivo, la continuidad de las cadenas y, si es posible,
    los hashes de comando re-parseando raw/ con parse_session."""
    res = {"ok": True, "zip": str(zip_path), "files_ok": 0, "files_bad": [], "missing": [], "extra": [],
           "chain_errors": [], "commands_checked": 0, "commands_bad": [], "reparsed_sessions": 0, "notes": []}
    with zipfile.ZipFile(zip_path) as z:
        names = set(z.namelist())
        if MANIFEST not in names:
            return {**res, "ok": False, "notes": ["manifest.json no encontrado"]}
        man = json.loads(z.read(MANIFEST).decode("utf-8"))
        for name, h in man.get("files", {}).items():
            if name not in names:
                res["missing"].append(name)
            elif sha256_bytes(z.read(name)) != h:
                res["files_bad"].append(name)
            else:
                res["files_ok"] += 1
        res["extra"] = sorted(names - set(man.get("files", {})) - {MANIFEST})

        for sid, chain in (man.get("chains") or {}).items():
            res["chain_errors"] += verify_chain(chain)

        # Comandos exportados presentes en su cadena
        chain_idx = {(r["session_id"], r["seq"]): r for ch in (man.get("chains") or {}).values() for r in ch}
        for c in man.get("commands", []):
            r = chain_idx.get((c["session_id"], c["seq"]))
            if not r or r["hash"] != c["hash"]:
                res["commands_bad"].append(f"{c['session_id']}#{c['seq']}: no coincide con la cadena")

        # Recalcular desde los archivos crudos
        with tempfile.TemporaryDirectory() as td:
            for sid, chain in (man.get("chains") or {}).items():
                prefix = f"raw/{sid}/"
                members = [n for n in names if n.startswith(prefix)]
                if not any(n == prefix + "session.json" for n in members):
                    res["notes"].append(f"{sid}: sin session.json en raw/, no se recalcula")
                    continue
                d = Path(td) / sid
                d.mkdir(parents=True)
                for n in members:
                    (d / n[len(prefix):]).write_bytes(z.read(n))
                try:
                    ps = compat.parse_session(d)
                except Exception as e:  # noqa: BLE001
                    res["notes"].append(f"{sid}: parse_session falló: {e!r}")
                    continue
                paused = set(ps.paused_seqs or ())
                cmds = sorted((c for c in ps.commands if c.seq not in paused), key=lambda c: c.seq)
                recomputed = {r["seq"]: r["hash"] for r in recompute_chain(sid, cmds)}
                res["reparsed_sessions"] += 1
                for r in chain:
                    if not r.get("exported"):
                        continue
                    res["commands_checked"] += 1
                    if recomputed.get(r["seq"]) != r["hash"]:
                        res["commands_bad"].append(f"{sid}#{r['seq']}: hash recalculado distinto")
    if compat.using_fallback()["parse_session"]:
        res["notes"].append("parse_session de respaldo (ingest/ no disponible): recálculo sin salida segmentada")
    res["ok"] = not (res["files_bad"] or res["missing"] or res["chain_errors"] or res["commands_bad"])
    return res
