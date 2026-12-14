# EvidenceLogger

Herramienta para pentesters/auditores que **graba automáticamente** cada comando de terminal y su salida (PowerShell en Windows y bash/zsh en WSL), con hora exacta, duración y código de salida, y lo muestra organizado por **Proyecto > Sesión (ventana)** en un dashboard web local, con marcado de evidencias, hallazgos y exportación a informe.

Principio de diseño: **cero activación**. Tras `evlog install` una sola vez, toda ventana nueva queda grabada sin que el analista haga nada.

## Arquitectura

```
PowerShell  -> perfil carga hooks/evlog.ps1  -> Start-Transcript + hook en prompt -> sessions/<fecha>/<id>/
WSL bash/zsh-> .bashrc carga hooks/evlog.bash -> re-exec bajo `script` + preexec/precmd -> (mismo formato, vía /mnt/c)
                                                                                        |
evlogd (python -m evidencelogger daemon run, 127.0.0.1:8765) <- sondea sessions/ ------+
   ingest/ (parsea y segmenta)  -> store/ (SQLite + FTS5)  -> API REST + SSE -> web/ (dashboard)
                                                           -> export/ (Markdown/HTML/ZIP + manifiesto SHA-256)
```

- **Los archivos en `sessions/` son la fuente de verdad.** La BD es un índice reconstruible (`evlog reindex`). Si el daemon está caído no se pierde nada.
- Solo escucha en `127.0.0.1`; API protegida con token (`state/token`) + verificación de cabecera Host.
- Sin LLM ni interpretación por ahora: la columna `interpretation` existe pero queda `NULL` (fase final, después de Burp).

## Estructura

```
src/evidencelogger/
  config.py          rutas de la raíz de datos, config.json, proyecto activo, pausa (compartido por todo)
  hooks/             evlog.ps1, evlog.bash, evlog.zsh  (se copian a <root>/hooks en install)
  ingest/            session.py (parse_session), ps_transcript.py, typescript.py, termclean.py,
                     ansi.py (ansi_to_html), redact.py, history.py
  store/db.py        esquema SQLite, upserts, consultas, FTS5
  store/integrity.py hash encadenado por comando
  daemon/            app.py (FastAPI), watcher.py (sondeo + ingesta), events.py (SSE)
  web/               index.html, app.js, style.css (sin build, sin CDN; funciona offline)
  export/            report.py (md/html), bundle.py (zip + manifest + verify)
  install/           profiles.py (bloques marcados en perfiles, reversible), startup.py (arranque con Windows)
  cli.py             comando `evlog`
tests/               pytest; fixtures reales en tests/fixtures/
```

## Linux nativo (Kali/Parrot/Pwnbox)
`os.name != "nt"` ⇒ `install` solo toca `~/.bashrc` (se crea si falta) y `~/.zshrc` (si existe) con `LocalFS` (`profiles.local_sh_targets`); no hay PowerShell, WSL ni `.vbs` (uninstall borra un `.vbs` de versiones anteriores si existe). Raíz por defecto: `$XDG_DATA_HOME/evidencelogger` o `~/.local/share/evidencelogger` (no `~/EvidenceLogger`, que choca con el clon del repo). El daemon lo arrancan los hooks (`__evlog_spawn_daemon`: si `EVLOG_ROOT` no está en `/mnt/*` o no hay `powershell.exe`, ejecuta la línea de `state/daemon_cmd` con `nohup setsid sh -c`). `evlog open` imprime siempre la URL con token fuera de Windows (`webbrowser.open` miente en Linux).

## Raíz de datos (`EVLOG_ROOT`, por defecto `%USERPROFILE%\EvidenceLogger` en Windows)

Ver docstring de `config.py`. Desde WSL la misma raíz se ve como `/mnt/c/Users/<user>/EvidenceLogger`; el bloque instalado en `.bashrc` exporta `EVLOG_ROOT` con esa ruta.

### `session.json` (lo escribe el hook al abrir la ventana)
```json
{"v":1,"session_id":"bash-HOST-20261129T101500-1234","shell":"powershell|bash|zsh","shell_version":"5.1.26100",
 "host":"HOST","user":"analyst","pid":1234,"tty":"/dev/pts/3","os":"windows|wsl|linux","distro":"Ubuntu",
 "started_at":"2026-11-29T10:15:00.123-05:00","started_epoch":1795000000.123,"project":"cliente-x","cwd":"...",
 "capture":"ps-transcript|script","transcript":"transcript.txt|typescript.raw","timing":"typescript.timing|null"}
```
`session_id` = `<shell>-<host>-<YYYYmmddTHHMMSS>-<pid>`; carpeta = `sessions/<YYYY-MM-DD>/<session_id>/`.
Notas reales: en PowerShell `tty` y `distro` son `null` y se añaden `ps_edition` y `host_name` (`ConsoleHost`...). En bash/zsh `pid` es el de la shell exterior (padre de `script`) y `tty` el del terminal de la ventana (no el pty interno de `script`).

