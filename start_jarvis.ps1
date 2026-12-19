# start_jarvis.ps1 - one-command launcher for J.A.R.V.I.S. (Windows PowerShell 5.1)
#
#   .\start_jarvis.ps1            watchdog + backend + built HUD
#   .\start_jarvis.ps1 -Dev       watchdog + backend + Vite + Electron (dev)
#   .\start_jarvis.ps1 -NoHud     watchdog + backend only
#   -WithOllama                   also start Ollama (tools\ensure_ollama.ps1) and
#                                 keep it ensured on every respawn. OFF by default:
#                                 Ollama costs GBs of RAM and reasoning is cloud-first.
#                                 An Ollama THIS run started is stopped on exit.
#
# Ctrl+C or closing the HUD asks the watchdog to shut down (authenticated),
# waits for it, and only then falls back to killing the processes THIS script
# started. Secrets are never printed.
#
# The HUD is the real Electron process, never an npm/cmd wrapper: a wrapper's
# exit says nothing about the window. If Electron is missing, or dies inside
# its first 5 seconds, its stderr is shown, the HUD opens in the browser
# instead, and JARVIS keeps running until Ctrl+C.
param([switch]$Dev, [switch]$NoHud, [switch]$WithOllama)

$ErrorActionPreference = 'Stop'

$Root     = $PSScriptRoot
$Backend  = Join-Path $Root 'jarvis-backend'
$Frontend = Join-Path $Root 'jarvis-frontend'
$Python   = Join-Path $Backend 'venv\Scripts\python.exe'
$EnvFile  = Join-Path $Backend '.env'
$LogDir   = Join-Path $Backend 'logs'

function Write-Step([string]$msg) { Write-Host "[JARVIS] $msg" }
function Write-Warn([string]$msg) { Write-Host "[JARVIS] WARNING: $msg" -ForegroundColor Yellow }

if (-not (Test-Path -LiteralPath $Python)) {
    Write-Host "[JARVIS] ERROR: backend venv not found at $Python" -ForegroundColor Red
    Write-Host "[JARVIS] Create it first: python -m venv jarvis-backend\venv, then pip install -r jarvis-backend\requirements.txt"
    exit 1
}
if (-not (Test-Path -LiteralPath $EnvFile)) {
    Write-Host "[JARVIS] ERROR: $EnvFile is missing. Copy .env.example to .env and fill it in." -ForegroundColor Red
    exit 1
}

# Read one KEY from .env (value is returned to the caller, never printed here).
function Get-DotenvValue([string]$Key) {
    $found = $null
    foreach ($line in [System.IO.File]::ReadAllLines($EnvFile)) {
        $t = $line.Trim()
        if ($t.StartsWith('#') -or -not $t.Contains('=')) { continue }
        $idx = $t.IndexOf('=')
        if ($t.Substring(0, $idx).Trim() -eq $Key) {
            $found = $t.Substring($idx + 1).Trim().Trim('"').Trim("'")
        }
    }
    return $found
}

function Get-Setting([string]$Key, [string]$Default) {
    $v = [Environment]::GetEnvironmentVariable($Key)
    if ([string]::IsNullOrEmpty($v)) { $v = Get-DotenvValue $Key }
    if ([string]::IsNullOrEmpty($v)) { $v = $Default }
    return $v
}

# Same defaults as the backend / watchdog.
$HostName    = Get-Setting 'JARVIS_HOST' '127.0.0.1'
$Port        = Get-Setting 'JARVIS_PORT' '8000'
$ControlPort = Get-Setting 'WATCHDOG_CONTROL_PORT' '8009'
if ($HostName -eq '0.0.0.0') { $HostName = '127.0.0.1' }
$HealthUrl   = "http://${HostName}:${Port}/health"
$ViteUrl     = 'http://localhost:5173/'
$OllamaPort  = 11434
$HudMinLifeS = 5          # a HUD that exits sooner than this crashed; it was not closed

# The shutdown token: use the configured one, else mint a session token and
# hand it to the child so this script can still talk it down.
$Token = Get-Setting 'WATCHDOG_TOKEN' ''
if ([string]::IsNullOrEmpty($Token)) {
    $Token = [Guid]::NewGuid().ToString('N')
}

