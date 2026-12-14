# EvidenceLogger - hook de Windows PowerShell 5.1 / PowerShell 7
#
# Se carga con dot-source desde el perfil, con $env:EVLOG_ROOT ya fijado:
#     $env:EVLOG_ROOT = 'C:\Users\x\EvidenceLogger'; . "$env:EVLOG_ROOT\hooks\evlog.ps1"
#
# Que hace (solo en sesiones interactivas, sin pausa global y si no esta grabando ya):
#   - crea sessions/<YYYY-MM-DD>/<session_id>/ con session.json
#   - Start-Transcript -IncludeInvocationHeader -> transcript.txt
#   - envuelve la funcion prompt (conserva la del usuario) y por cada nuevo item de
#     Get-History escribe un evento "cmd" en cmds.jsonl (UTF-8 sin BOM)
#   - muestra [REC] (o [PAUSE]) al inicio del prompt
#   - evento "exit" al salir (PowerShell.Exiting; NO se dispara si se cierra la ventana con la X)
#   - funciones evmark, evproject, evpause, evresume, evstatus, evrun
#   - arranca el daemon oculto si no corre ($env:EVLOG_DAEMON_CMD o state/daemon_cmd)
#
# Variables de entorno:
#   EVLOG_DISABLE=1       no grabar nunca
#   EVLOG_FORCE=1         grabar aunque la sesion parezca no interactiva (solo pruebas)
#   EVLOG_NO_DAEMON=1     no intentar arrancar el daemon
#   EVLOG_PS_AUTORUN=1    (opcional) antepone evrun a lineas que son un unico ejecutable nativo no interactivo
#
# Nunca debe romper la shell: todo va en try/catch silencioso.

