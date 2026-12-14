# EvidenceLogger - hook de zsh (WSL / Linux).  Requiere zsh >= 5.0.
#
# Se carga con `source` desde ~/.zshrc con EVLOG_ROOT exportado (p. ej. /mnt/c/Users/x/EvidenceLogger).
# Mismo comportamiento que evlog.bash:
#   - shell exterior: crea sessions/<día>/<id>/session.json y lanza la zsh interactiva hija bajo
#     `script -q -f --log-out typescript.raw --log-timing typescript.timing` (si script falla, sigue normal)
#   - shell hija (EVLOG_PENDING): hooks nativos preexec/precmd/zshexit, OSC 6973 S/E + 133, cmds.jsonl
# Funciones: evmark [nota...] [-f hallazgo], evproject <nombre>, evpause, evresume, evstatus

[[ -n ${ZSH_VERSION:-} ]] || return 0
[[ -o interactive ]] || return 0
[[ -n ${EVLOG_ROOT:-} ]] || return 0
[[ -z ${EVLOG_DISABLE:-} ]] || return 0
[[ -z ${__evlog_loaded:-} ]] || return 0

zmodload zsh/datetime 2>/dev/null || return 0
autoload -Uz add-zsh-hook 2>/dev/null

typeset -g __evlog_tty=${TTY:-$(tty 2>/dev/null)}

