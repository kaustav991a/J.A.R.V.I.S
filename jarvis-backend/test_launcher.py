import modules.utf8_stdout  # noqa: F401

import json
import re
import shutil
import subprocess
import sys
import traceback
from pathlib import Path

from modules.config import BACKEND_DIR

ROOT = Path(BACKEND_DIR).parent
PS1 = ROOT / "start_jarvis.ps1"
BAT = ROOT / "start_jarvis.bat"
MAIN_JS = ROOT / "jarvis-frontend" / "electron" / "main.js"

passed = 0
total = 0


def check(name, fn):
    global passed, total
    total += 1
    try:
        ok = bool(fn())
    except Exception:
        traceback.print_exc(file=sys.stdout)
        ok = False
    print(("PASS " if ok else "FAILED ") + name)
    if ok:
        passed += 1


def read(p):
    return p.read_text(encoding="utf-8", errors="replace") if p.exists() else ""


def code_lines(text):
    """Script lines with comments and quoted strings blanked out."""
    out = []
    for line in text.splitlines():
        line = re.sub(r"'[^']*'", "''", line)
        line = re.sub(r'"[^"]*"', '""', line)
        line = line.split("#", 1)[0]
        out.append(line)
    return out


ps1 = read(PS1)
lines = code_lines(ps1)

check("launcher files exist", lambda: PS1.exists() and BAT.exists())
check("ps1 is pure ASCII", lambda: all(ord(c) < 128 for c in ps1) and ps1)
check("ps1 has no && or ||",
      lambda: not any("&&" in ln or "||" in ln for ln in lines))
check("ps1 has no ternary / null-coalescing",
      lambda: not any(re.search(r"\?\?|\?\.|\)\s*\?\s|\s\?\s+\S+\s+:\s", ln)
                      for ln in lines) and "-AsHashtable" not in ps1)
check("ps1 declares -Dev, -NoHud and -WithOllama",
      lambda: re.search(r"param\(\s*\[switch\]\$Dev\s*,\s*\[switch\]\$NoHud\s*,"
                        r"\s*\[switch\]\$WithOllama\s*\)", ps1))
check("ps1 only looks for ensure_ollama inside if ($WithOllama)",
      lambda: ps1.index("if ($WithOllama) {") < ps1.index("ensure_ollama.ps1'")
      and ps1.index("$ollamaScript = $null") < ps1.index("if ($WithOllama) {"))
check("ps1 forwards --with-ollama to the watchdog only when opted in",
      lambda: re.search(r"if \(\$WithOllama\) \{ \$wdArgs = ' --with-ollama' \}", ps1)
      and "watchdog.py' + $wdArgs" in ps1)
check("ps1 checks venv python and .env",
      lambda: "venv\\Scripts\\python.exe" in ps1 and "'.env'" in ps1
      and "Test-Path" in ps1)
check("ps1 references watchdog.py, desk- log, /health, 90 s",
      lambda: "watchdog.py" in ps1 and "desk-" in ps1 and "/health" in ps1
      and "Wait-Url $HealthUrl 90" in ps1)

# 2026-11-15: `npm run electron:dev` exited at once (electron was not a dependency
# at all), and the launcher was waiting on the cmd wrapper, so it read that as
# "the HUD was closed" and shut JARVIS down seconds after booting it.
PKG = ROOT / "jarvis-frontend" / "package.json"
pkg = json.loads(read(PKG))
check("package.json declares electron and electron-builder",
      lambda: "electron" in pkg.get("devDependencies", {})
      and "electron-builder" in pkg.get("devDependencies", {}))
check("...and every electron:* script has the tool it runs",
      lambda: all(("electron-builder" in pkg["devDependencies"]) if "electron-builder" in v
                  else ("electron" in pkg["devDependencies"])
                  for k, v in pkg.get("scripts", {}).items() if k.startswith("electron:")))
check("ps1 starts the Electron binary, never an npm wrapper, as the HUD",
      lambda: "node_modules\\electron\\dist\\electron.exe" in ps1
      and "npm run electron:dev" not in "\n".join(lines))
check("ps1 captures HUD stderr and shows it on an early exit",
      lambda: "RedirectStandardError" in ps1 and "Show-HudStderr" in ps1
      and re.search(r"\$HudMinLifeS\s*=\s*5\b", ps1)
      and re.search(r"if \(\$life -lt \$HudMinLifeS\)", ps1))
check("ps1 falls back to the browser and waits for Ctrl+C instead of shutting down",
      lambda: re.search(r"if \(-not \$hudExe -or \$hudCrashed\)\s*\{[^}]*\{\s*"
                        r"Open-BrowserHud \$fallbackUrl\s*Wait-ForCtrlC", ps1))