### `cmds.jsonl` (append-only, UTF-8 sin BOM, una línea JSON por evento; campo `t` = tipo)
- `{"t":"cmd","seq":1,"cmd":"nmap -sV 10.0.0.1","start":"<ISO8601 con offset>","end":"<ISO>","start_epoch":1.0,"end_epoch":2.5,"exit":0,"ok":true,"cwd":"/home/x"}` — se escribe al terminar el comando.
- `{"t":"mark","seq":3,"note":"texto","finding":"SQLi login"|null,"ts":"<ISO>"}` — `seq:null` = último comando. Lo escribe la función de shell `evmark`.
- `{"t":"project","name":"cliente-x","ts":"<ISO>"}` — reasigna la sesión a otro proyecto (`evproject`).
- `{"t":"pause","ts":..}` / `{"t":"resume","ts":..}` / `{"t":"exit","ts":..}` (al cerrar la shell).
- Todos los eventos con `ts` llevan además `ts_epoch`. En PowerShell los `cmd` añaden `status` (`Completed|Failed|Stopped`) y `hist_id`.
- `mark.seq`: los hooks ya escriben el número (último comando, o el comando en curso si `evmark` va en la misma línea: `nmap ...; evmark`); `null` solo si aún no hay comandos.
- **Pausa** (`evpause` o `state/paused` creado con la ventana abierta): los hooks **no escriben** eventos `cmd` (ni marcadores en bash/zsh) mientras dura; PowerShell además hace `Stop-Transcript` y `Start-Transcript -Append` al reanudar. Por eso `paused_seqs` suele estar vacío (se mantiene por si otro escritor registra comandos pausados).
- Los comandos `evmark/evproject/evpause/evresume/evstatus` no se registran como `cmd`.
- Exit code en PowerShell: `ok = $? && ExecutionStatus=='Completed'`; `exit` = `$LASTEXITCODE` si cambió o el comando falló con él != 0, si no 1 (130 si Ctrl+C). Es heurístico (`$LASTEXITCODE` solo cambia con nativos; `whoami | select -First 1` da -1, que es lo que PS reporta).
- `exit` en PowerShell sale de `Register-EngineEvent PowerShell.Exiting`: no se dispara al cerrar la ventana con la X (el daemon debe usar inactividad).

### Segmentación de salida
- **bash/zsh** (`typescript.raw` de `script -f`): el hook emite secuencias OSC invisibles:
  inicio `ESC ] 6973 ; evlog ; S ; <seq> BEL` (justo antes de ejecutar) y fin `ESC ] 6973 ; evlog ; E ; <seq> ; <exit> BEL` (en precmd). También emite OSC 133 estándar (`C`, `D;exit`, `A` al mostrar prompt). La salida del comando `seq` = bytes entre el **último** S;seq y E;seq.
  - bash: el "preexec" es **PS0** (bash >= 5.0), no el trap DEBUG: PS0 se expande en la shell actual antes de cualquier línea no vacía (incluidas `( subshell )` y bucles, que el trap DEBUG no ve) y fija la hora de inicio con un truco de subíndice aritmético sin imprimir nada. El trap DEBUG queda mínimo (solo guarda el primer comando simple como respaldo del texto). El texto del comando sale de `history 1` (línea completa); si no entró en el historial (`HISTCONTROL=ignorespace/ignoredups`) se usa el primer comando simple o el último texto.
  - bash emite `S;n` también para líneas `ev*` (que no se registran) y el siguiente comando reutiliza `n`: por eso manda el último S. Una `bash` anidada en el mismo tty no crea sesión (cuenta como un comando); un pty nuevo (tmux, `script`) sí. Sus marcadores pasan por el raw de la sesión padre (termclean los quita).
  - La shell exterior **no** hace `exec script`: lanza `script ... -c "exec bash -i"` como hijo y, si la hija llegó a arrancar (archivo `.evlog_child`), sale con su código sin guardar historial; si `script` falla, borra la sesión vacía y la ventana sigue sin grabar (con `exec` la ventana se cerraría).
