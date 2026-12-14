/* EvidenceLogger — dashboard web (vanilla JS ES2020, sin dependencias).
 * Seguridad: todos los datos se insertan con textContent; la única excepción es
 * `output_html`, que el servidor genera ya escapado (ingest/ansi.py).
 */
(() => {
  "use strict";

  // ------------------------------------------------------------------ util
  const $ = (sel, root = document) => root.querySelector(sel);
  const PAGE = 100;

  function el(tag, props, ...children) {
    const n = document.createElement(tag);
    if (props) {
      for (const [k, v] of Object.entries(props)) {
        if (v == null || v === false) continue;
        if (k === "class") n.className = v;
        else if (k === "text") n.textContent = v;
        else if (k === "dataset") Object.assign(n.dataset, v);
        else if (k.startsWith("on") && typeof v === "function") n.addEventListener(k.slice(2), v);
        else if (k in n && typeof v !== "string") n[k] = v;
        else n.setAttribute(k, v === true ? "" : String(v));
      }
    }
    for (const c of children) {
      if (c == null || c === false) continue;
      n.append(c instanceof Node ? c : document.createTextNode(String(c)));
    }
    return n;
  }

  function ssGet(k) { try { return sessionStorage.getItem(k); } catch { return null; } }
  function ssSet(k, v) { try { sessionStorage.setItem(k, v); } catch { /* sin storage */ } }
  function lsGet(k) { try { return localStorage.getItem(k); } catch { return null; } }
  function lsSet(k, v) { try { localStorage.setItem(k, v); } catch { /* sin storage */ } }

  function toast(msg, kind = "") {
    const t = el("div", { class: "toast " + kind, text: msg });
    $("#toasts").append(t);
    setTimeout(() => t.remove(), kind === "error" ? 6000 : 2800);
  }

  function debounce(fn, ms) {
    let h;
    return (...a) => { clearTimeout(h); h = setTimeout(() => fn(...a), ms); };
  }

  async function copyText(text) {
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      const ta = el("textarea", { style: "position:fixed;top:-1000px;opacity:0" });
      ta.value = text;
      document.body.append(ta);
      ta.select();
      try { document.execCommand("copy"); } finally { ta.remove(); }
    }
    toast("Copiado al portapapeles", "ok");
  }

  // Hora "HH:MM:SS" tal como se grabó (hora local de la máquina, sin convertir)
  function hms(iso) {
    if (!iso) return "--:--:--";
    const m = /T(\d{2}:\d{2}:\d{2})/.exec(iso);
    if (m) return m[1];
    const d = new Date(iso);
    return isNaN(d) ? String(iso) : d.toLocaleTimeString("es-ES", { hour12: false });
  }
  function ymd(iso) {
    if (!iso) return "";
    const m = /^(\d{4}-\d{2}-\d{2})/.exec(iso);
    return m ? m[1] : "";
  }
  function fmtDur(ms) {
    if (ms == null || isNaN(ms)) return "—";
    ms = Number(ms);
    if (ms < 1000) return Math.round(ms) + "ms";
    const s = ms / 1000;
    if (s < 60) return s.toFixed(s < 10 ? 2 : 1) + "s";
    const m = Math.floor(s / 60), rs = Math.floor(s % 60);
    if (m < 60) return `${m}m${String(rs).padStart(2, "0")}s`;
    const h = Math.floor(m / 60);
    return `${h}h${String(m % 60).padStart(2, "0")}m`;
  }
  function shortCwd(cwd) {
    if (!cwd) return "";
    let c = String(cwd)
      .replace(/^Microsoft\.PowerShell\.Core\\FileSystem::/i, "")
      .replace(/^\/home\/[^/]+/, "~")
      .replace(/^\/root(?=\/|$)/, "~")
      .replace(/^\/mnt\/c\/Users\/[^/]+/i, "~")
      .replace(/^[A-Za-z]:\\Users\\[^\\]+/i, "~");
    const sep = c.includes("\\") ? "\\" : "/";
    const parts = c.split(sep).filter(Boolean);
    if (parts.length > 3) c = "…" + sep + parts.slice(-2).join(sep);
    return c;
  }
  function shellLabel(sh) {
    sh = (sh || "").toLowerCase();
    if (sh.startsWith("pow") || sh === "pwsh" || sh === "ps") return ["PS", "powershell"];
    if (sh === "zsh") return ["zsh", "zsh"];
    if (sh === "bash" || sh === "sh") return ["bash", "bash"];
    return [sh.slice(0, 4) || "?", "other"];
  }

  const SEVERITIES = [
    ["critical", "Crítica"], ["high", "Alta"], ["medium", "Media"], ["low", "Baja"], ["info", "Info"],
  ];
  const SEV_ALIASES = {
    critical: "critical", critica: "critical", "crítica": "critical", crit: "critical",
    high: "high", alta: "high", medium: "medium", media: "medium", med: "medium", moderate: "medium",
    low: "low", baja: "low", info: "info", informational: "info", informativa: "info",
  };
  const normSev = (s) => SEV_ALIASES[String(s || "").toLowerCase()] || "info";
  const sevLabel = (s) => (SEVERITIES.find(([k]) => k === normSev(s)) || [, "Info"])[1];

  // ------------------------------------------------------------------ API
  const urlParams = new URLSearchParams(location.search);
  let TOKEN = urlParams.get("token") || ssGet("evlog_token") || "";
  if (urlParams.get("token")) {
    ssSet("evlog_token", TOKEN);
    // Quita el token de la barra de direcciones (la cookie ya la fijó el servidor)
    urlParams.delete("token");
    const qs = urlParams.toString();
    try { history.replaceState(null, "", location.pathname + (qs ? "?" + qs : "") + location.hash); } catch { /* */ }
  }

  async function api(method, path, body) {
    const headers = { Accept: "application/json" };
    if (TOKEN) headers["X-Evlog-Token"] = TOKEN;
    if (body !== undefined) headers["Content-Type"] = "application/json";
    const res = await fetch(path, {
      method, headers, credentials: "same-origin", cache: "no-store",
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
    const ct = res.headers.get("content-type") || "";
    const data = ct.includes("json") ? await res.json().catch(() => null) : await res.text();
    if (!res.ok) {
      let msg = `${res.status} ${res.statusText}`;
      if (data && typeof data === "object" && data.detail) {
        msg += ": " + (typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail));
      }
      if (res.status === 401 || res.status === 403) msg += " (token inválido o ausente: abre el dashboard con `evlog open`)";
      const err = new Error(msg);
      err.status = res.status;
      throw err;
    }
    return data;
  }
  const qs = (o) => {
    const p = new URLSearchParams();
    for (const [k, v] of Object.entries(o)) if (v !== "" && v != null && v !== false) p.set(k, v === true ? "1" : v);
    const s = p.toString();
    return s ? "?" + s : "";
  };
  const asList = (d, key) => (Array.isArray(d) ? d : (d && (d[key] || d.items)) || []);

  // ------------------------------------------------------------------ estado
  const state = {
    status: {},
    projects: [],
    project: "",
    sessions: [],
    session: "", // "" = todas
    findings: [],
    items: [], // comandos cargados (orden del servidor: más reciente primero)
    byId: new Map(),
    nextBefore: null,
    loading: false,
    selectedId: null,
    detail: null,
    q: "",
    fEvidence: false,
    fFailed: false,
    fFinding: "",
    view: "commands",
    reqSeq: 0,
  };

  const sessionById = (id) => state.sessions.find((s) => s.id === id);
  const findingById = (id) => state.findings.find((f) => String(f.id) === String(id));

  // ------------------------------------------------------------------ status / proyectos
  async function loadStatus() {
    try {
      state.status = (await api("GET", "/api/status")) || {};
    } catch (e) {
      state.status = {};
      if (e.status === 401 || e.status === 403) toast(e.message, "error");
    }
    renderStatus();
  }
  function activeProjectName() {
    const s = state.status;
    const p = s.active_project ?? s.project ?? s.active;
    return typeof p === "object" && p ? p.name : p || "";
  }
  function renderStatus() {
    const s = state.status;
    const act = activeProjectName();
    $("#stActive").textContent = "activo: " + (act || "—");
    $("#stPaused").classList.toggle("hidden", !s.paused);
    const live = Number(s.live_sessions ?? s.live ?? s.live_windows ??
      state.sessions.filter((x) => x.live).length) || 0;
    const stLive = $("#stLive");
    stLive.textContent = `${live} en vivo`;
    stLive.classList.toggle("has-live", live > 0);
    $("#activateBtn").disabled = !state.project || state.project === act;
    $("#activateBtn").title = state.project === act ? "Este ya es el proyecto activo" :
      "Hacer este proyecto el activo para las ventanas nuevas";
  }

  async function loadProjects() {
    try {
      state.projects = asList(await api("GET", "/api/projects"), "projects")
        .map((p) => (typeof p === "string" ? { name: p } : p));
    } catch (e) { toast("No se pudieron cargar los proyectos: " + e.message, "error"); state.projects = []; }
    const names = state.projects.map((p) => p.name);
    const act = activeProjectName();
    if (!state.project || !names.includes(state.project)) {
      const saved = lsGet("evlog_project");
      state.project = names.includes(saved) ? saved : (names.includes(act) ? act : names[0] || act || "");
    }
    if (state.project && !names.includes(state.project)) state.projects.push({ name: state.project });
    const sel = $("#projectSelect");
    sel.replaceChildren(...state.projects.map((p) => {
      const o = el("option", { value: p.name, text: p.name + (p.name === act ? "  ●" : "") });
      if (p.description) o.title = p.description;
      return o;
    }));
    sel.value = state.project;
  }

  async function switchProject(name) {
    state.project = name;
    lsSet("evlog_project", name);
    state.session = "";
    state.fFinding = "";
    closeDetail();
    renderStatus();
    await Promise.all([loadSessions(), loadFindings()]);
    await loadCommands(true);
  }

  // ------------------------------------------------------------------ sesiones
  async function loadSessions() {
    if (!state.project) { state.sessions = []; renderSessions(); return; }
    try {
      state.sessions = asList(await api("GET", "/api/sessions" + qs({ project: state.project })), "sessions");
    } catch (e) { toast("Error cargando sesiones: " + e.message, "error"); state.sessions = []; }
    state.sessions.sort((a, b) => String(b.started_at || "").localeCompare(String(a.started_at || "")));
    if (state.session && !sessionById(state.session)) state.session = "";
    renderSessions();
    renderStatus();
  }
  const reloadSessionsSoon = debounce(() => { loadSessions(); loadStatus(); }, 400);

  function renderSessions() {
    const ul = $("#sessionList");
    const total = state.sessions.reduce((n, s) => n + (Number(s.commands) || 0), 0);
    const live = state.sessions.filter((s) => s.live).length;
    $("#sessionsMeta").textContent = `${state.sessions.length} · ${live} en vivo`;
    const all = el("li", {
      class: "session" + (state.session === "" ? " selected" : ""), role: "option",
      "aria-selected": String(state.session === ""), dataset: { id: "" }, tabindex: "0",
    },
    el("span", { class: "shell shell-all", text: "∑" }),
    el("span", { class: "s-title", text: "Todas" }),
    el("span", { class: "s-right", text: String(total) }),
    el("span", { class: "s-sub", text: "línea de tiempo unificada" }));
    const rows = state.sessions.map((s) => {
      const [lbl, cls] = shellLabel(s.shell);
      const started = s.started_at ? `${ymd(s.started_at).slice(5)} ${hms(s.started_at)}` : "";
      return el("li", {
        class: "session" + (state.session === s.id ? " selected" : ""), role: "option",
        "aria-selected": String(state.session === s.id), dataset: { id: s.id }, tabindex: "0", title: s.id,
      },
      el("span", { class: "shell shell-" + cls, text: lbl }),
      el("span", { class: "s-title", text: `${s.user || "?"}@${s.host || "?"}` }),
      el("span", { class: "s-right" },
        el("span", { class: "live-dot" + (s.live ? " on" : ""), title: s.live ? "En vivo" : (s.closed ? "Cerrada" : "Inactiva") }),
        String(s.commands ?? 0)),
      el("span", { class: "s-sub", text: `${started}${s.os ? " · " + s.os : ""}${s.live ? " · en vivo" : s.closed ? " · cerrada" : " · inactiva"}` }));
    });
    ul.replaceChildren(all, ...rows);
    const sess = sessionById(state.session);
    $("#commandsTitle").textContent = sess ? `${shellLabel(sess.shell)[0]} ${sess.user || ""}@${sess.host || ""} · ${hms(sess.started_at)}` : "Línea de tiempo";
  }

  function selectSession(id) {
    if (state.session === id) return;
    state.session = id;
    renderSessions();
    loadCommands(true);
  }

  // ------------------------------------------------------------------ hallazgos
  async function loadFindings() {
    if (!state.project) { state.findings = []; renderFindingsAll(); return; }
    try {
      state.findings = asList(await api("GET", "/api/findings" + qs({ project: state.project })), "findings");
    } catch (e) { toast("Error cargando hallazgos: " + e.message, "error"); state.findings = []; }
    const order = Object.fromEntries(SEVERITIES.map(([k], i) => [k, i]));
    state.findings.sort((a, b) => order[normSev(a.severity)] - order[normSev(b.severity)] || (a.id - b.id));
    if (state.fFinding && !findingById(state.fFinding)) state.fFinding = "";
    renderFindingsAll();
  }
  const reloadFindingsSoon = debounce(loadFindings, 300);

  function renderFindingsAll() {
    $("#findingsCount").textContent = String(state.findings.length);
    const f = $("#fFinding");
    f.replaceChildren(el("option", { value: "", text: "Todos los hallazgos" }),
      ...state.findings.map((x) => el("option", { value: String(x.id), text: `[${sevLabel(x.severity)}] ${x.title}` })));
    f.value = state.fFinding;
    if (state.detail) renderDetailFinding();
    renderList();
    if (state.view === "findings") renderFindingsView();
  }

  function sevSelect(value, onchange) {
    const s = el("select", { title: "Severidad", onchange });
    for (const [k, l] of SEVERITIES) s.append(el("option", { value: k, text: l }));
    s.value = normSev(value);
    return s;
  }

  function renderFindingsView() {
    const box = $("#findingsList");
    if (!state.findings.length) {
      box.replaceChildren(el("div", { class: "empty" },
        el("p", { text: "Este proyecto aún no tiene hallazgos." }),
        el("p", { class: "muted small", text: "Créalos aquí o desde el detalle de un comando (+ Hallazgo)." })));
      return;
    }
    box.replaceChildren(...state.findings.map((f) => {
      const sev = normSev(f.severity);
      const desc = el("textarea", { rows: 3, placeholder: "Descripción del hallazgo (impacto, recomendación…)" });
      desc.value = f.description || "";
      const saveState = el("span", { class: "muted small" });
      const saveDesc = async () => {
        if (desc.value === (f.description || "")) return;
        try {
          await api("PATCH", `/api/findings/${f.id}`, { description: desc.value });
          f.description = desc.value;
          saveState.textContent = "guardado";
          setTimeout(() => { saveState.textContent = ""; }, 1800);
        } catch (e) { toast("No se pudo guardar: " + e.message, "error"); }
      };
      desc.addEventListener("blur", saveDesc);
      desc.addEventListener("keydown", (ev) => { if (ev.key === "Enter" && (ev.ctrlKey || ev.metaKey)) saveDesc(); });
      const count = Number(f.evidence_count ?? f.evidences ?? 0);
      return el("article", { class: "finding-card sevb-" + sev, dataset: { id: f.id } },
        el("div", { class: "f-head" },
          el("span", { class: "badge sev-" + sev, text: sevLabel(sev) }),
          el("span", { class: "f-title", text: f.title }),
          sevSelect(sev, async (ev) => {
            try {
              await api("PATCH", `/api/findings/${f.id}`, { severity: ev.target.value });
              f.severity = ev.target.value;
              loadFindings();
            } catch (e) { toast("No se pudo cambiar la severidad: " + e.message, "error"); }
          })),
        el("div", { class: "f-meta", text: `#${f.id} · ${count} evidencia${count === 1 ? "" : "s"}${f.created_at ? " · creado " + String(f.created_at).replace("T", " ").slice(0, 16) : ""}` }),
        desc,
        el("div", { class: "f-actions" },
          el("button", { class: "btn", type: "button", text: "Ver evidencias", onclick: () => {
            state.fFinding = String(f.id);
            $("#fFinding").value = state.fFinding;
            setView("commands");
            loadCommands(true);
          } }),
          el("button", { class: "btn primary", type: "button", text: "Exportar", onclick: (ev) => doExport(f.id, ev.currentTarget) }),
          saveState,
          el("span", { class: "spacer" }),
          el("button", { class: "btn danger small", type: "button", text: "Eliminar", onclick: async () => {
            if (!confirm(`¿Eliminar el hallazgo «${f.title}»? Los comandos asociados quedarán sin hallazgo.`)) return;
            try { await api("DELETE", `/api/findings/${f.id}`); toast("Hallazgo eliminado", "ok"); await loadFindings(); loadCommands(true); }
            catch (e) { toast("No se pudo eliminar: " + e.message, "error"); }
          } })));
    }));
  }

  async function createFinding() {
    const dlg = $("#findingDialog");
    const form = $("#findingForm");
    form.reset();
    return new Promise((resolve) => {
      const onClose = async () => {
        dlg.removeEventListener("close", onClose);
        if (dlg.returnValue !== "ok") return resolve(null);
        const fd = new FormData(form);
        try {
          const f = await api("POST", "/api/findings", {
            project: state.project, title: String(fd.get("title")).trim(),
            severity: fd.get("severity"), description: String(fd.get("description") || ""),
          });
          await loadFindings();
          toast("Hallazgo creado", "ok");
          resolve(f && (f.id != null ? f : f.finding) || null);
        } catch (e) { toast("No se pudo crear el hallazgo: " + e.message, "error"); resolve(null); }
      };
      dlg.returnValue = "";
      dlg.addEventListener("close", onClose);
      dlg.showModal();
    });
  }

  // ------------------------------------------------------------------ exportar
  function exportHref(v) {
    if (!v) return null;
    v = String(v);
    if (/^(https?:)?\/\//.test(v) || v.startsWith("/")) return v;
    const name = v.split(/[\\/]/).pop();
    return "/api/exports/" + encodeURIComponent(name);
  }
  async function doExport(findingId, btn) {
    if (btn) btn.disabled = true;
    try {
      const body = { project: state.project, evidence_only: true, redact: true };
      if (findingId != null) body.finding_id = findingId;
      const res = await api("POST", "/api/export", body);
      const links = $("#exportLinks");
      const entries = [["zip", "ZIP + manifiesto"], ["md", "Markdown"], ["html", "HTML"]]
        .map(([k, label]) => [label, exportHref(res && res[k])]).filter(([, h]) => h);
      if (!entries.length) throw new Error("respuesta sin enlaces");
      links.replaceChildren(...entries.map(([label, href]) =>
        el("li", null, el("a", { href, download: "", target: "_blank", rel: "noopener", text: label }),
          " ", el("span", { class: "muted small", text: decodeURIComponent(href.split("/").pop()) }))));
      $("#exportResult").hidden = false;
    } catch (e) {
      toast("Error al exportar: " + e.message, "error");
    } finally { if (btn) btn.disabled = false; }
  }

  // ------------------------------------------------------------------ comandos
  function currentFilters() {
    return {
      project: state.project, session: state.session, q: state.q,
      evidence: state.fEvidence, finding: state.fFinding,
    };
  }
  function clientMatch(c) {
    if (state.fFailed && !isFail(c)) return false;
    return true;
  }
  function liveMatch(c) {
    if (c.project && c.project !== state.project) return false;
    if (state.session && c.session_id !== state.session) return false;
    if (state.fEvidence && !c.evidence) return false;
    if (state.fFinding && String(c.finding_id) !== state.fFinding) return false;
    if (state.q) {
      const hay = ((c.cmd || "") + "\n" + (c.preview || c.output_preview || "")).toLowerCase();
      if (!state.q.toLowerCase().split(/\s+/).filter(Boolean).every((w) => hay.includes(w.replace(/^"|"$/g, "")))) return false;
    }
    return clientMatch(c);
  }
  const isFail = (c) => c.exit_code != null ? Number(c.exit_code) !== 0 : c.ok === false;

  async function loadCommands(reset) {
    if (!state.project) { state.items = []; state.byId.clear(); renderList(); return; }
    if (state.loading && !reset) return;
    const my = ++state.reqSeq;
    state.loading = true;
    if (reset) {
      state.items = []; state.byId.clear(); state.nextBefore = null;
      $("#listStatus").textContent = "cargando…";
      renderList();
    }
    try {
      let added = 0, guard = 0;
      // Con filtros que el servidor no conoce (exit≠0), sigue paginando hasta tener suficientes
      do {
        const params = { ...currentFilters(), limit: PAGE };
        if (state.nextBefore != null) params.before_id = state.nextBefore;
        const d = await api("GET", "/api/commands" + qs(params));
        if (my !== state.reqSeq) return;
        const items = asList(d, "commands");
        for (const c of items) {
          if (state.byId.has(c.id)) continue;
          state.byId.set(c.id, c);
          state.items.push(c);
          if (clientMatch(c)) added++;
        }
        state.nextBefore = d && !Array.isArray(d) ? (d.next_before_id ?? null) :
          (items.length >= PAGE ? items[items.length - 1].id : null);
        guard++;
      } while (state.fFailed && added < 30 && state.nextBefore != null && guard < 6);
      $("#listStatus").textContent = "";
    } catch (e) {
      if (my !== state.reqSeq) return;
      $("#listStatus").textContent = "error: " + e.message;
      toast("Error cargando comandos: " + e.message, "error");
    } finally {
      if (my === state.reqSeq) state.loading = false;
    }
    renderList();
  }
  const reloadCommandsSoon = debounce(() => loadCommands(true), 250);

  function visibleItems() { return state.items.filter(clientMatch); }

  function renderRow(c) {
    const f = c.finding_id != null ? findingById(c.finding_id) : null;
    const xcls = c.exit_code == null ? (c.ok === false ? "fail" : "unk") : (Number(c.exit_code) === 0 ? "ok" : "fail");
    const sess = !state.session ? sessionById(c.session_id) : null;
    const tags = el("span", { class: "tags" },
      sess ? el("span", { class: "badge sess", text: shellLabel(sess.shell)[0], title: c.session_id }) : null,
      f ? el("span", { class: "badge sev-" + normSev(f.severity), text: f.title, title: `Hallazgo: ${f.title} (${sevLabel(f.severity)})` }) :
        (c.finding_id != null ? el("span", { class: "badge sev-info", text: "#" + c.finding_id }) : null),
      c.source && c.source !== "recorded" ? el("span", { class: "badge src", text: c.source === "history" ? "solo cmd" : c.source }) : null,
      c.note ? el("span", { class: "badge src", text: "nota", title: c.note }) : null);
    const li = el("li", {
      class: "cmd-row" + (c.id === state.selectedId ? " selected" : "") + (c._fresh ? " fresh" : ""),
      role: "option", "aria-selected": String(c.id === state.selectedId), dataset: { id: c.id },
      title: `${c.start || ""}${c.cwd ? "\n" + c.cwd : ""}`,
    },
    el("span", { class: "t", text: hms(c.start) }),
    el("span", { class: "d", text: fmtDur(c.duration_ms) }),
    el("span", { class: "x " + xcls, text: c.exit_code == null ? (c.ok === false ? "✗" : "·") : String(c.exit_code) }),
    el("span", { class: "w", text: shortCwd(c.cwd) }),
    el("span", { class: "main" },
      el("div", { class: "c" }, c.evidence ? el("span", { class: "star", text: "★", title: "Evidencia" }) : null,
        tags.childNodes.length ? tags : null, c.cmd || ""),
      (c.preview || c.output_preview) ? el("div", { class: "p", text: String(c.preview || c.output_preview).split(/\r?\n/)[0] }) : null));
    c._fresh = false;
    return li;
  }

  function renderList() {
    const ol = $("#commandList");
    const scroll = ol.scrollTop;
    const items = visibleItems();
    const frag = document.createDocumentFragment();
    let lastDay = null;
    for (const c of items) {
      const day = ymd(c.start);
      if (day && day !== lastDay) {
        frag.append(el("li", { class: "day-sep", "aria-hidden": "true", text: day }));
        lastDay = day;
      }
      frag.append(renderRow(c));
    }
    if (!items.length && !state.loading) {
      frag.append(el("li", { class: "empty", text: state.project ?
        (state.q || state.fEvidence || state.fFailed || state.fFinding ? "Ningún comando coincide con los filtros." : "Aún no hay comandos grabados en esta vista.") :
        "No hay proyectos." }));
    }
    ol.replaceChildren(frag);
    ol.scrollTop = scroll;
    $("#loadMoreBtn").hidden = state.nextBefore == null;
    $("#commandsMeta").textContent = `${items.length}${state.nextBefore != null ? "+" : ""} comandos`;
  }

  function upsertCommand(c, { live = false } = {}) {
    const ex = state.byId.get(c.id);
    if (ex) {
      Object.assign(ex, c);
      if (live && state.selectedId === c.id) refreshDetail();
      renderList();
      return;
    }
    if (!live || !liveMatch(c)) return;
    c._fresh = true;
    state.byId.set(c.id, c);
    // Insertar arriba manteniendo orden descendente por inicio
    const key = (x) => Number(x.start_epoch) || Date.parse(x.start) || 0;
    const k = key(c);
    let idx = state.items.findIndex((x) => key(x) <= k);
    if (idx < 0) idx = state.items.length;
    state.items.splice(idx, 0, c);
    renderList();
  }

  // ------------------------------------------------------------------ detalle
  async function selectCommand(id, { scroll = true } = {}) {
    id = Number(id);
    state.selectedId = id;
    for (const n of document.querySelectorAll(".cmd-row.selected")) { n.classList.remove("selected"); n.setAttribute("aria-selected", "false"); }
    const row = document.querySelector(`.cmd-row[data-id="${id}"]`);
    if (row) {
      row.classList.add("selected"); row.setAttribute("aria-selected", "true");
      if (scroll) row.scrollIntoView({ block: "nearest" });
    }
    await refreshDetail();
    if (window.matchMedia("(max-width: 900px)").matches && scroll === "detail") {
      $("#detailPane").scrollIntoView({ behavior: "smooth", block: "start" });
    }
  }

  async function refreshDetail() {
    const id = state.selectedId;
    if (id == null) return;
    try {
      const d = await api("GET", `/api/commands/${id}`);
      if (state.selectedId !== id) return;
      state.detail = d;
      const ex = state.byId.get(id);
      if (ex) {
        for (const k of ["evidence", "finding_id", "note", "exit_code", "ok", "end", "duration_ms", "preview"]) if (k in d) ex[k] = d[k];
      }
      renderDetail();
    } catch (e) { toast("Error cargando detalle: " + e.message, "error"); }
  }

  function closeDetail() {
    state.selectedId = null; state.detail = null;
    $("#detail").hidden = true; $("#detailEmpty").hidden = false;
    for (const n of document.querySelectorAll(".cmd-row.selected")) n.classList.remove("selected");
  }

  function metaRow(dl, label, value, { copy = false, mono = true, cls = "" } = {}) {
    const dd = el("dd");
    const v = el("span", { class: cls || null, text: value == null || value === "" ? "—" : String(value), title: copy && value ? String(value) : null });
    if (!mono) v.style.fontFamily = "var(--sans)";
    dd.append(v);
    if (copy && value) dd.append(el("button", { class: "btn small", type: "button", text: "copiar", onclick: () => copyText(String(value)) }));
    dl.append(el("dt", { text: label }), dd);
  }

  function renderDetail() {
    const d = state.detail;
    if (!d) return;
    $("#detailEmpty").hidden = true;
    $("#detail").hidden = false;
    $("#dCmd").textContent = d.cmd || "";
    const s = d.session || sessionById(d.session_id) || {};
    const dl = $("#dMeta");
    dl.replaceChildren();
    metaRow(dl, "Inicio", d.start);
    metaRow(dl, "Fin", d.end);
    metaRow(dl, "Duración", d.duration_ms != null ? `${fmtDur(d.duration_ms)} (${d.duration_ms} ms)` : null);
    const exitTxt = d.exit_code == null ? (d.ok === false ? "error (sin código)" : "—") : String(d.exit_code);
    metaRow(dl, "Exit", exitTxt, { cls: "x " + (d.exit_code == null ? (d.ok === false ? "fail" : "unk") : Number(d.exit_code) === 0 ? "ok" : "fail") });
    metaRow(dl, "cwd", d.cwd, { copy: true });
    metaRow(dl, "Sesión", `${d.session_id || s.id || ""}  #${d.seq ?? ""}`);
    if (s.shell || s.host) metaRow(dl, "Shell", `${s.shell || "?"} · ${s.user || "?"}@${s.host || "?"}${s.os ? " · " + s.os : ""}`);
    if (d.source && d.source !== "recorded") metaRow(dl, "Origen", d.source === "history" ? "history (solo comando, sin salida)" : d.source);
    metaRow(dl, "hash", d.hash, { copy: true, cls: "hash" });
    metaRow(dl, "prev_hash", d.prev_hash, { copy: true, cls: "hash" });

    const out = $("#dOutput");
    if (d.output_html) {
      out.innerHTML = d.output_html; // generado y escapado por el servidor (ingest/ansi.py)
    } else if (d.output_text) {
      out.textContent = d.output_text;
    } else {
      out.replaceChildren(el("span", { class: "no-output", text: "(sin salida)" }));
    }
    if (d.output_truncated) out.append(el("span", { class: "truncated", text: "[salida truncada: el raw completo está en la carpeta de la sesión]" }));
    out.scrollTop = 0;
    const lines = (d.output_text || "").split("\n").length;
    $("#dOutInfo").textContent = d.output_text ? `${lines} línea${lines === 1 ? "" : "s"} · ${(d.output_text.length / 1024).toFixed(1)} KB` : "";

    renderDetailEvidence();
    renderDetailFinding();
    const note = $("#dNote");
    if (note.dataset.id !== String(d.id)) $("#dNoteState").textContent = "";
    if (document.activeElement !== note || note.dataset.id !== String(d.id)) {
      note.value = d.note || "";
      note.dataset.id = String(d.id);
    }
  }
  function renderDetailEvidence() {
    const b = $("#dEvidenceBtn");
    const on = !!(state.detail && state.detail.evidence);
    b.setAttribute("aria-pressed", String(on));
    b.textContent = on ? "★ Evidencia" : "☆ Marcar evidencia";
  }
  function renderDetailFinding() {
    const s = $("#dFinding");
    s.replaceChildren(el("option", { value: "", text: "— sin hallazgo —" }),
      ...state.findings.map((f) => el("option", { value: String(f.id), text: `[${sevLabel(f.severity)}] ${f.title}` })));
    s.value = state.detail && state.detail.finding_id != null ? String(state.detail.finding_id) : "";
  }

  async function patchCommand(id, body) {
    const res = await api("PATCH", `/api/commands/${id}`, body);
    const upd = res && typeof res === "object" && res.id != null ? res : body;
    const ex = state.byId.get(id);
    if (ex) for (const k of ["evidence", "finding_id", "note"]) if (k in upd) ex[k] = upd[k];
    if (state.detail && state.detail.id === id) for (const k of ["evidence", "finding_id", "note"]) if (k in upd) state.detail[k] = upd[k];
    return upd;
  }

  async function toggleEvidence() {
    const d = state.detail;
    if (!d) return;
    const val = !d.evidence;
    try {
      await patchCommand(d.id, { evidence: val });
      renderDetailEvidence();
      renderList();
      toast(val ? "Marcado como evidencia ★" : "Evidencia desmarcada", "ok");
      if (d.finding_id != null) reloadFindingsSoon();
    } catch (e) { toast("No se pudo cambiar la evidencia: " + e.message, "error"); }
  }

  async function setDetailFinding(fid) {
    const d = state.detail;
    if (!d) return;
    try {
      const body = { finding_id: fid === "" || fid == null ? null : Number(fid) };
      // Asociar a un hallazgo implica que es evidencia
      if (body.finding_id != null && !d.evidence) body.evidence = true;
      await patchCommand(d.id, body);
      renderDetailEvidence();
      renderDetailFinding();
      renderList();
      reloadFindingsSoon();
    } catch (e) { toast("No se pudo asociar el hallazgo: " + e.message, "error"); renderDetailFinding(); }
  }

  async function saveNote() {
    const d = state.detail;
    if (!d) return;
    const v = $("#dNote").value;
    try {
      await patchCommand(d.id, { note: v });
      $("#dNoteState").textContent = "guardada ✓";
      renderList();
    } catch (e) { toast("No se pudo guardar la nota: " + e.message, "error"); }
  }

  function detailMarkdown() {
    const d = state.detail;
    const s = d.session || sessionById(d.session_id) || {};
    const f = d.finding_id != null ? findingById(d.finding_id) : null;
    const fence = (t) => { const m = (t.match(/`{3,}/g) || []).reduce((a, x) => Math.max(a, x.length), 2); return "`".repeat(m + 1); };
    const out = d.output_text || "";
    const lines = [
      `### \`${(d.cmd || "").split("\n")[0].replace(/`/g, "'").slice(0, 120)}\``,
      "",
      `- **Inicio:** ${d.start || "—"}`,
      `- **Fin:** ${d.end || "—"} (${fmtDur(d.duration_ms)})`,
      `- **Exit:** ${d.exit_code ?? "—"}`,
      `- **cwd:** \`${d.cwd || "—"}\``,
      `- **Sesión:** ${d.session_id || ""} #${d.seq ?? ""}${s.host ? ` (${s.shell || ""} ${s.user || ""}@${s.host})` : ""}`,
      f ? `- **Hallazgo:** ${f.title} (${sevLabel(f.severity)})` : null,
      d.hash ? `- **SHA-256:** \`${d.hash}\`` : null,
      d.note ? `- **Nota:** ${d.note}` : null,
      "",
    ].filter((x) => x !== null);
    const f1 = fence(d.cmd || "");
    lines.push(f1 + "shell", d.cmd || "", f1, "");
    const f2 = fence(out);
    lines.push(f2 + "text", out.replace(/\s+$/, ""), f2);
    if (d.output_truncated) lines.push("", "_(salida truncada)_");
    return lines.join("\n") + "\n";
  }

  // ------------------------------------------------------------------ SSE
  let es = null, esRetry = 0, esTimer = null, wasDown = false;
  function setConn(st, label) {
    const c = $("#connState");
    c.dataset.state = st;
    $(".conn-label", c).textContent = label;
  }
  function parseData(ev) { try { return JSON.parse(ev.data); } catch { return null; } }

  function connectSSE() {
    clearTimeout(esTimer);
    if (es) { try { es.close(); } catch { /* */ } }
    setConn("connecting", "conectando…");
    es = new EventSource("/api/events", { withCredentials: true });
    es.onopen = () => {
      esRetry = 0;
      setConn("open", "en vivo");
      if (wasDown) { wasDown = false; resync(); }
    };
    es.onerror = () => {
      wasDown = true;
      if (es.readyState === EventSource.CLOSED) {
        // El navegador no reintenta (p. ej. 401/500): reconexión manual con backoff
        const delay = Math.min(30000, 1000 * 2 ** esRetry++);
        setConn("closed", `desconectado · reintento en ${Math.round(delay / 1000)}s`);
        esTimer = setTimeout(connectSSE, delay);
      } else {
        setConn("connecting", "reconectando…");
      }
    };
    es.addEventListener("command", (ev) => {
      const d = parseData(ev);
      if (!d) return;
      const c = d.command && typeof d.command === "object" ? d.command : d;
      if (c.project && c.project !== state.project) return;
      if (c.id != null && c.cmd != null) upsertCommand(c, { live: true });
      else if (c.id != null) {
        api("GET", `/api/commands/${c.id}`).then((full) => upsertCommand(full, { live: true })).catch(() => {});
      } else reloadCommandsSoon();
      reloadSessionsSoon();
    });
    es.addEventListener("session", (ev) => {
      const d = parseData(ev) || {};
      const s = d.session || d;
      if (!s.project || s.project === state.project || sessionById(s.id)) reloadSessionsSoon();
      else loadStatus();
    });
    es.addEventListener("finding", (ev) => {
      const d = parseData(ev) || {};
      const f = d.finding || d;
      if (!f.project || f.project === state.project) reloadFindingsSoon();
    });
    es.addEventListener("project", () => { loadProjects(); loadStatus(); });
    es.addEventListener("status", () => loadStatus());
  }

  async function resync() {
    await Promise.all([loadStatus(), loadSessions(), loadFindings()]);
    try {
      const d = await api("GET", "/api/commands" + qs({ ...currentFilters(), limit: PAGE }));
      for (const c of asList(d, "commands").reverse()) upsertCommand(c, { live: true });
    } catch { /* se reintentará */ }
  }

  // ------------------------------------------------------------------ vista
  function setView(v) {
    state.view = v;
    for (const t of document.querySelectorAll(".tab")) {
      const on = t.dataset.view === v;
      t.classList.toggle("active", on);
      t.setAttribute("aria-selected", String(on));
    }
    $("#commandsView").hidden = v !== "commands";
    $("#findingsView").hidden = v !== "findings";
    if (v === "findings") renderFindingsView();
  }

  function moveSelection(delta) {
    const items = visibleItems();
    if (!items.length) return;
    let i = items.findIndex((c) => c.id === state.selectedId);
    i = i < 0 ? (delta > 0 ? 0 : items.length - 1) : Math.max(0, Math.min(items.length - 1, i + delta));
    selectCommand(items[i].id);
    if (i >= items.length - 3 && state.nextBefore != null) loadCommands(false);
  }

  // ------------------------------------------------------------------ eventos UI
  function bind() {
    $("#projectSelect").addEventListener("change", (e) => switchProject(e.target.value));
    $("#activateBtn").addEventListener("click", async () => {
      try {
        await api("POST", "/api/projects/active", { name: state.project });
        toast(`Proyecto activo: ${state.project}`, "ok");
        await loadStatus(); await loadProjects();
      } catch (e) { toast("No se pudo activar: " + e.message, "error"); }
    });
    $("#newProjectBtn").addEventListener("click", () => { $("#projectForm").reset(); $("#projectDialog").returnValue = ""; $("#projectDialog").showModal(); });
    $("#projectDialog").addEventListener("close", async () => {
      const dlg = $("#projectDialog");
      if (dlg.returnValue !== "ok") return;
      const fd = new FormData($("#projectForm"));
      const name = String(fd.get("name") || "").trim();
      if (!name) return;
      try {
        const p = await api("POST", "/api/projects", { name, description: String(fd.get("description") || "") });
        const real = (p && (p.name || (p.project && p.project.name))) || name;
        if (fd.get("activate")) await api("POST", "/api/projects/active", { name: real });
        state.project = real;
        await loadStatus(); await loadProjects();
        await switchProject(real);
        toast(`Proyecto «${real}» creado`, "ok");
      } catch (e) { toast("No se pudo crear el proyecto: " + e.message, "error"); }
    });
    for (const b of document.querySelectorAll("dialog [data-close]")) b.addEventListener("click", (e) => e.target.closest("dialog").close("cancel"));

    $("#searchInput").addEventListener("input", debounce((e) => { state.q = e.target.value.trim(); loadCommands(true); }, 300));
    $("#searchInput").addEventListener("keydown", (e) => { if (e.key === "Escape") { e.target.value = ""; state.q = ""; e.target.blur(); loadCommands(true); } });
    $("#fEvidence").addEventListener("change", (e) => { state.fEvidence = e.target.checked; loadCommands(true); });
    $("#fFailed").addEventListener("change", (e) => { state.fFailed = e.target.checked; loadCommands(true); });
    $("#fFinding").addEventListener("change", (e) => { state.fFinding = e.target.value; loadCommands(true); });

    for (const t of document.querySelectorAll(".tab")) t.addEventListener("click", () => setView(t.dataset.view));
    $("#exportProjectBtn").addEventListener("click", (e) => doExport(null, e.currentTarget));
    $("#exportClose").addEventListener("click", () => { $("#exportResult").hidden = true; });
    $("#fvNewBtn").addEventListener("click", () => createFinding());

    $("#sessionList").addEventListener("click", (e) => { const li = e.target.closest(".session"); if (li) selectSession(li.dataset.id); });
    $("#sessionList").addEventListener("keydown", (e) => { if (e.key === "Enter") { const li = e.target.closest(".session"); if (li) selectSession(li.dataset.id); } });
    $("#commandList").addEventListener("click", (e) => { const li = e.target.closest(".cmd-row"); if (li) selectCommand(li.dataset.id, { scroll: "detail" }); });
    $("#commandList").addEventListener("scroll", (e) => {
      const ol = e.target;
      if (state.nextBefore != null && !state.loading && ol.scrollTop + ol.clientHeight > ol.scrollHeight - 80) loadCommands(false);
    });
    $("#loadMoreBtn").addEventListener("click", () => loadCommands(false));

    $("#dEvidenceBtn").addEventListener("click", toggleEvidence);
    $("#dFinding").addEventListener("change", (e) => setDetailFinding(e.target.value));
    $("#dNewFindingBtn").addEventListener("click", async () => {
      const f = await createFinding();
      if (f && f.id != null) await setDetailFinding(f.id);
    });
    $("#dCopyMdBtn").addEventListener("click", () => state.detail && copyText(detailMarkdown()));
    $("#dCopyOutBtn").addEventListener("click", () => state.detail && copyText(state.detail.output_text || $("#dOutput").textContent));
    $("#dSaveNoteBtn").addEventListener("click", saveNote);
    const wrap = $("#dWrap");
    wrap.checked = lsGet("evlog_wrap") === "1";
    $("#dOutput").classList.toggle("wrap", wrap.checked);
    wrap.addEventListener("change", () => { $("#dOutput").classList.toggle("wrap", wrap.checked); lsSet("evlog_wrap", wrap.checked ? "1" : "0"); });
    $("#dNote").addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); saveNote(); } });
    $("#dCloseBtn").addEventListener("click", () => {
      const row = document.querySelector(".cmd-row.selected");
      closeDetail();
      if (row) row.scrollIntoView({ block: "center" });
    });

    document.addEventListener("keydown", (e) => {
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      const t = e.target;
      const typing = t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName));
      if (typing || document.querySelector("dialog[open]")) return;
      if (e.key === "/") { e.preventDefault(); if (state.view !== "commands") setView("commands"); $("#searchInput").focus(); $("#searchInput").select(); }
      else if (state.view !== "commands") return;
      else if (e.key === "j" || e.key === "ArrowDown" && t.closest && t.closest("#commandList")) { e.preventDefault(); moveSelection(1); }
      else if (e.key === "k" || e.key === "ArrowUp" && t.closest && t.closest("#commandList")) { e.preventDefault(); moveSelection(-1); }
      else if (e.key === "e") { e.preventDefault(); toggleEvidence(); }
      else if (e.key === "Escape") closeDetail();
    });

    document.addEventListener("visibilitychange", () => { if (!document.hidden) loadStatus(); });
    setInterval(loadStatus, 15000);
  }

  // ------------------------------------------------------------------ arranque
  async function init() {
    bind();
    await loadStatus();
    await loadProjects();
    renderStatus();
    await Promise.all([loadSessions(), loadFindings()]);
    await loadCommands(true);
    connectSSE();
  }
  init();
})();
