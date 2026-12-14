# EvidenceLogger

Captura automática de evidencias de terminal para pentesters y auditores.

Tras instalarlo una vez, **cada ventana nueva** de PowerShell (Windows) o bash (WSL) graba sola cada comando y su salida, con hora exacta, duración y código de salida. Un daemon local lo indexa y lo muestra en un dashboard web en vivo, organizado por **Proyecto > Sesión (ventana)**, donde puedes marcar evidencias, agruparlas en hallazgos y exportar un informe (Markdown / HTML / ZIP con manifiesto SHA-256 verificable).

## Características
- **Cero activación:** hooks en el perfil de la shell; no hay que lanzar nada a mano. Indicador `[REC]` en el prompt.
- **Varias ventanas a la vez**, PowerShell y WSL juntas en la misma línea de tiempo.
- **Integridad:** hash SHA-256 encadenado por comando; `evlog verify` comprueba un export.
- **Redacción** configurable de contraseñas, tokens y cabeceras `Authorization` en índice e informes.
- **Local y offline:** solo escucha en `127.0.0.1`, API con token, sin dependencias externas en el navegador.

## Requisitos
- Windows 10/11 con Python 3.10+ (opcional: WSL2 con bash ≥ 5.0 y `script` de util-linux), **o**
- Linux nativo (Kali, Parrot, Pwnbox de HTB, Ubuntu…) con Python 3.10+, bash ≥ 5.0 (o zsh) y `script`.

## Instalación en Linux (Kali / Parrot / Pwnbox)
```bash
git clone https://github.com/moltengama/EvidenceLogger.git
cd EvidenceLogger
python3 -m venv .venv
.venv/bin/pip install -e .
.venv/bin/evlog install     # añade el hook a ~/.bashrc (y ~/.zshrc si existe)
```
Después **abre una terminal nueva** (la actual no se graba): verás `[REC]` en el prompt y el daemon se arranca solo. `.venv/bin/evlog open` muestra la URL del dashboard con su token. Los datos se guardan en `~/.local/share/evidencelogger` (o `$EVLOG_ROOT`).

## Instalación en Windows
```powershell
git clone https://github.com/moltengama/EvidenceLogger.git
cd EvidenceLogger
python -m venv .venv
.venv\Scripts\python -m pip install -e .[dev]
.venv\Scripts\evlog install     # hooks en perfiles PS + WSL y arranque del daemon con Windows
.venv\Scripts\evlog open        # abre el dashboard
```
Abre una ventana nueva y empieza a trabajar. `evlog uninstall` lo revierte (no borra tus datos).

## Uso en la terminal
| Comando | Qué hace |
|---|---|
| `evproject cliente-x` | Cambia el proyecto activo |
| `evmark "nota"` | Marca el último comando como evidencia (`-Finding` / `-f` para asociarlo a un hallazgo) |
| `evpause` / `evresume` | Pausa / reanuda la grabación de la ventana |
| `evstatus` | Estado de la grabación |
| `evrun <cmd>` | (PowerShell 5.1) fuerza la captura completa de la salida de ejecutables nativos |

CLI: `evlog status`, `evlog export <proyecto> [--finding N] [--all]`, `evlog verify <zip>`, `evlog pause|resume`, `evlog reindex`.

## Limitaciones conocidas
- Windows PowerShell 5.1 no captura de forma fiable la salida de ejecutables nativos en el transcript: usa `evrun` o `EVLOG_PS_AUTORUN=1`.
- Dentro de `ssh`/`msfconsole` todo el bloque cuenta como un solo comando.
- zsh aún no validado en real.

## Roadmap
1. Extensión de Burp Suite (Montoya API) que envíe peticiones/respuestas por hallazgo al mismo daemon.
2. Interpretación automática de salidas (nmap, gobuster/ffuf, nuclei…) y LLM opcional.

Detalles de arquitectura y formatos: [CLAUDE.md](CLAUDE.md).