- **PowerShell** (`transcript.txt` de `Start-Transcript -IncludeInvocationHeader`): segmentos por cabecera `*** / <etiqueta>: yyyyMMddHHmmss / ***`, emparejados con `cmds.jsonl` por orden + texto (la línea `PS>cmd`). **Las etiquetas están localizadas** (`Hora de inicio del comando:` en es-ES): se detecta la forma, no el texto. El prompt siguiente (`[REC] PS ...>`) queda al final de cada segmento y se elimina; un Enter vacío no genera cabecera.
  - **Salida nativa en Windows PowerShell 5.1 (validado en consola real): NO es fiable.** La de cmdlets siempre está; la de ejecutables que escriben en stdout (whoami, hostname, ping, nslookup) aparece a veces entera, a veces sin la primera línea y a veces nada (carrera del transcript de 5.1); la de programas que usan WriteConsole (`cmd /c echo`) nunca. Mitigación: `evrun <cmd>` (pasa la salida por el pipeline: siempre completa; se registra el comando sin el prefijo) y opción `EVLOG_PS_AUTORUN=1` (handler de Enter de PSReadLine que antepone `evrun` a líneas que son un único ejecutable nativo no interactivo; excluye ssh/vim/python/cmd/... y lo que lleve tubería o redirección). Los ErrorRecord salen duplicados en el transcript de 5.1 (no se deduplican).
  - Sesiones con stdin redirigido / `-Command` / `-File` / `-EncodedCommand` / `-NonInteractive` no se graban (salvo `-NoExit`); `EVLOG_FORCE=1` lo fuerza (solo pruebas).
- Limpieza: `ingest/termclean.py` interpreta `\r`, `\b`, quita CSI/OSC no-SGR y pantallas alternativas (vim/less → `[pantalla interactiva omitida]`). Se guardan `output_text` (plano) y `output_ansi` (solo SGR, para colores en HTML).

### Interfaz de ingesta (contrato entre `ingest/` y el daemon)
```python
from evidencelogger.ingest.session import parse_session, ParsedSession, ParsedCommand
ps: ParsedSession = parse_session(Path(session_dir))
ps.meta        # dict de session.json (project actualizado si hubo evento "project")
ps.commands    # list[ParsedCommand]: seq, cmd, start, end, start_epoch, end_epoch, exit_code, ok, cwd,
               #                      output_text, output_ansi, source="recorded"
ps.marks       # list[dict] eventos mark (seq ya resuelto a número; None solo si no había comandos)
ps.events      # list[dict] todos los eventos válidos (orden de archivo)
# ParsedCommand.duration_ms (propiedad). session.json ausente -> FileNotFoundError, ilegible -> ValueError
# (reintentar luego). Líneas JSON corruptas/a medio escribir se ignoran.
ps.closed      # bool (hubo evento exit)
ps.paused_seqs # set[int] (comandos ejecutados con pausa activa: no se indexan)
ingest.redact.redact(text, patterns, placeholder) -> str
ingest.ansi.ansi_to_html(s) -> str   # HTML escapado con <span class="ansi-..."> 
ingest.history.read_history(path, kind, offset) -> (list[dict], new_offset)
               # kind: "psreadline"|"powershell"|"bash"|"zsh"; entradas {cmd, ts, ts_epoch, offset, kind, source}
ingest.termclean.clean(raw) -> (text, ansi)     ingest.ansi.strip_ansi(s)
ingest.typescript.split_markers(raw_bytes) / ingest.ps_transcript.read_transcript(path)
```
`parse_session` es idempotente: el daemon re-parsea la sesión entera cuando cambian sus archivos y hace upsert por `(session_id, seq)`.

## Esquema SQLite (store/db.py)
`projects(name PK, description, created_at)` · `sessions(id PK, project, shell, host, user, os, pid, tty, cwd, started_at, started_epoch, last_activity_epoch, closed, dir, meta_json)` · `commands(id PK, session_id, seq, project, cmd, cmd_redacted, start, end, start_epoch, end_epoch, duration_ms, exit_code, ok, cwd, output_text, output_redacted, output_ansi, output_truncated, source, evidence, finding_id, note, hash, prev_hash, interpretation, UNIQUE(session_id,seq))` · `findings(id PK, project, title, severity, description, created_at)` · `ingest_state(session_dir PK, signature)` · `marks_applied(session_id, mark_key)` (marks de cmds.jsonl ya aplicados: un re-parseo no vuelve a marcar lo que el analista desmarcó en la UI) · FTS5 `commands_fts(cmd_redacted, output_redacted)` (external content + triggers; solo texto redactado).