try {
    if ($global:__evlog) { return }                       # ya esta grabando en esta sesion
    if ($env:EVLOG_DISABLE) { return }
    if (-not $env:EVLOG_ROOT) { return }

    # ---------------------------------------------------------------- interactividad
    function script:__evlog_IsInteractive {
        if ($env:EVLOG_FORCE) { return $true }
        if (-not [Environment]::UserInteractive) { return $false }
        if ($Host.Name -notin @('ConsoleHost', 'Windows PowerShell ISE Host', 'Visual Studio Code Host')) { return $false }
        try { if ([Console]::IsInputRedirected) { return $false } } catch { }
        $argv = [Environment]::GetCommandLineArgs()
        $noExit = $false; $nonInt = $false; $runs = $false
        # Opciones de powershell.exe que llevan un valor (se salta el siguiente argumento)
        $withValue = @('executionpolicy', 'ex', 'ep', 'exec', 'windowstyle', 'w', 'win', 'version', 'v',
            'psconsolefile', 'inputformat', 'inp', 'if', 'outputformat', 'o', 'of', 'configurationname',
            'config', 'workingdirectory', 'wd', 'settingsfile', 'custompipename')
        for ($i = 1; $i -lt $argv.Count; $i++) {
            $a = [string]$argv[$i]
            if ($a.Length -gt 1 -and ($a[0] -eq '-' -or $a[0] -eq '/')) {
                $n = $a.Substring(1).ToLowerInvariant()
                if ($n -eq '-') { $runs = $true; break }                       # "powershell -" lee stdin
                if ($n.Length -ge 3 -and 'noexit'.StartsWith($n)) { $noExit = $true; continue }
                if ($n.Length -ge 4 -and 'noninteractive'.StartsWith($n)) { $nonInt = $true; continue }
                if ($n -eq 'c' -or ($n.Length -ge 3 -and 'command'.StartsWith($n))) { $runs = $true; break }
                if ($n -eq 'f' -or ($n.Length -ge 2 -and 'file'.StartsWith($n))) { $runs = $true; break }
                if ($n -eq 'e' -or $n -eq 'ec' -or ($n.Length -ge 2 -and 'encodedcommand'.StartsWith($n))) { $runs = $true; break }
                if ($withValue -contains $n) { $i++ }
                continue
            }
            $runs = $true; break                                                 # argumento posicional = -Command
        }
        if ($nonInt) { return $false }
        if ($runs -and -not $noExit) { return $false }
        return $true
    }
    if (-not (__evlog_IsInteractive)) { return }

    $__evRoot = $env:EVLOG_ROOT
    try { $__evRoot = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($__evRoot) } catch { }
    if (Test-Path -LiteralPath (Join-Path $__evRoot 'state\paused')) { return }

    # ---------------------------------------------------------------- utilidades
    function global:__evlog_Json([object]$v) {
        if ($null -eq $v) { return 'null' }
        if ($v -is [bool]) { if ($v) { return 'true' } else { return 'false' } }
        if ($v -is [int] -or $v -is [long]) { return $v.ToString([Globalization.CultureInfo]::InvariantCulture) }
        if ($v -is [double] -or $v -is [decimal]) { return $v.ToString('0.###', [Globalization.CultureInfo]::InvariantCulture) }
        $s = [string]$v
        $sb = New-Object System.Text.StringBuilder ($s.Length + 2)
        [void]$sb.Append('"')
        foreach ($ch in $s.ToCharArray()) {
            $c = [int]$ch
            if ($ch -eq '"') { [void]$sb.Append('\"') }
            elseif ($ch -eq '\') { [void]$sb.Append('\\') }
            elseif ($c -lt 0x20) {
                switch ($c) {
                    10 { [void]$sb.Append('\n') }
                    13 { [void]$sb.Append('\r') }
                    9 { [void]$sb.Append('\t') }
                    default { [void]$sb.Append(('\u{0:x4}' -f $c)) }
                }
            }
            else { [void]$sb.Append($ch) }
        }
        [void]$sb.Append('"')
        return $sb.ToString()
    }

    # @{k=v} ordenado -> linea JSON. $pairs es una lista plana k1,v1,k2,v2...
    function global:__evlog_Obj([object[]]$pairs) {
        $parts = New-Object System.Collections.Generic.List[string]
        for ($i = 0; $i -lt $pairs.Count; $i += 2) {
            $parts.Add((__evlog_Json ([string]$pairs[$i])) + ':' + (__evlog_Json $pairs[$i + 1]))
        }
        return '{' + ($parts -join ',') + '}'
    }

    function global:__evlog_Iso([datetime]$d) { $d.ToString("yyyy-MM-dd'T'HH:mm:ss.fffzzz", [Globalization.CultureInfo]::InvariantCulture) }
    function global:__evlog_Epoch([datetime]$d) { ([DateTimeOffset]$d).ToUnixTimeMilliseconds() / 1000.0 }

    function global:__evlog_Append([string]$line) {
        try {
            [IO.File]::AppendAllText($global:__evlog.Cmds, $line + "`n", $global:__evlog.Utf8)
        } catch { }
    }

    function global:__evlog_SafeName([string]$n) {
        $n = ([regex]::Replace($n.Trim(), '[^A-Za-z0-9._-]+', '-')).Trim('-', '.')
        if (-not $n) { $n = 'default' }
        return $n
    }

    function global:__evlog_ReadProject {
        try {
            $p = Join-Path $env:EVLOG_ROOT 'state\project'
            if (Test-Path -LiteralPath $p) {
                $t = ([IO.File]::ReadAllText($p)).Trim([char]0xFEFF, ' ', "`r", "`n", "`t")
                if ($t) { return (__evlog_SafeName $t) }
            }
        } catch { }
        return 'default'
    }

    # ---------------------------------------------------------------- sesion
    $__evNow = Get-Date
    $__evHost = [Environment]::MachineName
    $__evId = 'powershell-{0}-{1}-{2}' -f $__evHost, $__evNow.ToString('yyyyMMddTHHmmss'), $PID
    $__evDir = Join-Path $__evRoot ('sessions\{0}\{1}' -f $__evNow.ToString('yyyy-MM-dd'), $__evId)
    [void][IO.Directory]::CreateDirectory($__evDir)

    $__evCwd = try { (Get-Location).ProviderPath } catch { "$PWD" }
    $global:__evlog = [pscustomobject]@{
        Cwd         = $__evCwd
        Root        = $__evRoot
        Dir         = $__evDir
        Id          = $__evId
        Cmds        = (Join-Path $__evDir 'cmds.jsonl')
        Transcript  = (Join-Path $__evDir 'transcript.txt')
        Utf8        = (New-Object System.Text.UTF8Encoding($false))
        Seq         = 0
        LastHistId  = 0
        LastExit    = $global:LASTEXITCODE
        Paused      = $false     # evpause (ventana)
        GPaused     = $false     # state/paused (global)
        OrigPrompt  = $function:prompt
        Project     = (__evlog_ReadProject)
        Skip        = '^\s*(evmark|evproject|evpause|evresume|evstatus)(\s|$)|evlog\.ps1'
    }
    $__evLast = Get-History -Count 1
    if ($__evLast) { $global:__evlog.LastHistId = $__evLast.Id }

    $__evMeta = __evlog_Obj @(
        'v', 1, 'session_id', $__evId, 'shell', 'powershell',
        'shell_version', $PSVersionTable.PSVersion.ToString(),
        'host', $__evHost, 'user', [Environment]::UserName, 'pid', $PID,
        'tty', $null, 'os', 'windows', 'distro', $null,
        'started_at', (__evlog_Iso $__evNow), 'started_epoch', (__evlog_Epoch $__evNow),
        'project', $global:__evlog.Project, 'cwd', $__evCwd,
        'capture', 'ps-transcript', 'transcript', 'transcript.txt', 'timing', $null,
        'ps_edition', [string]$PSVersionTable.PSEdition, 'host_name', $Host.Name)
    [IO.File]::WriteAllText((Join-Path $__evDir 'session.json'), $__evMeta, $global:__evlog.Utf8)
    [IO.File]::AppendAllText($global:__evlog.Cmds, '', $global:__evlog.Utf8)

    try { Start-Transcript -LiteralPath $global:__evlog.Transcript -IncludeInvocationHeader -Append -ErrorAction Stop | Out-Null }
    catch { try { Start-Transcript -Path $global:__evlog.Transcript -IncludeInvocationHeader -Append | Out-Null } catch { } }

    # ---------------------------------------------------------------- prompt
    function global:__evlog_OnPrompt([bool]$ok, $lastExit) {
        $s = $global:__evlog
        $s.GPaused = Test-Path -LiteralPath (Join-Path $s.Root 'state\paused')
        $h = Get-History -Count 1
        if (-not $h -or $h.Id -le $s.LastHistId) { $s.LastExit = $lastExit; return }
        $items = @($h)
        if ($h.Id -gt $s.LastHistId + 1) { $items = @(Get-History | Where-Object { $_.Id -gt $s.LastHistId }) }
        $s.LastHistId = $h.Id
        foreach ($it in $items) {
            if ($it.CommandLine -match $s.Skip) { continue }
            if ($s.Paused -or $s.GPaused) { continue }
            $isLast = ($it.Id -eq $h.Id)
            $cl = ([string]$it.CommandLine) -replace '^\s*evrun\s+', ''
            $iok = $true; $code = 0
            if ($isLast) {
                $iok = $ok -and ([string]$it.ExecutionStatus -eq 'Completed')
                if (-not $iok) {
                    # $LASTEXITCODE solo cambia con ejecutables nativos: si cambio (o es != 0 y el
                    # comando fallo) se usa; si no, 1. Ctrl+C (Stopped) -> 130.
                    if ([string]$it.ExecutionStatus -eq 'Stopped') { $code = 130 }
                    elseif ($null -ne $lastExit -and $lastExit -ne 0) { $code = [int]$lastExit }
                    else { $code = 1 }
                }
                elseif ($null -ne $lastExit -and $lastExit -ne $s.LastExit -and $lastExit -ne 0) {
                    $code = [int]$lastExit; $iok = $false
                }
            }
            $s.Seq++
            $st = $it.StartExecutionTime; $en = $it.EndExecutionTime
            __evlog_Append (__evlog_Obj @(
                't', 'cmd', 'seq', $s.Seq, 'cmd', $cl,
                'start', (__evlog_Iso $st), 'end', (__evlog_Iso $en),
                'start_epoch', (__evlog_Epoch $st), 'end_epoch', (__evlog_Epoch $en),
                'exit', $code, 'ok', $iok, 'cwd', $s.Cwd, 'status', [string]$it.ExecutionStatus,
                'hist_id', $it.Id))
        }
        $s.LastExit = $lastExit
    }

    function global:prompt {
        $__ok = $global:?
        $__le = $global:LASTEXITCODE
        try { __evlog_OnPrompt $__ok $__le } catch { }
        $p = $null
        try {
            if ($global:__evlog.OrigPrompt) { $p = & $global:__evlog.OrigPrompt }
        } catch { }
        if (-not $p) { $p = "PS $($executionContext.SessionState.Path.CurrentLocation)$('>' * ($nestedPromptLevel + 1)) " }
        try { $global:__evlog.Cwd = (Get-Location).ProviderPath } catch { }
        $global:LASTEXITCODE = $__le
        $tag = if ($global:__evlog.Paused -or $global:__evlog.GPaused) { '[PAUSE] ' } else { '[REC] ' }
        return $tag + (@($p) -join '')
    }

    # ---------------------------------------------------------------- exit
    try {
        $null = Register-EngineEvent -SourceIdentifier PowerShell.Exiting -SupportEvent -Action {
            try {
                $d = Get-Date
                [IO.File]::AppendAllText($global:__evlog.Cmds,
                    (__evlog_Obj @('t', 'exit', 'ts', (__evlog_Iso $d), 'ts_epoch', (__evlog_Epoch $d))) + "`n",
                    $global:__evlog.Utf8)
            } catch { }
        }
    } catch { }

    # ---------------------------------------------------------------- funciones de usuario
    function global:evmark {
        <# .SYNOPSIS Marca el ultimo comando como evidencia: evmark [nota] [-Finding "titulo"] [-Seq n] #>
        [CmdletBinding(PositionalBinding = $false)]
        param([Parameter(ValueFromRemainingArguments = $true)][string[]]$Note, [string]$Finding, [int]$Seq = 0)
        try {
            $s = $global:__evlog
            $n = ($Note -join ' ')
            $sq = if ($Seq -gt 0) { $Seq } elseif ($s.Seq -gt 0) { $s.Seq } else { $null }
            $d = Get-Date
            __evlog_Append (__evlog_Obj @('t', 'mark', 'seq', $sq, 'note', $n, 'finding', $(if ($Finding) { $Finding } else { $null }),
                    'ts', (__evlog_Iso $d), 'ts_epoch', (__evlog_Epoch $d)))
            Write-Host ("[evlog] marcado comando #{0}" -f $(if ($sq) { $sq } else { '?' })) -ForegroundColor DarkGray
        } catch { }
    }

    function global:evproject {
        <# .SYNOPSIS Cambia el proyecto de esta ventana y de las nuevas: evproject <nombre> #>
        param([Parameter(Mandatory = $true)][string]$Name)
        try {
            $s = $global:__evlog
            $n = __evlog_SafeName $Name
            $sd = Join-Path $s.Root 'state'
            [void][IO.Directory]::CreateDirectory($sd)
            [IO.File]::WriteAllText((Join-Path $sd 'project'), $n, $s.Utf8)
            $s.Project = $n
            $d = Get-Date
            __evlog_Append (__evlog_Obj @('t', 'project', 'name', $n, 'ts', (__evlog_Iso $d), 'ts_epoch', (__evlog_Epoch $d)))
            Write-Host "[evlog] proyecto: $n" -ForegroundColor DarkGray
        } catch { }
    }

    function global:evpause {
        <# .SYNOPSIS Deja de grabar esta ventana (para el transcript) #>
        try {
            $s = $global:__evlog
            if ($s.Paused) { return }
            $s.Paused = $true
            $d = Get-Date
            __evlog_Append (__evlog_Obj @('t', 'pause', 'ts', (__evlog_Iso $d), 'ts_epoch', (__evlog_Epoch $d)))
            try { Stop-Transcript | Out-Null } catch { }
            Write-Host '[evlog] grabacion en pausa (evresume para continuar)' -ForegroundColor DarkGray
        } catch { }
    }

    function global:evresume {
        <# .SYNOPSIS Reanuda la grabacion de esta ventana #>
        try {
            $s = $global:__evlog
            if (-not $s.Paused) { return }
            $s.Paused = $false
            try { Start-Transcript -LiteralPath $s.Transcript -IncludeInvocationHeader -Append | Out-Null } catch { }
            $h = Get-History -Count 1
            if ($h) { $s.LastHistId = $h.Id }
            $d = Get-Date
            __evlog_Append (__evlog_Obj @('t', 'resume', 'ts', (__evlog_Iso $d), 'ts_epoch', (__evlog_Epoch $d)))
            Write-Host '[evlog] grabacion reanudada' -ForegroundColor DarkGray
        } catch { }
    }

    function global:evstatus {
        <# .SYNOPSIS Estado de la grabacion #>
        $s = $global:__evlog
        $gp = Test-Path -LiteralPath (Join-Path $s.Root 'state\paused')
        $dpid = $null; $alive = $false
        try {
            $pf = Join-Path $s.Root 'state\daemon.pid'
            if (Test-Path -LiteralPath $pf) {
                $dpid = [int](([IO.File]::ReadAllText($pf)).Trim())
                $alive = [bool](Get-Process -Id $dpid -ErrorAction SilentlyContinue)
            }
        } catch { }
        [pscustomobject]@{
            Session  = $s.Id
            Dir      = $s.Dir
            Project  = $s.Project
            Commands = $s.Seq
            Paused   = $s.Paused
            GlobalPaused = $gp
            Daemon   = $(if ($alive) { "running (pid $dpid)" } else { 'stopped' })
        } | Format-List | Out-Host
    }

    function global:evrun {
        <#
        .SYNOPSIS Ejecuta un comando pasando su salida por el pipeline para que quede COMPLETA en el transcript.
        .DESCRIPTION Validado en Windows PowerShell 5.1 (consola real): la salida de ejecutables nativos llega al
        transcript de forma NO fiable (a veces entera, a veces sin la primera linea, a veces nada: whoami, ping,
        nslookup...), y la de programas que escriben con WriteConsole (cmd /c echo) nunca. Con evrun la salida
        pasa por el pipeline de PowerShell y se transcribe siempre. Ej: evrun nmap -sV 10.0.0.1
        No usar con programas interactivos (ssh, vim, python...): su stdout deja de ser una consola.
        Con $env:EVLOG_PS_AUTORUN=1 el hook antepone evrun automaticamente a lineas que son un unico ejecutable
        nativo no interactivo (ver __evlog_AutoRunRewrite).
        #>
        if ($args.Count -eq 0) { return }
        $c = $args[0]; $rest = @(); if ($args.Count -gt 1) { $rest = $args[1..($args.Count - 1)] }
        & $c @rest 2>&1 | ForEach-Object {
            if ($_ -is [System.Management.Automation.ErrorRecord]) {
                $m = $_.Exception.Message
                if ($m -eq 'System.Management.Automation.RemoteException') { '' } else { $m }
            } else { $_ }
        } | Out-Host
    }

    # Lista de programas que NO se envuelven automaticamente (interactivos / GUI)
    $global:__evlog | Add-Member -NotePropertyName NoAutoRun -NotePropertyValue @(
        'ssh', 'telnet', 'ftp', 'sftp', 'scp', 'vim', 'vi', 'nvim', 'nano', 'less', 'more', 'python', 'python3', 'py',
        'node', 'irb', 'ruby', 'powershell', 'pwsh', 'cmd', 'wsl', 'bash', 'sh', 'mysql', 'psql', 'sqlcmd', 'sqlite3',
        'msfconsole', 'nc', 'ncat', 'netcat', 'top', 'htop', 'notepad', 'explorer', 'code', 'mspaint', 'calc',
        'mstsc', 'claude', 'docker', 'kubectl', 'evil-winrm', 'git', 'runas', 'diskpart', 'netsh', 'wt')

    function global:__evlog_AutoRunRewrite([string]$line) {
        if (-not $line -or $line.Contains("`n")) { return $line }
        $tok = $null; $err = $null
        $ast = [System.Management.Automation.Language.Parser]::ParseInput($line, [ref]$tok, [ref]$err)
        if ($err -and $err.Count) { return $line }
        $st = $ast.EndBlock.Statements
        if ($st.Count -ne 1 -or -not ($st[0] -is [System.Management.Automation.Language.PipelineAst])) { return $line }
        $el = $st[0].PipelineElements
        if ($el.Count -ne 1 -or -not ($el[0] -is [System.Management.Automation.Language.CommandAst])) { return $line }
        $ca = $el[0]
        if ($ca.Redirections.Count -gt 0 -or $ca.InvocationOperator -ne 'Unknown') { return $line }
        $name = $ca.GetCommandName()
        if (-not $name -or $name -eq 'evrun') { return $line }
        $ci = Get-Command $name -ErrorAction SilentlyContinue | Select-Object -First 1
        if (-not $ci -or $ci.CommandType -ne 'Application') { return $line }
        $base = [IO.Path]::GetFileNameWithoutExtension($ci.Name).ToLowerInvariant()
        if ($global:__evlog.NoAutoRun -contains $base) { return $line }
        if ($ca.CommandElements.Count -eq 1 -and $base -in @('nslookup', 'netsh', 'ftp')) { return $line }
        return 'evrun ' + $line
    }

    if ($env:EVLOG_PS_AUTORUN -and (Get-Module PSReadLine)) {
        try {
            Set-PSReadLineKeyHandler -Key Enter -BriefDescription 'evlog-accept' -ScriptBlock {
                try {
                    $l = $null; $c = $null
                    [Microsoft.PowerShell.PSConsoleReadLine]::GetBufferState([ref]$l, [ref]$c)
                    $n = __evlog_AutoRunRewrite $l
                    if ($n -ne $l) { [Microsoft.PowerShell.PSConsoleReadLine]::Replace(0, $l.Length, $n) }
                } catch { }
                [Microsoft.PowerShell.PSConsoleReadLine]::AcceptLine()
            }
        } catch { }
    }

    # ---------------------------------------------------------------- daemon
    if (-not $env:EVLOG_NO_DAEMON) {
        try {
            $alive = $false
            $pf = Join-Path $__evRoot 'state\daemon.pid'
            if (Test-Path -LiteralPath $pf) {
                $dp = 0
                if ([int]::TryParse(([IO.File]::ReadAllText($pf)).Trim(), [ref]$dp) -and $dp -gt 0) {
                    $alive = [bool](Get-Process -Id $dp -ErrorAction SilentlyContinue)
                }
            }
            if (-not $alive) {
                $line = $env:EVLOG_DAEMON_CMD
                $cf = Join-Path $__evRoot 'state\daemon_cmd'
                if (-not $line -and (Test-Path -LiteralPath $cf)) {
                    $line = (([IO.File]::ReadAllText($cf)) -split "`r?`n" | Where-Object { $_.Trim() } | Select-Object -First 1)
                }
                if ($line) {
                    $line = $line.Trim().TrimStart([char]0xFEFF)
                    if ($line.StartsWith('"')) {
                        $q = $line.IndexOf('"', 1)
                        $exe = $line.Substring(1, $q - 1); $rest = $line.Substring($q + 1).Trim()
                    } else {
                        $sp = $line.IndexOf(' ')
                        if ($sp -lt 0) { $exe = $line; $rest = '' } else { $exe = $line.Substring(0, $sp); $rest = $line.Substring($sp + 1).Trim() }
                    }
                    if ($rest) { Start-Process -FilePath $exe -ArgumentList $rest -WindowStyle Hidden -ErrorAction SilentlyContinue | Out-Null }
                    else { Start-Process -FilePath $exe -WindowStyle Hidden -ErrorAction SilentlyContinue | Out-Null }
                }
            }
        } catch { }
    }

    Remove-Variable -Name __evNow, __evHost, __evId, __evDir, __evLast, __evCwd, __evMeta, __evRoot -ErrorAction SilentlyContinue
} catch {
    # Nunca romper la shell del usuario.
}