check("ps1 waits for Vite to answer rather than sleeping a fixed time",
      lambda: "Wait-Url $ViteUrl" in ps1 and "Start-Sleep -Seconds 4" not in ps1)
fin = ps1[ps1.index("} finally {"):]
check("shutdown stops the helpers, then asks the watchdog, then force-stops only it",
      lambda: fin.index("foreach ($h in $Helpers)") < fin.index("/shutdown?token=")
      < fin.index("$Watchdog.WaitForExit(30000)") < fin.index("Stop-OwnTree $Watchdog.Id"))
check("the watchdog is never in the helper list, so it is never killed before it is asked",
      lambda: "Add-Helper $Watchdog" not in ps1)
check("an Ollama this run started is stopped on exit, by pid",
      lambda: "$StartedOllama = $true" in ps1
      and re.search(r"if \(\$StartedOllama\)\s*\{\s*\$opid = Get-ListenerPid \$OllamaPort", fin))
check("ps1 sets PYTHONUTF8", lambda: "PYTHONUTF8" in ps1)
check("ps1 uses authenticated /shutdown", lambda: "/shutdown?token=" in ps1)
check("ps1 has try/finally cleanup",
      lambda: re.search(r"\btry\s*\{", ps1) and re.search(r"\}\s*finally\s*\{", ps1))
check("ps1 never uses Stop-Process -Name",
      lambda: not re.search(r"Stop-Process\s+-Name", ps1, re.I)
      and "taskkill.exe /IM" not in ps1)
check("ps1 never prints .env content",
      lambda: not re.search(r"Get-Content[^\n]*\.env|Write-Host[^\n]*\$Token", ps1))
check("bat forwards %*",
      lambda: "%*" in read(BAT) and "start_jarvis.ps1" in read(BAT)
      and "-ExecutionPolicy Bypass" in read(BAT))

js = read(MAIN_JS)
check("main.js waits on /health and has a splash",
      lambda: "/health" in js and "splash" in js.lower())
# 2026-11-15: the shell only ever made the notch and the sidecar, so on the desk
# the full HUD was never on screen at all.
check("main.js creates the full HUD window at startup, on the default route",
      lambda: "function createHudWindow()" in js and "loadRoute(hudWindow, '')" in js
      and re.search(r"createAllWindows = \(\) => \{\s*createHudWindow\(\);\s*"
                    r"createNotchWindow\(\);\s*createSidecarWindow\(\);", js)
      and js.count("createAllWindows();") >= 3)
check("main.js exposes hud:show and hud:toggle, and the preload forwards both",
      lambda: "ipcMain.on('hud:show'" in js and "ipcMain.on('hud:toggle'" in js
      and "ipcRenderer.send('hud:show')" in read(MAIN_JS.parent / "preload.js")
      and "ipcRenderer.send('hud:toggle')" in read(MAIN_JS.parent / "preload.js"))
notch = read(ROOT / "jarvis-frontend" / "src" / "NotchView.jsx")
check("the notch has an expand button and opens the HUD when a login starts",
      lambda: "window.jarvisAPI.toggleHud()" in notch and "window.jarvisAPI?.showHud?.()" in notch
      and "'booting', 'waking'" in notch)
check("the notch reads the current state out of sys.hello",
      lambda: "data.ev === 'sys.hello'" in notch and "snap['voice.state']" in notch)
check("the notch button is clickable, not part of the drag region",
      lambda: re.search(r"\.notch-expand \{[^}]*-webkit-app-region: no-drag",
                        read(ROOT / "jarvis-frontend" / "src" / "NotchView.scss")))
check("main.js keeps contextIsolation",
      lambda: "contextIsolation: true" in js and "nodeIntegration: false" in js)


def parse_ok():
    exe = shutil.which("powershell.exe")
    if not exe:
        print("note: powershell.exe unavailable - parse check skipped (pass)")
        return True
    cmd = ("$e=$null;$t=$null;"
           "[void][System.Management.Automation.Language.Parser]::ParseFile("
           "'" + str(PS1).replace("'", "''") + "',[ref]$t,[ref]$e);"
           "if($e -and $e.Count -gt 0){$e|ForEach-Object{$_.Message};exit 1}")
    r = subprocess.run([exe, "-NoProfile", "-Command", cmd], capture_output=True,
                       text=True, timeout=40)
    if r.returncode != 0:
        print(r.stdout[-800:])
    return r.returncode == 0


check("ps1 parses with zero errors", parse_ok)

if __name__ == "__main__":
    print(f"{passed}/{total} passed.")
    sys.exit(0 if passed == total else 1)