- `cmd_redacted`/`output_redacted` se redactan al indexar con `redact_patterns`; `output_text`/`output_ansi`/`output_redacted` se truncan a `max_output_bytes` (`output_truncated=1`). Al exportar se vuelve a redactar con los patrones actuales.
- Upsert por `(session_id, seq)` solo si cambia algún campo derivado; `evidence`, `note`, `finding_id` son del analista y se conservan. Comandos de `paused_seqs` no se indexan (y se borran si existían). `commands.project` sigue a `sessions.project`.
- Asociar un `finding_id` (PATCH o mark con `finding`) implica `evidence=1`. Mark con `finding` crea/reusa el hallazgo por título dentro del proyecto.
- `store/compat.py`: puente hacia `ingest/` con implementaciones mínimas de respaldo si un módulo no existe (parse sin segmentación de salida). `/api/status.ingest_fallback` indica qué respaldos están activos.
- History de respaldo: `config.history_sources = ["ruta" | {"path","kind":"bash|zsh|powershell","project"}]`; cada archivo es una pseudo-sesión `history-<kind>-<sha1[:8]>` con `source="history"`; offset en `ingest_state` con clave `history:<ruta>`.

Hash: `hash = sha256(prev_hash + json canónico{session_id, seq, cmd, start, end, exit_code, sha256(output_text)})`, encadenado por sesión.
Detalle (store/integrity.py): JSON con `sort_keys`, separadores `,`/`:`, `ensure_ascii=False`, la clave del hash de salida es `output_sha256`; `prev_hash` del primer comando indexado = `""`; se calcula sobre cmd/salida ORIGINALES (sin redactar ni truncar) excluyendo `paused_seqs`, así `verify` puede recalcularlo re-parseando `raw/`.

## API (daemon/app.py) — todas bajo token (cookie `evlog_token` o cabecera `X-Evlog-Token`)
- `GET /?token=...` fija cookie y sirve el dashboard.
- `GET /api/status` · `GET|POST /api/projects` · `POST /api/projects/active {name}`
- `GET /api/sessions?project=` · `GET /api/commands?project=&session=&q=&evidence=&finding=&limit=&before_id=`
- `GET /api/commands/{id}` (incluye `output_html`) · `PATCH /api/commands/{id} {evidence,note,finding_id}`
- `GET|POST /api/findings?project=` · `PATCH|DELETE /api/findings/{id}`
- `GET /api/events` (SSE: eventos `session`, `command`, `finding`)
- `POST /api/export {project, finding_id?, evidence_only, redact}` → `{zip, md, html, commands, sessions}` · `GET /api/exports/{name}` · `GET /api/exports` (lista de nombres)

Detalles de implementación:
- Host distinto de `127.0.0.1:<port>`/`localhost:<port>` → 421. Sin token → 401. `/?token=` válido → 303 a `/` con cookie `evlog_token` (HttpOnly, SameSite=Strict).
- Los listados devuelven **arrays JSON** (no objetos). Paginación de comandos: orden `id DESC`, siguiente página con `before_id=<id del último>`; `limit` ≤ 1000 (def. 100). `evidence=1|0`. Con `q` (FTS: AND de términos, prefijo en el último) se añade `snippet`.
- Ítems de `/api/commands`: campos de `commands` sin salidas + `output_preview` (400 chars redactados), `output_len`, `shell, host, user, os`. `/api/sessions` añade `commands`, `evidence`, `live` (no cerrada y actividad < `live_minutes`).
- `GET /api/commands/{id}?raw=1` → `output_html` sin redactar (por defecto redactado). `POST /api/findings` acepta `command_ids` opcional; `POST /api/projects` acepta `activate`.
- SSE: `: connected` al abrir, `: keepalive` cada 15 s; eventos `session` (fila de sesión), `command` (resumen como en el listado), `finding` (`{action: created|updated|deleted, finding}`), `project`. `?max_events=N` cierra tras N (tests).
- Daemon: `state/daemon.pid`, log en `state/daemon.log`; `state/daemon_cmd` = línea pythonw para lanzarlo; arranque con Windows vía `%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\EvidenceLogger.vbs` (UTF-16, fija EVLOG_ROOT y ejecuta oculto).
- Install: bloque `# >>> evidencelogger >>>`…`# <<< evidencelogger <<<` en CurrentUserAllHosts de powershell.exe y pwsh.exe (BOM/CRLF preservados) y en `~/.bashrc` (se crea si falta) y `~/.zshrc` (solo si existe) de cada distro (`wsl -d D --exec sh -c`), `.bak` la primera vez. Hooks `*.bash|*.zsh|*.sh` se copian con LF. `uninstall` quita bloques, el .vbs, `daemon_cmd` y la copia de hooks; no toca sessions/db/exports.
- Config opcional `analyst` (nombre en la portada del informe; por defecto el usuario del SO).