$Helpers  = New-Object System.Collections.ArrayList   # @{Id; Name} started by THIS script, besides the watchdog
$Watchdog = $null
$Hud      = $null
$HudErr   = $null
$StartedOllama = $false

function Test-Url([string]$Url, [int]$TimeoutSec) {
    try {
        $r = Invoke-WebRequest -UseBasicParsing -Uri $Url -TimeoutSec $TimeoutSec
        return ($r.StatusCode -eq 200)
    } catch {
        return $false
    }
}

function Test-Health { return (Test-Url $HealthUrl 3) }

function Wait-Url([string]$Url, [int]$Seconds) {
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline) {
        if ($Watchdog -and $Watchdog.HasExited) { return $false }
        if (Test-Url $Url 2) { return $true }
        Start-Sleep -Milliseconds 500
    }
    return $false
}

function Get-ListenerPid([int]$LocalPort) {
    try {
        $c = Get-NetTCPConnection -State Listen -LocalPort $LocalPort -ErrorAction Stop | Select-Object -First 1
        if ($c) { return [int]$c.OwningProcess }
    } catch { }
    return 0
}

function Stop-OwnTree([int]$ProcId) {
    # Kill one process tree we started. Never by name.
    try { & taskkill.exe /PID $ProcId /T /F 2>$null | Out-Null } catch { }
}

function Add-Helper($Process, [string]$Name) {
    [void]$Helpers.Add(@{ Id = $Process.Id; Name = $Name })
}

# Start the real HUD executable (electron.exe or the packaged HUD) with its
# stderr captured, so a crash on startup can be shown instead of guessed at.
function Start-HudProcess([string]$Exe, [string]$Arguments, [string]$Stamp) {
    $script:HudErr = Join-Path $LogDir "hud-$Stamp.err.log"
    $hudOut = Join-Path $LogDir "hud-$Stamp.out.log"
    $p = @{
        FilePath               = $Exe
        WorkingDirectory       = $Frontend
        PassThru               = $true
        RedirectStandardError  = $script:HudErr
        RedirectStandardOutput = $hudOut
    }
    if (-not [string]::IsNullOrEmpty($Arguments)) { $p['ArgumentList'] = $Arguments }
    return (Start-Process @p)
}

function Show-HudStderr {
    if ($HudErr -and (Test-Path -LiteralPath $HudErr)) {
        $tail = @(Get-Content -LiteralPath $HudErr -Tail 25 -ErrorAction SilentlyContinue)
        if ($tail.Count -gt 0) {
            Write-Warn "HUD stderr ($HudErr):"
            foreach ($line in $tail) { Write-Host "    $line" -ForegroundColor DarkYellow }
            return
        }
    }
    Write-Warn 'HUD wrote nothing to stderr.'
}

function Open-BrowserHud([string]$Url) {
    Write-Step "Opening the HUD in the browser instead: $Url"
    try { Start-Process $Url | Out-Null } catch { Write-Warn "Could not open a browser: $($_.Exception.Message)" }
}

function Wait-ForCtrlC {
    Write-Step 'JARVIS is running (no HUD window to wait on). Press Ctrl+C to stop.'
    while (-not $Watchdog.HasExited) { Start-Sleep -Seconds 1 }
    Write-Warn 'The watchdog exited on its own.'
}

# --- One desk at a time ------------------------------------------------------
# Live desk run, 2026-12-19: a second launch started a second watchdog while a
# desk already served this port. Its /health wait was answered by the OLD desk
# ("Backend is up"), and its own server failed to bind 15 times, each attempt
# taking the mic, the camera and the cloud bridge before tearing down. Checked
# before the try below, so its cleanup has nothing of ours to undo.
foreach ($p in @($Port, $ControlPort)) {
    $owner = Get-ListenerPid ([int]$p)
    if ($owner -ne 0) {
        Write-Host "[JARVIS] ERROR: port $p is already served by pid $owner - a desk is already running. Stop it first (Ctrl+C in its launcher window), then start again." -ForegroundColor Red
        exit 3
    }
}