# --------------------------------------------------------------------------- utilidades
__evlog_json() {  # $1 -> __evlog_j
    emulate -L zsh
    local s=$1 c out i
    s=${s//\\/\\\\}; s=${s//\"/\\\"}
    s=${s//$'\n'/\\n}; s=${s//$'\r'/\\r}; s=${s//$'\t'/\\t}; s=${s//$'\e'/\\u001b}
    if [[ $s == *[$'\x01'-$'\x1f']* ]]; then
        out=""
        for (( i = 1; i <= ${#s}; i++ )); do
            c=${s[i]}
            if [[ $c == [$'\x01'-$'\x1f'] ]]; then printf -v c '\\u%04x' "'$c"; fi
            out+=$c
        done
        s=$out
    fi
    typeset -g __evlog_j="\"$s\""
}

__evlog_now() {  # -> __evlog_e "1795000000.123"
    local e=${EPOCHREALTIME/,/.}
    local f=${e#*.}; f=${f[1,3]}
    typeset -g __evlog_e="${e%.*}.${f}"
}

__evlog_iso() {  # $1 epoch -> __evlog_t
    local e=${1/,/.} sec frac z d
    sec=${e%%.*}; frac=${e#*.}; [[ $frac == $e ]] && frac=0
    frac="${frac}000"; frac=${frac[1,3]}
    strftime -s d '%Y-%m-%dT%H:%M:%S' $sec
    strftime -s z '%z' $sec
    typeset -g __evlog_t="${d}.${frac}${z[1,3]}:${z[4,5]}"
}

__evlog_safe_name() {
    local n=$1
    n=${n##[[:space:]]#}; n=${n%%[[:space:]]#}
    n=$(printf '%s' "$n" | LC_ALL=C sed -E 's/[^A-Za-z0-9._-]+/-/g; s/^[-.]+//; s/[-.]+$//')
    typeset -g __evlog_n=${n:-default}
}

__evlog_read_project() {
    local p=""
    if [[ -r $EVLOG_ROOT/state/project ]]; then
        IFS= read -r p < "$EVLOG_ROOT/state/project"
        p=${p#$'\xef\xbb\xbf'}; p=${p%$'\r'}
    fi
    if [[ -n $p ]]; then __evlog_safe_name "$p"; else typeset -g __evlog_n=default; fi
}

# --------------------------------------------------------------------------- arranque (shell exterior)
__evlog_start() {
    [[ -e $EVLOG_ROOT/state/paused ]] && return 0
    (( $+commands[script] )) || return 0

    local host=${HOST:-$(hostname 2>/dev/null)} now_e now_iso day stamp sid dir os=linux distro="" project
    __evlog_now; now_e=$__evlog_e
    __evlog_iso $now_e; now_iso=$__evlog_t
    strftime -s day '%Y-%m-%d' ${now_e%.*}
    strftime -s stamp '%Y%m%dT%H%M%S' ${now_e%.*}
    sid="zsh-${host}-${stamp}-$$"
    dir="$EVLOG_ROOT/sessions/$day/$sid"
    mkdir -p -- "$dir" 2>/dev/null || return 0

    if [[ -n ${WSL_DISTRO_NAME:-} ]] || grep -qi microsoft /proc/version 2>/dev/null; then os=wsl; fi
    distro=${WSL_DISTRO_NAME:-}
    if [[ -z $distro && -r /etc/os-release ]]; then
        distro=$( . /etc/os-release 2>/dev/null; printf '%s' "${NAME:-}")
    fi
    __evlog_read_project; project=$__evlog_n

    local json='{"v":1'
    __evlog_json "$sid"; json+=",\"session_id\":$__evlog_j,\"shell\":\"zsh\""
    __evlog_json "$ZSH_VERSION"; json+=",\"shell_version\":$__evlog_j"
    __evlog_json "$host"; json+=",\"host\":$__evlog_j"
    __evlog_json "${USER:-$(id -un 2>/dev/null)}"; json+=",\"user\":$__evlog_j,\"pid\":$$"
    __evlog_json "$__evlog_tty"; json+=",\"tty\":$__evlog_j,\"os\":\"$os\""
    if [[ -n $distro ]]; then __evlog_json "$distro"; json+=",\"distro\":$__evlog_j"; else json+=',"distro":null'; fi
    json+=",\"started_at\":\"$now_iso\",\"started_epoch\":$now_e"
    __evlog_json "$project"; json+=",\"project\":$__evlog_j"
    __evlog_json "$PWD"; json+=",\"cwd\":$__evlog_j"
    json+=',"capture":"script","transcript":"typescript.raw","timing":"typescript.timing"}'
    print -r -- "$json" > "$dir/session.json" 2>/dev/null || return 0
    : >> "$dir/cmds.jsonl"

    __evlog_spawn_daemon

    local rc=0 zbin=${commands[zsh]:-zsh}
    [[ -x /proc/$$/exe ]] && zbin=$(readlink /proc/$$/exe 2>/dev/null || print -r -- $zbin)
    EVLOG_PENDING=$dir EVLOG_SESSION_ID=$sid EVLOG_OUTER_TTY=$__evlog_tty \
        script -q -f --log-out "$dir/typescript.raw" --log-timing "$dir/typescript.timing" \
        -c "exec ${(q)zbin} -i" || rc=$?
    if [[ -e $dir/.evlog_child ]]; then
        rm -f -- "$dir/.evlog_child" 2>/dev/null
        unset HISTFILE
        exit $rc
    fi
    # script no llegó a lanzar la shell hija: borrar la sesión vacía y seguir sin grabar.
    rm -f -- "$dir/session.json" "$dir/cmds.jsonl" "$dir/typescript.raw" "$dir/typescript.timing" 2>/dev/null
    rmdir -- "$dir" 2>/dev/null
    print -u2 -- "[evlog] no se pudo iniciar la grabación (script rc=$rc); la shell sigue sin grabar"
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
    (( $+commands[powershell.exe] && $+commands[wslpath] )) || return 0
    local wroot; wroot=$(wslpath -w "$EVLOG_ROOT" 2>/dev/null) || return 0
    ( EVLOG_ROOT_W=$wroot setsid powershell.exe -NoProfile -NonInteractive -WindowStyle Hidden -Command '
        $r=$env:EVLOG_ROOT_W; if(-not $r){ $r=$args[0] }
        $pf=Join-Path $r "state\daemon.pid"; $alive=$false
        if(Test-Path $pf){ $p=0; if([int]::TryParse(([IO.File]::ReadAllText($pf)).Trim(),[ref]$p)){ $alive=[bool](Get-Process -Id $p -EA SilentlyContinue) } }
        if(-not $alive){ $l=(Get-Content (Join-Path $r "state\daemon_cmd") | ? { $_.Trim() } | select -First 1).Trim()
          if($l.StartsWith([char]34)){ $q=$l.IndexOf([char]34,1); $e=$l.Substring(1,$q-1); $a=$l.Substring($q+1).Trim() } else { $s=$l.IndexOf(" "); if($s -lt 0){$e=$l;$a=""}else{$e=$l.Substring(0,$s);$a=$l.Substring($s+1).Trim()} }
          if($a){ Start-Process -FilePath $e -ArgumentList $a -WindowStyle Hidden } else { Start-Process -FilePath $e -WindowStyle Hidden } }
      ' "$wroot" </dev/null >/dev/null 2>&1 &! ) 2>/dev/null
    return 0
}

# --------------------------------------------------------------------------- hooks (shell hija)
__evlog_emit() { printf "$@" > /dev/tty 2>/dev/null }

__evlog_install() {
    typeset -g __evlog_dir=$EVLOG_PENDING
    typeset -g __evlog_cmds="$__evlog_dir/cmds.jsonl"
    export EVLOG_ACTIVE=$__evlog_dir EVLOG_TTY=$__evlog_tty
    unset EVLOG_PENDING
    : > "$__evlog_dir/.evlog_child" 2>/dev/null
    typeset -g __evlog_seq=0 __evlog_running=0 __evlog_paused=0 __evlog_gpaused=0
    typeset -g __evlog_cur_cmd="" __evlog_cur_start="" __evlog_cur_cwd=""
    __evlog_read_project; typeset -g __evlog_project=$__evlog_n

    # Historial con hora (": epoch:dur;cmd") y escritura inmediata
    setopt EXTENDED_HISTORY INC_APPEND_HISTORY 2>/dev/null

    add-zsh-hook preexec __evlog_preexec
    # precmd propio el PRIMERO para capturar $? del comando
    precmd_functions=(__evlog_precmd ${precmd_functions:#__evlog_precmd})
    add-zsh-hook precmd __evlog_prompt_tag
    add-zsh-hook zshexit __evlog_on_exit
}

__evlog_preexec() {
    emulate -L zsh
    [[ $1 =~ '^[[:space:]]*(evmark|evproject|evpause|evresume|evstatus)([[:space:]]|$)' ]] && return 0
    (( __evlog_paused || __evlog_gpaused )) && return 0
    __evlog_running=1
    __evlog_cur_cmd=$1
    __evlog_cur_cwd=$PWD
    (( __evlog_seq++ ))
    __evlog_now; __evlog_cur_start=$__evlog_e
    __evlog_emit '\e]6973;evlog;S;%d\a\e]133;C\a' $__evlog_seq
}

__evlog_precmd() {
    local rc=$?
    if (( __evlog_running )); then
        __evlog_running=0
        __evlog_now; local end=$__evlog_e
        __evlog_emit '\e]6973;evlog;E;%d;%d\a\e]133;D;%d\a' $__evlog_seq $rc $rc
        local ok=false; (( rc == 0 )) && ok=true
        local line="{\"t\":\"cmd\",\"seq\":$__evlog_seq"
        __evlog_json "$__evlog_cur_cmd"; line+=",\"cmd\":$__evlog_j"
        __evlog_iso $__evlog_cur_start; line+=",\"start\":\"$__evlog_t\""
        __evlog_iso $end; line+=",\"end\":\"$__evlog_t\""
        line+=",\"start_epoch\":$__evlog_cur_start,\"end_epoch\":$end,\"exit\":$rc,\"ok\":$ok"
        __evlog_json "$__evlog_cur_cwd"; line+=",\"cwd\":$__evlog_j}"
        print -r -- "$line" >> "$__evlog_cmds" 2>/dev/null
    fi
    if [[ -e $EVLOG_ROOT/state/paused ]]; then __evlog_gpaused=1; else __evlog_gpaused=0; fi
    return $rc
}

__evlog_prompt_tag() {
    local rec='%{'$'\e''[2;31m%}[REC]%{'$'\e''[0m%} ' pau='%{'$'\e''[2;33m%}[PAUSE]%{'$'\e''[0m%} '
    PROMPT=${PROMPT#$rec}; PROMPT=${PROMPT#$pau}
    if (( __evlog_paused || __evlog_gpaused )); then PROMPT="$pau$PROMPT"; else PROMPT="$rec$PROMPT"; fi
    __evlog_emit '\e]133;A\a'
}

__evlog_event() {
    __evlog_now; __evlog_iso $__evlog_e
    printf '%s,"ts":"%s","ts_epoch":%s}\n' "$1" "$__evlog_t" "$__evlog_e" >> "$__evlog_cmds" 2>/dev/null
}

__evlog_on_exit() { __evlog_event '{"t":"exit"' }

# --------------------------------------------------------------------------- funciones de usuario
evmark() {
    local finding="" a
    local -a note
    while (( $# )); do
        a=$1; shift
        case $a in
            -f|--finding) finding=${1:-}; shift ;;
            --finding=*) finding=${a#*=} ;;
            *) note+=("$a") ;;
        esac
    done
    local seq=null; (( __evlog_seq > 0 )) && seq=$__evlog_seq
    local j='{"t":"mark","seq":'$seq
    __evlog_json "${(j: :)note}"; j+=',"note":'$__evlog_j
    if [[ -n $finding ]]; then __evlog_json "$finding"; j+=',"finding":'$__evlog_j; else j+=',"finding":null'; fi
    __evlog_event "$j"
    print -r -- "[evlog] marcado comando #${seq/null/?}"
}

evproject() {
    if [[ -z ${1:-} ]]; then print -u2 "uso: evproject <nombre>"; return 1; fi
    __evlog_safe_name "$*"
    mkdir -p -- "$EVLOG_ROOT/state" 2>/dev/null
    printf '%s' "$__evlog_n" > "$EVLOG_ROOT/state/project"
    __evlog_project=$__evlog_n
    __evlog_json "$__evlog_n"
    __evlog_event '{"t":"project","name":'"$__evlog_j"
    print -r -- "[evlog] proyecto: $__evlog_n"
}

evpause() {
    (( __evlog_paused )) && return 0
    __evlog_paused=1
    __evlog_event '{"t":"pause"'
    print -r -- "[evlog] pausa: los comandos no se indexan (script sigue grabando el raw local)"
}

evresume() {
    (( __evlog_paused )) || return 0
    __evlog_paused=0
    __evlog_event '{"t":"resume"'
    print -r -- "[evlog] grabación reanudada"
}

evstatus() {
    local d=stopped
    [[ -r $EVLOG_ROOT/state/daemon.pid ]] && d="pid $(<$EVLOG_ROOT/state/daemon.pid) (Windows)"
    print -r -- "Session : ${EVLOG_SESSION_ID:-?}"
    print -r -- "Dir     : $__evlog_dir"
    print -r -- "Project : $__evlog_project"
    print -r -- "Commands: $__evlog_seq"
    print -r -- "Paused  : $( (( __evlog_paused )) && print yes || print no)"
    print -r -- "Global  : $( [[ -e $EVLOG_ROOT/state/paused ]] && print yes || print no)"
    print -r -- "TTY     : $__evlog_tty"
    print -r -- "Daemon  : $d"
}

# --------------------------------------------------------------------------- main
typeset -g __evlog_loaded=1
if [[ -n ${EVLOG_PENDING:-} && -d ${EVLOG_PENDING:-} ]]; then
    __evlog_install
elif [[ -n ${EVLOG_ACTIVE:-} && -n $__evlog_tty && ${EVLOG_TTY:-} == $__evlog_tty ]]; then
    typeset -g __evlog_dir=$EVLOG_ACTIVE __evlog_cmds="$EVLOG_ACTIVE/cmds.jsonl" __evlog_seq=0 __evlog_paused=0
    __evlog_read_project; typeset -g __evlog_project=$__evlog_n
else
    unset EVLOG_ACTIVE EVLOG_TTY
    __evlog_start
fi