## Comandos de desarrollo
```powershell
.venv\Scripts\python -m pip install -e .[dev]
.venv\Scripts\python -m pytest
.venv\Scripts\evlog install          # hooks en perfiles PS + WSL y arranque con Windows
.venv\Scripts\evlog daemon run       # daemon en primer plano (debug)
.venv\Scripts\evlog open             # abre el dashboard con token
.venv\Scripts\evlog uninstall
.venv\Scripts\evlog export <proyecto> [--finding N] [--all] [--no-redact]   # + evlog verify <zip>
.venv\Scripts\evlog mark [--session ID] [--seq N] [--finding TITULO] [nota]
.venv\Scripts\evlog reindex [--full]   # --full borra la BD (pierde hallazgos/notas de la UI)
```
Para pruebas usar `EVLOG_ROOT` apuntando a una carpeta temporal; nunca tocar perfiles reales en tests.

## Funciones de shell (disponibles en cada ventana grabada)
`evmark [nota]` marca el último comando como evidencia (hallazgo: PowerShell `evmark nota -Finding "SQLi"`, bash/zsh `evmark nota -f "SQLi"`) · `evproject <nombre>` cambia el proyecto (ventana actual y nuevas) · `evpause` / `evresume` (ventana actual) · `evstatus` · PowerShell: `evrun <cmd>` (captura fiable de salida nativa, ver arriba).
El prompt muestra `[REC]` (o `[PAUSE]`). Coste medido del hook en el prompt de PS 5.1: ~2 ms; carga del hook ~300 ms (incluye Start-Transcript).
Variables: `EVLOG_DISABLE=1` (no grabar), `EVLOG_NO_DAEMON=1` (no lanzar daemon), `EVLOG_PS_AUTORUN=1`, `EVLOG_FORCE=1` (tests).
Arranque del daemon desde los hooks: si `state/daemon.pid` no existe o el proceso murió, se lee `$env:EVLOG_DAEMON_CMD` o la **primera línea no vacía** de `state/daemon_cmd`, con formato `"C:\ruta\pythonw.exe" -m evidencelogger daemon run` (ejecutable entre comillas si tiene espacios, resto = argumentos) y se lanza con `Start-Process -WindowStyle Hidden`. bash/zsh lo hacen en segundo plano vía `powershell.exe` (solo si existe `state/daemon_cmd`).
`hooks/evlog.ps1` es ASCII con BOM y CRLF (Windows PowerShell 5.1 lee los .ps1 sin BOM como ANSI): copiarlo byte a byte.

## Riesgos / notas conocidas
- Windows PowerShell 5.1: hay que validar que la salida de ejecutables nativos aparece en el transcript (ver tests/notas en `ingest/ps_transcript.py`). PowerShell 7 lo hace mejor.
- En bash, `script` graba el raw completo incluso con `evpause` (los comandos pausados no se indexan ni exportan, pero el raw queda en disco). Para no grabar nada: `evlog pause` global antes de abrir la ventana.
- Ventanas abiertas antes de `evlog install` no se graban (solo ingesta de history "solo comando").
- Dentro de `ssh`/`msfconsole` no hay hooks remotos: todo el bloque cuenta como un solo comando.
- zsh: `evlog.zsh` no se ha podido validar en real (zsh no está instalado en la distro de desarrollo); misma lógica que bash con hooks nativos.
- PSReadLine guarda en el historial real del usuario lo tecleado en cualquier ventana (también en pruebas): para pruebas con consola real usar `Set-PSReadLineOption -HistorySaveStyle SaveNothing`.

## Pendiente (no implementar sin pedirlo)
1. Extensión de Burp (Montoya API, Java) que envíe request/response a `evlogd` por hallazgo (anotaciones/Organizer).
2. Fase final: interpretación por reglas/parsers (nmap, gobuster/ffuf, nuclei, ...) y luego LLM opcional.
