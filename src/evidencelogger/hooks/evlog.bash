# EvidenceLogger - hook de bash (WSL / Linux).  Requiere bash >= 5.0 (PS0, EPOCHREALTIME).
#
# Se carga con `source` desde ~/.bashrc con EVLOG_ROOT exportado (p. ej. /mnt/c/Users/x/EvidenceLogger).
#
# 1. Shell interactiva, sin state/paused y sin sesión activa en ESTE tty -> crea la carpeta de sesión
#    + session.json y lanza `script -q -f --log-out typescript.raw --log-timing typescript.timing`
#    con una bash interactiva hija.  Si `script` no existe o falla al arrancar, la shell sigue normal.
#    (No se usa `exec script`: si script fallara la ventana se cerraría.  La bash exterior espera a
#    script y al terminar sale con su código, sin guardar historial.)
# 2. Dentro de la hija (EVLOG_PENDING) instala preexec (PS0 + trap DEBUG mínimo) y precmd (PROMPT_COMMAND):
#    emite OSC invisibles  ESC]6973;evlog;S;<seq>BEL  /  ESC]6973;evlog;E;<seq>;<exit>BEL  (+ OSC 133 C/D/A)
#    y escribe eventos "cmd" en cmds.jsonl.
#
# Variables: EVLOG_DISABLE=1 (no grabar), EVLOG_NO_DAEMON=1 (no intentar arrancar el daemon).
# Funciones: evmark [nota...] [-f hallazgo], evproject <nombre>, evpause, evresume, evstatus

[ -n "${BASH_VERSION:-}" ] || return 0 2>/dev/null
case $- in *i*) ;; *) return 0 ;; esac
(( ${BASH_VERSINFO[0]:-0} >= 5 )) || return 0
[ -n "${EVLOG_ROOT:-}" ] || return 0
[ -z "${EVLOG_DISABLE:-}" ] || return 0
# Ya cargado en esta shell
[ -z "${__evlog_loaded:-}" ] || return 0

__evlog_tty=$(tty 2>/dev/null) || __evlog_tty=""