try {
    # --- Ollama (opt-in, best effort) -----------------------------------------
    $ollamaScript = $null
    if ($WithOllama) {
        foreach ($cand in @((Join-Path $Root 'tools\ensure_ollama.ps1'), (Join-Path $Backend 'tools\ensure_ollama.ps1'))) {
            if (Test-Path -LiteralPath $cand) { $ollamaScript = $cand; break }
        }
        if (-not $ollamaScript) { Write-Warn 'ensure_ollama.ps1 not found; Ollama not started.' }
    } else {
        Write-Step 'Ollama skipped (pass -WithOllama to start it).'
    }
    if ($ollamaScript) {
        $ollamaWasUp = ((Get-ListenerPid $OllamaPort) -ne 0)
        Write-Step 'Ensuring Ollama is up...'
        try {
            & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $ollamaScript
            if ($LASTEXITCODE -ne 0) { Write-Warn "ensure_ollama exited with code $LASTEXITCODE; continuing." }
        } catch {
            Write-Warn "ensure_ollama failed: $($_.Exception.Message); continuing."
        }
        if (-not $ollamaWasUp) {
            if ((Get-ListenerPid $OllamaPort) -ne 0) { $StartedOllama = $true }
        }
    }

    # --- Watchdog + backend ---------------------------------------------------
    if (-not (Test-Path -LiteralPath $LogDir)) { New-Item -ItemType Directory -Path $LogDir | Out-Null }
    $stamp   = Get-Date -Format 'yyyyMMdd-HHmmss'
    $LogFile = Join-Path $LogDir "desk-$stamp.log"

    $env:PYTHONUTF8 = '1'
    $env:WATCHDOG_TOKEN = $Token
    # cmd.exe does the redirection so stdout and stderr land in the one log.
    $wdArgs = ''
    if ($WithOllama) { $wdArgs = ' --with-ollama' }
    $cmdLine = '/c ""' + $Python + '" watchdog.py' + $wdArgs + ' >> "' + $LogFile + '" 2>&1"'
    Write-Step "Starting watchdog (log: $LogFile)"
    $Watchdog = Start-Process -FilePath 'cmd.exe' -ArgumentList $cmdLine `
        -WorkingDirectory $Backend -WindowStyle Hidden -PassThru

    Write-Step "Waiting for $HealthUrl (up to 90 s)..."
    if (-not (Wait-Url $HealthUrl 90)) {
        Write-Host "[JARVIS] ERROR: backend did not answer /health within 90 s. See $LogFile" -ForegroundColor Red
        exit 2
    }
    Write-Step 'Backend is up.'

    # --- HUD ------------------------------------------------------------------
    if ($NoHud) {
        Write-Step 'HUD skipped (-NoHud).'
        Wait-ForCtrlC
    } else {
        $hudExe = $null
        $hudArgs = ''
        $fallbackUrl = "http://${HostName}:${Port}/hud/"

        if ($Dev) {
            $fallbackUrl = $ViteUrl
            if (Test-Url $ViteUrl 2) {
                Write-Step 'Vite dev server is already running.'
            } else {
                Write-Step 'Starting Vite dev server...'
                $vite = Start-Process -FilePath 'cmd.exe' -ArgumentList '/c npm run dev' `
                    -WorkingDirectory $Frontend -WindowStyle Hidden -PassThru
                Add-Helper $vite 'Vite dev server'
                if (-not (Wait-Url $ViteUrl 45)) { Write-Warn "Vite did not answer on $ViteUrl within 45 s." }
            }
            # The binary itself, not `npm run electron:dev`: that is a cmd -> npm ->
            # electron chain whose first link is all Start-Process can hand back.
            $electron = Join-Path $Frontend 'node_modules\electron\dist\electron.exe'
            if (Test-Path -LiteralPath $electron) {
                $hudExe = $electron
                $hudArgs = '.'
            } else {
                Write-Warn "Electron is not installed ($electron)."
                Write-Warn 'Fix: cd jarvis-frontend; npm install   (see JARVIS_TRACKER.md if the binary is still missing)'
            }
        } else {
            # There is no "run the packaged app" script; electron:dir (vite build +
            # electron-builder --win --dir) is the closest, and lands in
            # release\win-unpacked.
            $exe = Join-Path $Frontend 'release\win-unpacked\J.A.R.V.I.S. HUD.exe'
            if (-not (Test-Path -LiteralPath $exe)) {
                Write-Step 'Built HUD not found; building it (npm run electron:dir)...'
                $build = Start-Process -FilePath 'cmd.exe' -ArgumentList '/c npm run electron:dir' `
                    -WorkingDirectory $Frontend -WindowStyle Hidden -PassThru
                Add-Helper $build 'HUD build'
                $build.WaitForExit()
                if ($build.ExitCode -ne 0) { Write-Warn "HUD build failed (exit $($build.ExitCode))." }
            }
            if (Test-Path -LiteralPath $exe) { $hudExe = $exe } else { Write-Warn 'No built HUD is available.' }
        }

        $hudCrashed = $false
        if ($hudExe) {
            Write-Step "Starting HUD: $hudExe $hudArgs"
            $hudStart = Get-Date
            $Hud = Start-HudProcess $hudExe $hudArgs $stamp
            Add-Helper $Hud 'HUD'
            Write-Step 'JARVIS is running. Close the HUD or press Ctrl+C to stop.'
            while (-not $Hud.HasExited -and -not $Watchdog.HasExited) { Start-Sleep -Milliseconds 500 }
            if ($Hud.HasExited) {
                $life = ((Get-Date) - $hudStart).TotalSeconds
                if ($life -lt $HudMinLifeS) {
                    $hudCrashed = $true
                    Write-Warn ("HUD exited after {0:N1} s (exit code {1}). That is a crash, not a close." -f $life, $Hud.ExitCode)
                    Show-HudStderr
                } else {
                    Write-Step 'HUD closed.'
                }
            } else {
                Write-Warn 'The watchdog exited on its own.'
            }
        }
        if (-not $hudExe -or $hudCrashed) {
            if (-not $Watchdog.HasExited) {
                Open-BrowserHud $fallbackUrl
                Wait-ForCtrlC
            }
        }
    }
} finally {
    Write-Step 'Shutting down...'
    # 1. The helpers first (HUD, Vite): they are ours, they hold no state, and
    #    stopping them is the plan, not a fallback.
    foreach ($h in $Helpers) {
        $p = Get-Process -Id $h.Id -ErrorAction SilentlyContinue
        if ($p -and -not $p.HasExited) {
            Write-Step "Stopping $($h.Name)."
            Stop-OwnTree $h.Id
        }
    }
    # 2. The watchdog: asked, authenticated, and given time to take the server down.
    if ($Watchdog -and -not $Watchdog.HasExited) {
        try {
            $url = "http://127.0.0.1:${ControlPort}/shutdown?token=" + [Uri]::EscapeDataString($Token)
            Invoke-WebRequest -UseBasicParsing -Uri $url -Method Post -TimeoutSec 5 | Out-Null
            Write-Step 'Shutdown requested; waiting for the watchdog to exit (up to 30 s)...'
        } catch {
            Write-Warn 'Shutdown endpoint did not accept the request.'
        }
        if ($Watchdog.WaitForExit(30000)) {
            Write-Step 'Watchdog exited cleanly.'
        } else {
            Write-Warn "Watchdog (process $($Watchdog.Id)) did not exit in 30 s; stopping its tree."
            Stop-OwnTree $Watchdog.Id
        }
    }
    # 3. Ollama, only if this run is what started it.
    if ($StartedOllama) {
        $opid = Get-ListenerPid $OllamaPort
        if ($opid -ne 0) {
            Write-Step 'Stopping the Ollama this run started.'
            Stop-OwnTree $opid
        }
    }
    $Token = $null
    Remove-Item Env:\WATCHDOG_TOKEN -ErrorAction SilentlyContinue
    Write-Step 'JARVIS is offline.'
}
