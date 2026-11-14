# start_jarvis.ps1 - one-command launcher for J.A.R.V.I.S. (Windows PowerShell 5.1)
#
#   .\start_jarvis.ps1            watchdog + backend + built HUD
#   .\start_jarvis.ps1 -Dev       watchdog + backend + Vite + electron:dev
#   .\start_jarvis.ps1 -NoHud     watchdog + backend only
#   -WithOllama                   also start Ollama (tools\ensure_ollama.ps1) and
#                                 keep it ensured on every respawn. OFF by default:
#                                 Ollama costs GBs of RAM and reasoning is cloud-first.
#
# Ctrl+C or closing the HUD asks the watchdog to shut down (authenticated),
# waits for it, and only then falls back to killing the processes THIS script
# started. Secrets are never printed.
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

# The shutdown token: use the configured one, else mint a session token and
# hand it to the child so this script can still talk it down.
$Token = Get-Setting 'WATCHDOG_TOKEN' ''
if ([string]::IsNullOrEmpty($Token)) {
    $Token = [Guid]::NewGuid().ToString('N')
}

$Started = New-Object System.Collections.ArrayList   # PIDs started by THIS script
$Watchdog = $null
$Hud = $null

function Test-Health {
    try {
        $r = Invoke-WebRequest -UseBasicParsing -Uri $HealthUrl -TimeoutSec 3
        return ($r.StatusCode -eq 200)
    } catch {
        return $false
    }
}

function Stop-OwnTree([int]$ProcId) {
    # Kill one process tree we started. Never by name.
    try { & taskkill.exe /PID $ProcId /T /F | Out-Null } catch { }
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
        Write-Step 'Ensuring Ollama is up...'
        try {
            & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $ollamaScript
            if ($LASTEXITCODE -ne 0) { Write-Warn "ensure_ollama exited with code $LASTEXITCODE; continuing." }
        } catch {
            Write-Warn "ensure_ollama failed: $($_.Exception.Message); continuing."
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
    [void]$Started.Add($Watchdog.Id)

    Write-Step "Waiting for $HealthUrl (up to 90 s)..."
    $deadline = (Get-Date).AddSeconds(90)
    $up = $false
    while ((Get-Date) -lt $deadline) {
        if ($Watchdog.HasExited) { break }
        if (Test-Health) { $up = $true; break }
        Start-Sleep -Seconds 2
    }
    if (-not $up) {
        Write-Host "[JARVIS] ERROR: backend did not answer /health within 90 s. See $LogFile" -ForegroundColor Red
        exit 2
    }
    Write-Step 'Backend is up.'

    # --- HUD ------------------------------------------------------------------
    if ($NoHud) {
        Write-Step 'HUD skipped (-NoHud). Press Ctrl+C to stop JARVIS.'
        while (-not $Watchdog.HasExited) { Start-Sleep -Seconds 1 }
    } else {
        $npm = (Get-Command npm.cmd -ErrorAction Stop).Source
        if ($Dev) {
            Write-Step 'Starting Vite dev server...'
            $vite = Start-Process -FilePath 'cmd.exe' -ArgumentList '/c npm run dev' `
                -WorkingDirectory $Frontend -WindowStyle Hidden -PassThru
            [void]$Started.Add($vite.Id)
            Start-Sleep -Seconds 4
            Write-Step 'Starting HUD: npm run electron:dev'
            $Hud = Start-Process -FilePath 'cmd.exe' -ArgumentList '/c npm run electron:dev' `
                -WorkingDirectory $Frontend -WindowStyle Hidden -PassThru
            [void]$Started.Add($Hud.Id)
        } else {
            # There is no "run the packaged app" script; electron:dir (vite build +
            # electron-builder --win --dir) is the closest, and lands in
            # release\win-unpacked.
            $exe = Join-Path $Frontend 'release\win-unpacked\J.A.R.V.I.S. HUD.exe'
            if (-not (Test-Path -LiteralPath $exe)) {
                Write-Step 'Built HUD not found; building it (npm run electron:dir)...'
                $build = Start-Process -FilePath 'cmd.exe' -ArgumentList '/c npm run electron:dir' `
                    -WorkingDirectory $Frontend -WindowStyle Hidden -PassThru
                [void]$Started.Add($build.Id)
                $build.WaitForExit()
                if ($build.ExitCode -ne 0 -or -not (Test-Path -LiteralPath $exe)) {
                    Write-Warn 'HUD build failed; backend keeps running. Use -Dev or -NoHud.'
                    $exe = $null
                }
            }
            if ($exe) {
                Write-Step 'Starting built HUD.'
                $Hud = Start-Process -FilePath $exe -WorkingDirectory $Frontend -PassThru
                [void]$Started.Add($Hud.Id)
            }
        }
        if ($Hud) {
            Write-Step 'JARVIS is running. Close the HUD or press Ctrl+C to stop.'
            while (-not $Hud.HasExited -and -not $Watchdog.HasExited) { Start-Sleep -Seconds 1 }
        } else {
            while (-not $Watchdog.HasExited) { Start-Sleep -Seconds 1 }
        }
    }
} finally {
    Write-Step 'Shutting down...'
    if ($Watchdog -and -not $Watchdog.HasExited) {
        try {
            $url = "http://127.0.0.1:${ControlPort}/shutdown?token=" + [Uri]::EscapeDataString($Token)
            Invoke-WebRequest -UseBasicParsing -Uri $url -Method Post -TimeoutSec 5 | Out-Null
            Write-Step 'Shutdown requested; waiting for the watchdog to exit...'
        } catch {
            Write-Warn 'Shutdown endpoint did not accept the request.'
        }
        [void]$Watchdog.WaitForExit(30000)
    }
    # Bounded fallback: only the process trees this script started.
    foreach ($id in $Started) {
        $p = Get-Process -Id $id -ErrorAction SilentlyContinue
        if ($p -and -not $p.HasExited) {
            Write-Warn "Process $id still alive; stopping its tree."
            Stop-OwnTree $id
        }
    }
    $Token = $null
    Remove-Item Env:\WATCHDOG_TOKEN -ErrorAction SilentlyContinue
}