# --------------------------------------------------------------------------- utilidades
__evlog_json() {  # $1 -> __evlog_j (cadena JSON con comillas)
    local s=$1 c i out
    s=${s//\\/\\\\}; s=${s//\"/\\\"}
    s=${s//$'\n'/\\n}; s=${s//$'\r'/\\r}; s=${s//$'\t'/\\t}; s=${s//$'\e'/\\u001b}
    if [[ $s == *[$'\x01'-$'\x1f']* ]]; then
        out=""
        for ((i = 0; i < ${#s}; i++)); do
            c=${s:i:1}
            if [[ $c == [$'\x01'-$'\x1f'] ]]; then printf -v c '\\u%04x' "'$c"; fi
            out+=$c
        done
        s=$out
    fi
    __evlog_j="\"$s\""
}

__evlog_iso() {  # $1 = epoch con decimales -> __evlog_t (ISO 8601 con ms y offset)
    local e=${1/,/.} sec frac z
    sec=${e%%.*}; frac=${e#*.}; [[ $frac == "$e" ]] && frac=0
    frac="${frac}000"; frac=${frac:0:3}
    printf -v __evlog_t '%(%Y-%m-%dT%H:%M:%S)T' "$sec"
    printf -v z '%(%z)T' "$sec"
    __evlog_t="${__evlog_t}.${frac}${z:0:3}:${z:3:2}"
}

__evlog_now() {  # -> __evlog_e (epoch "1795000000.123")
    if [[ -n ${EPOCHREALTIME:-} ]]; then
        local e=${EPOCHREALTIME/,/.}
        local f=${e#*.}; f=${f:0:3}; __evlog_e="${e%.*}.${f}"
    else
        printf -v __evlog_e '%(%s)T.000' -1
    fi
}

__evlog_safe_name() {  # $1 -> __evlog_n
    local n=$1
    n=${n#"${n%%[![:space:]]*}"}; n=${n%"${n##*[![:space:]]}"}
    n=$(printf '%s' "$n" | LC_ALL=C sed -E 's/[^A-Za-z0-9._-]+/-/g; s/^[-.]+//; s/[-.]+$//')
    __evlog_n=${n:-default}
}

__evlog_read_project() {  # -> __evlog_n
    local p=""
    if [[ -r $EVLOG_ROOT/state/project ]]; then
        IFS= read -r p < "$EVLOG_ROOT/state/project" || true
        p=${p#$'\xef\xbb\xbf'}; p=${p%$'\r'}
    fi
    if [[ -n $p ]]; then __evlog_safe_name "$p"; else __evlog_n=default; fi
}

# --------------------------------------------------------------------------- arranque (shell exterior)
__evlog_start() {
    [[ -e $EVLOG_ROOT/state/paused ]] && return 0
    command -v script >/dev/null 2>&1 || return 0

    local host now_iso now_e day stamp sid dir os distro project j_cwd
    host=${HOSTNAME:-$(hostname 2>/dev/null)}
    __evlog_now; now_e=$__evlog_e
    __evlog_iso "$now_e"; now_iso=$__evlog_t
    printf -v day '%(%Y-%m-%d)T' "${now_e%.*}"
    printf -v stamp '%(%Y%m%dT%H%M%S)T' "${now_e%.*}"
    sid="bash-${host}-${stamp}-$$"
    dir="$EVLOG_ROOT/sessions/$day/$sid"
    mkdir -p -- "$dir" 2>/dev/null || return 0

    os=linux; distro=""
    if [[ -n ${WSL_DISTRO_NAME:-} ]] || grep -qi microsoft /proc/version 2>/dev/null; then os=wsl; fi
    distro=${WSL_DISTRO_NAME:-}
    if [[ -z $distro && -r /etc/os-release ]]; then
        distro=$( . /etc/os-release 2>/dev/null; printf '%s' "${NAME:-}")
    fi
    __evlog_read_project; project=$__evlog_n

    local json="{\"v\":1"
    __evlog_json "$sid"; json+=",\"session_id\":$__evlog_j,\"shell\":\"bash\""
    __evlog_json "$BASH_VERSION"; json+=",\"shell_version\":$__evlog_j"
    __evlog_json "$host"; json+=",\"host\":$__evlog_j"
    __evlog_json "${USER:-$(id -un 2>/dev/null)}"; json+=",\"user\":$__evlog_j,\"pid\":$$"
    __evlog_json "$__evlog_tty"; json+=",\"tty\":$__evlog_j,\"os\":\"$os\""
    if [[ -n $distro ]]; then __evlog_json "$distro"; json+=",\"distro\":$__evlog_j"; else json+=",\"distro\":null"; fi
    json+=",\"started_at\":\"$now_iso\",\"started_epoch\":$now_e"
    __evlog_json "$project"; json+=",\"project\":$__evlog_j"
    __evlog_json "$PWD"; json+=",\"cwd\":$__evlog_j"
    json+=",\"capture\":\"script\",\"transcript\":\"typescript.raw\",\"timing\":\"typescript.timing\"}"
    printf '%s\n' "$json" > "$dir/session.json" 2>/dev/null || return 0
    : >> "$dir/cmds.jsonl"

    __evlog_spawn_daemon

    local rc=0
    EVLOG_PENDING=$dir EVLOG_SESSION_ID=$sid EVLOG_OUTER_TTY=$__evlog_tty \
        script -q -f --log-out "$dir/typescript.raw" --log-timing "$dir/typescript.timing" \
        -c "exec $(printf '%q' "${BASH:-bash}") -i" || rc=$?
    if [[ -e $dir/.evlog_child ]]; then
        rm -f -- "$dir/.evlog_child" 2>/dev/null
        # La hija ya guardó el historial; no sobrescribirlo desde la shell exterior.
        unset HISTFILE
        exit "$rc"
    fi
    # script no llegó a lanzar la shell hija: borrar la sesión vacía y seguir sin grabar.
    rm -f -- "$dir/session.json" "$dir/cmds.jsonl" "$dir/typescript.raw" "$dir/typescript.timing" 2>/dev/null
    rmdir -- "$dir" 2>/dev/null
    printf '[evlog] no se pudo iniciar la grabación (script rc=%s); la shell sigue sin grabar\n' "$rc" >&2
    return 0
}

__evlog_spawn_daemon() {
    [[ -n ${EVLOG_NO_DAEMON:-} ]] && return 0
    [[ -r $EVLOG_ROOT/state/daemon_cmd ]] || return 0
    # Linux/macOS nativo: el daemon corre aquí mismo; daemon_cmd es una línea de sh ("exe" args...).
    if [[ $EVLOG_ROOT != /mnt/* ]] || ! command -v powershell.exe >/dev/null 2>&1; then
        local pid=""
        [[ -r $EVLOG_ROOT/state/daemon.pid ]] && read -r pid < "$EVLOG_ROOT/state/daemon.pid" 2>/dev/null
        if [[ -n $pid ]] && kill -0 "$pid" 2>/dev/null; then return 0; fi
        local line=""
        while IFS= read -r line || [[ -n $line ]]; do [[ -n ${line//[[:space:]]/} ]] && break; done < "$EVLOG_ROOT/state/daemon_cmd"
        [[ -n $line ]] || return 0
        ( cd / && EVLOG_ROOT=$EVLOG_ROOT nohup setsid sh -c "exec $line" </dev/null >/dev/null 2>&1 & ) 2>/dev/null
        return 0
    fi
    command -v powershell.exe >/dev/null 2>&1 || return 0
    command -v wslpath >/dev/null 2>&1 || return 0
    local wroot; wroot=$(wslpath -w "$EVLOG_ROOT" 2>/dev/null) || return 0
    # En segundo plano y desacoplado: no retrasa la apertura de la ventana.
    ( EVLOG_ROOT_W=$wroot setsid powershell.exe -NoProfile -NonInteractive -WindowStyle Hidden -Command '
        $r=$env:EVLOG_ROOT_W; if(-not $r){ $r=$args[0] }
        $pf=Join-Path $r "state\daemon.pid"; $alive=$false
        if(Test-Path $pf){ $p=0; if([int]::TryParse(([IO.File]::ReadAllText($pf)).Trim(),[ref]$p)){ $alive=[bool](Get-Process -Id $p -EA SilentlyContinue) } }
        if(-not $alive){ $l=(Get-Content (Join-Path $r "state\daemon_cmd") | ? { $_.Trim() } | select -First 1).Trim()
          if($l.StartsWith([char]34)){ $q=$l.IndexOf([char]34,1); $e=$l.Substring(1,$q-1); $a=$l.Substring($q+1).Trim() } else { $s=$l.IndexOf(" "); if($s -lt 0){$e=$l;$a=""}else{$e=$l.Substring(0,$s);$a=$l.Substring($s+1).Trim()} }
          if($a){ Start-Process -FilePath $e -ArgumentList $a -WindowStyle Hidden } else { Start-Process -FilePath $e -WindowStyle Hidden } }
      ' "$wroot" </dev/null >/dev/null 2>&1 & ) 2>/dev/null
    return 0
}

# --------------------------------------------------------------------------- hooks (shell hija)
__evlog_install() {
    __evlog_dir=$EVLOG_PENDING
    __evlog_cmds="$__evlog_dir/cmds.jsonl"
    export EVLOG_ACTIVE=$__evlog_dir EVLOG_TTY=$__evlog_tty
    unset EVLOG_PENDING
    : > "$__evlog_dir/.evlog_child" 2>/dev/null

    __evlog_seq=0
    __evlog_go=0           # lo pone a 1 la expansión de PS0 (= se va a ejecutar un comando)
    __evlog_us=0           # microsegundos epoch del inicio (lo fija PS0)
    __evlog_bc=""          # primer comando simple (trap DEBUG), respaldo si no entra en el historial
    __evlog_paused=0
    __evlog_gpaused=0
    __evlog_prompt_cwd=$PWD
    __evlog_last_hist=""
    __evlog_last_text=""
    __evlog_read_project; __evlog_project=$__evlog_n

    # Historial con hora y escritura inmediata
    : "${HISTTIMEFORMAT:=%F %T }"
    shopt -s histappend 2>/dev/null

    # Número de historial actual (para detectar si el comando entró en el historial)
    local h; h=$(HISTTIMEFORMAT= builtin history 1 2>/dev/null)
    [[ $h =~ ^[[:space:]]*([0-9]+) ]] && __evlog_last_hist=${BASH_REMATCH[1]}

    # preexec = PS0 (bash >= 4.4): se expande en la shell actual justo antes de ejecutar una línea
    # no vacía (también subshells "( ... )" y bucles).  La expansión aritmética dentro del subíndice
    # fija variables sin imprimir nada; luego se imprime el OSC S con el seq que tendrá el comando.
    __evlog_user_ps0=${PS0:-}
    __evlog_ps0='${__evlog_nul[(__evlog_go=1, __evlog_us=${EPOCHREALTIME/[.,]/})]}\e]6973;evlog;S;$((__evlog_seq+1))\a\e]133;C\a'
    PS0=$__evlog_user_ps0$__evlog_ps0

    # trap DEBUG mínimo: solo guarda el primer comando simple (conserva un trap previo)
    local prev; prev=$(trap -p DEBUG)
    prev=${prev#trap -- \'}; prev=${prev%\' DEBUG}
    __evlog_prev_debug=$prev
    trap '__evlog_dbg' DEBUG

    # PROMPT_COMMAND: precmd al principio (captura $?), indicador al final
    if [[ "$(declare -p PROMPT_COMMAND 2>/dev/null)" == "declare -a"* ]]; then
        PROMPT_COMMAND=("__evlog_precmd" "${PROMPT_COMMAND[@]}" "__evlog_arm")
    else
        PROMPT_COMMAND=$'__evlog_precmd\n'"${PROMPT_COMMAND:-}"$'\n__evlog_arm'
    fi

    # EXIT: conservar uno previo
    prev=$(trap -p EXIT); prev=${prev#trap -- \'}; prev=${prev%\' EXIT}
    __evlog_prev_exit=$prev
    trap '__evlog_on_exit' EXIT
}

__evlog_emit() {  # escribe secuencias invisibles al terminal (las graba script)
    printf "$@" > /dev/tty 2>/dev/null
}

__evlog_dbg() {
    if [[ $__evlog_go == 1 && -z $__evlog_bc ]]; then
        case $BASH_COMMAND in __evlog_*) ;; *) __evlog_bc=$BASH_COMMAND ;; esac
    fi
    if [[ -n ${__evlog_prev_debug:-} ]]; then eval "$__evlog_prev_debug"; fi
}

__evlog_precmd() {
    local rc=$?
    if [[ $__evlog_go == 1 ]]; then
        __evlog_go=0
        local h n cmd=""
        h=$(HISTTIMEFORMAT= builtin history 1 2>/dev/null)
        if [[ $h =~ ^[[:space:]]*([0-9]+)\*?[[:space:]]+ ]]; then
            n=${BASH_REMATCH[1]}
            if [[ $n != "$__evlog_last_hist" ]]; then
                cmd=${h#"${BASH_REMATCH[0]}"}
                __evlog_last_hist=$n
                __evlog_last_text=$cmd
            fi
        fi
        # No entró en el historial (HISTCONTROL=ignorespace/ignoredups): primer comando simple o repetido
        [[ -z $cmd ]] && cmd=${__evlog_bc:-$__evlog_last_text}
        if [[ -n $cmd && ! $cmd =~ ^[[:space:]]*(evmark|evproject|evpause|evresume|evstatus)([[:space:]]|$) ]] \
            && (( ! __evlog_paused && ! __evlog_gpaused )); then
            (( __evlog_seq++ ))
            __evlog_now; local end=$__evlog_e
            local us=$__evlog_us start
            if (( ${#us} > 6 )); then start="${us:0:${#us}-6}.${us:${#us}-6:3}"; else start=$end; fi
            __evlog_emit '\e]6973;evlog;E;%d;%d\a\e]133;D;%d\a' "$__evlog_seq" "$rc" "$rc"
            local ok=false; (( rc == 0 )) && ok=true
            local line="{\"t\":\"cmd\",\"seq\":$__evlog_seq"
            __evlog_json "$cmd"; line+=",\"cmd\":$__evlog_j"
            __evlog_iso "$start"; line+=",\"start\":\"$__evlog_t\""
            __evlog_iso "$end"; line+=",\"end\":\"$__evlog_t\""
            line+=",\"start_epoch\":$start,\"end_epoch\":$end,\"exit\":$rc,\"ok\":$ok"
            __evlog_json "$__evlog_prompt_cwd"; line+=",\"cwd\":$__evlog_j}"
            printf '%s\n' "$line" >> "$__evlog_cmds" 2>/dev/null
        fi
    fi
    __evlog_bc=""
    builtin history -a 2>/dev/null
    if [[ -e $EVLOG_ROOT/state/paused ]]; then __evlog_gpaused=1; else __evlog_gpaused=0; fi
    __evlog_prompt_cwd=$PWD
    return $rc
}

__evlog_arm() {
    local rc=$?
    # Indicador en el prompt (se re-aplica por si otro PROMPT_COMMAND reescribe PS1)
    local tag='\[\e[2;31m\][REC]\[\e[0m\] '
    if (( __evlog_paused || __evlog_gpaused )); then
        tag='\[\e[2;33m\][PAUSE]\[\e[0m\] '
        PS0=$__evlog_user_ps0
    else
        PS0=$__evlog_user_ps0$__evlog_ps0
    fi
    PS1=${PS1#'\[\e[2;31m\][REC]\[\e[0m\] '}
    PS1=${PS1#'\[\e[2;33m\][PAUSE]\[\e[0m\] '}
    PS1="$tag$PS1"
    __evlog_emit '\e]133;A\a'
    return $rc
}

__evlog_event() {  # $1 = json sin llave final ni ts -> añade ts y escribe
    __evlog_now; __evlog_iso "$__evlog_e"
    printf '%s,"ts":"%s","ts_epoch":%s}\n' "$1" "$__evlog_t" "$__evlog_e" >> "$__evlog_cmds" 2>/dev/null
}

__evlog_on_exit() {
    __evlog_event '{"t":"exit"'
    builtin history -a 2>/dev/null
    if [[ -n ${__evlog_prev_exit:-} ]]; then eval "$__evlog_prev_exit"; fi
}

# --------------------------------------------------------------------------- funciones de usuario
evmark() {
    local finding="" a
    local -a note=()
    while (( $# )); do
        a=$1; shift
        case $a in
            -f|--finding) finding=${1:-}; shift ;;
            --finding=*) finding=${a#*=} ;;
            *) note+=("$a") ;;
        esac
    done
    set -- "${note[@]}"
    # Dentro de una línea "cmd; evmark" el comando en curso aún no tiene evento: es seq+1
    local cur=$__evlog_seq
    if [[ $__evlog_go == 1 && -n $__evlog_bc && $__evlog_bc != evmark* ]]; then (( cur++ )); fi
    local seq=null; (( cur > 0 )) && seq=$cur
    local j='{"t":"mark","seq":'$seq
    __evlog_json "$*"; j+=',"note":'$__evlog_j
    if [[ -n $finding ]]; then __evlog_json "$finding"; j+=',"finding":'$__evlog_j; else j+=',"finding":null'; fi
    __evlog_event "$j"
    printf '[evlog] marcado comando #%s\n' "${seq/null/?}"
}

evproject() {
    if [[ -z ${1:-} ]]; then echo "uso: evproject <nombre>" >&2; return 1; fi
    __evlog_safe_name "$*"
    mkdir -p -- "$EVLOG_ROOT/state" 2>/dev/null
    printf '%s' "$__evlog_n" > "$EVLOG_ROOT/state/project"
    __evlog_project=$__evlog_n
    __evlog_json "$__evlog_n"
    __evlog_event '{"t":"project","name":'"$__evlog_j"
    printf '[evlog] proyecto: %s\n' "$__evlog_n"
}

evpause() {
    (( __evlog_paused )) && return 0
    __evlog_paused=1
    __evlog_event '{"t":"pause"'
    echo "[evlog] pausa: los comandos no se indexan (script sigue grabando el raw local; ver evstatus)"
}

evresume() {
    (( __evlog_paused )) || return 0
    __evlog_paused=0
    __evlog_event '{"t":"resume"'
    echo "[evlog] grabación reanudada"
}

evstatus() {
    local d="stopped"
    [[ -r $EVLOG_ROOT/state/daemon.pid ]] && d="pid $(<"$EVLOG_ROOT/state/daemon.pid") (Windows)"
    printf 'Session : %s\nDir     : %s\nProject : %s\nCommands: %s\nPaused  : %s\nGlobal  : %s\nTTY     : %s\nDaemon  : %s\n' \
        "${EVLOG_SESSION_ID:-?}" "$__evlog_dir" "$__evlog_project" "$__evlog_seq" \
        "$( ((__evlog_paused)) && echo yes || echo no)" "$( [[ -e $EVLOG_ROOT/state/paused ]] && echo yes || echo no)" \
        "$__evlog_tty" "$d"
}

# --------------------------------------------------------------------------- main
__evlog_loaded=1
if [[ -n ${EVLOG_PENDING:-} && -d ${EVLOG_PENDING:-} ]]; then
    __evlog_install
elif [[ -n ${EVLOG_ACTIVE:-} && -n $__evlog_tty && ${EVLOG_TTY:-} == "$__evlog_tty" ]]; then
    # bash anidada en el mismo tty ya grabado: cuenta como un comando de la shell padre;
    # evmark/evproject siguen escribiendo en la sesión activa.
    __evlog_dir=$EVLOG_ACTIVE; __evlog_cmds="$EVLOG_ACTIVE/cmds.jsonl"
    __evlog_seq=0; __evlog_paused=0; __evlog_read_project; __evlog_project=$__evlog_n
else
    unset EVLOG_ACTIVE EVLOG_TTY
    __evlog_start
fi
