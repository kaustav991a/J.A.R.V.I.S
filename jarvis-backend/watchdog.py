"""
watchdog.py — The Unkillable Supervisor
========================================

A standalone, dependency-light process manager that lives OUTSIDE the FastAPI app.
Its whole job is to keep J.A.R.V.I.S.'s server breathing.

WHAT IT DOES
------------
1. Launches the FastAPI server (`uvicorn main:app`) as a child process.
2. Continuously monitors that child. If `main.py` crashes, throws a fatal
   exception, or is killed from Task Manager, the watchdog logs the death and
   immediately restarts it. The server effectively cannot stay down.
3. Exposes a TINY authenticated control endpoint (localhost only) so the operator
   can take the whole system OFFLINE on purpose — the one legitimate way to stop
   the restart loop. Without the token, nothing can talk it down.

WHY A SEPARATE PROCESS
----------------------
A supervisor that lived inside the app would die with the app. By running the
server as a child of this script, a crash in the server never touches the
watchdog — it just observes the exit and respawns.

USAGE
-----
    python watchdog.py [--with-hud] [--with-ollama]

    --with-hud   also supervise the HUD (Electron) process under the same
                 RespawnPolicy. Off by default; absent = exactly the old behaviour.
    --with-ollama  run tools/ensure_ollama.ps1 (best-effort) before every spawn.
                 Off by default (it costs GBs of RAM on a 16 GB box); the env var
                 JARVIS_ENSURE_OLLAMA=1 does the same.

WP-4.5 self-healing: once the child has been up 30 s the watchdog probes the
server's /health every 5 s. 3 consecutive probe failures, or loop_lag_ms > 2000,
terminate the child and respawn it under RespawnPolicy (give-up + owner alert
unchanged). tools/ensure_ollama.ps1 runs (best-effort) before every spawn ONLY
with --with-ollama / JARVIS_ENSURE_OLLAMA=1.

Graceful shutdown (the only clean way to stop without a restart):
    curl -X POST "http://127.0.0.1:8009/shutdown?token=YOUR_TOKEN"
    (or, from Telegram:  /offline YOUR_TOKEN)

Ctrl+C also stops the watchdog and its child cleanly.

CONFIG (.env or environment)
----------------------------
    WATCHDOG_TOKEN          required-ish — shared secret for /shutdown (auto-generated & printed if unset)
    WATCHDOG_CONTROL_PORT   default 8009 — localhost control port
    JARVIS_HOST             default 127.0.0.1 — uvicorn bind host
    JARVIS_PORT             default 8000 — uvicorn bind port
    WATCHDOG_MAX_RAPID_FAILS  default 5 — abort if it crashes this many times in WATCHDOG_RAPID_WINDOW s
    WATCHDOG_RAPID_WINDOW     default 60 — rapid-crash window (seconds)
"""

from __future__ import annotations

import os
import sys
import time
import signal
import json
import secrets
import threading
import subprocess
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse, parse_qs

# Force UTF-8 on stdout/stderr so the emoji log lines below can't raise
# UnicodeEncodeError when stdout is redirected (service/pipe/Electron shell → cp1252).
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# Load .env so token/ports can live alongside the rest of J.A.R.V.I.S.'s config.
#
# F-03: this used to be `except Exception: pass`, and on 2026-08-08 that cost
# the one alert that matters. Launched under an interpreter without
# python-dotenv, the watchdog ran with NO environment at all, then gave up on a
# crash loop and reported "No TELEGRAM_BOT_TOKEN / TELEGRAM_USER_ID — owner
# alert not sent" while .env contained both. The single signal that says the
# server is unrecoverable failed silently AND blamed the wrong thing.
#
# A watchdog has no business running blind about its own config, so the failure
# is now loud and it is remembered — _notify_owner_down uses it to say which of
# the two things went wrong.
DOTENV_LOADED = False
DOTENV_ERROR: str | None = None
try:
    from dotenv import load_dotenv
    load_dotenv()
    DOTENV_LOADED = True
except ImportError:
    DOTENV_ERROR = ("python-dotenv is not installed for this interpreter, so "
                    ".env was NOT read")
except Exception as _dotenv_exc:            # a malformed .env, a permissions fault
    DOTENV_ERROR = f".env could not be loaded: {type(_dotenv_exc).__name__}: {_dotenv_exc}"

# ── Paths ────────────────────────────────────────────────────────────────────
HERE = os.path.dirname(os.path.abspath(__file__))
LOG_PATH = os.path.join(HERE, "watchdog.log")

# ── Config ────────────────────────────────────────────────────────────────────
CONTROL_PORT = int(os.getenv("WATCHDOG_CONTROL_PORT", "8009"))
HOST = os.getenv("JARVIS_HOST", "127.0.0.1")
PORT = os.getenv("JARVIS_PORT", "8000")
MAX_RAPID_FAILS = int(os.getenv("WATCHDOG_MAX_RAPID_FAILS", "5"))
RAPID_WINDOW = int(os.getenv("WATCHDOG_RAPID_WINDOW", "60"))
# After this many consecutive rapid-crash BACKOFF cycles with no healthy run in
# between, stop respawning and alert the owner: the server is permanently broken
# (bad config, missing dep, corrupt state) and blind respawning just spins the CPU.
MAX_GIVEUP_CYCLES = int(os.getenv("WATCHDOG_MAX_GIVEUP_CYCLES", "3"))

# A token is mandatory for shutdown. If the operator didn't set one, generate a
# session token and print it loudly — that way the endpoint is never wide open.
TOKEN = os.getenv("WATCHDOG_TOKEN", "").strip()
if not TOKEN:
    TOKEN = secrets.token_urlsafe(16)
    _TOKEN_AUTOGEN = True
else:
    _TOKEN_AUTOGEN = False


# ── Shared shutdown flag (set by the control endpoint or Ctrl+C) ──────────────
_shutdown_event = threading.Event()


def log(msg: str) -> None:
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{stamp}] {msg}"
    print(line, flush=True)
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


# ════════════════════════════════════════════════════════════════════════════
# Authenticated control endpoint (localhost only)
# ════════════════════════════════════════════════════════════════════════════
class _ControlHandler(BaseHTTPRequestHandler):
    def _respond(self, code: int, body: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(body.encode("utf-8"))

    def _check_token(self) -> bool:
        qs = parse_qs(urlparse(self.path).query)
        supplied = (qs.get("token", [""])[0]).strip()
        return bool(supplied) and secrets.compare_digest(supplied, TOKEN)

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        if path == "/shutdown":
            if not self._check_token():
                log(f"⛔ Rejected shutdown attempt from {self.client_address[0]} (bad/missing token).")
                return self._respond(403, "Forbidden: invalid token.\n")
            log("✅ Authenticated shutdown requested — taking the system offline.")
            self._respond(200, "J.A.R.V.I.S. is going offline. Watchdog stopping.\n")
            _shutdown_event.set()
        else:
            self._respond(404, "Not found.\n")

    def do_GET(self) -> None:
        # Lightweight health check — no token needed, exposes no secrets.
        if urlparse(self.path).path == "/health":
            self._respond(200, "watchdog: alive\n")
        else:
            self._respond(404, "Not found.\n")

    def log_message(self, *args) -> None:  # silence default stderr spam
        return


def _start_control_server() -> HTTPServer | None:
    try:
        # 127.0.0.1 only — never reachable off-box.
        server = HTTPServer(("127.0.0.1", CONTROL_PORT), _ControlHandler)
    except Exception as e:
        log(f"⚠️  Could not bind control port {CONTROL_PORT}: {e}. Shutdown endpoint disabled.")
        return None
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    log(f"Control endpoint listening on http://127.0.0.1:{CONTROL_PORT} (POST /shutdown?token=…).")
    return server


# ════════════════════════════════════════════════════════════════════════════
# Child process management
# ════════════════════════════════════════════════════════════════════════════
def _server_command() -> list[str]:
    # Reuse THIS interpreter (the venv's python) so the child inherits the same
    # environment/packages. No --reload: the watchdog is the supervisor now.
    return [
        sys.executable, "-m", "uvicorn", "main:app",
        "--host", HOST, "--port", str(PORT),
    ]


class RespawnPolicy:
    """Pure respawn / give-up bookkeeping (no processes) so it is unit-testable.

    Feed each child death via record_death(uptime, now); it returns whether to
    back off (rapid flapping) and whether to GIVE UP (too many backoff cycles
    with no healthy run in between). A run that survived >= rapid_window resets
    the give-up strike count — a server that ran fine for a while and then died
    is a transient crash, not a startup fault.
    """

    def __init__(self, max_rapid: int = 5, rapid_window: int = 60, max_giveup: int = 3):
        self.max_rapid = max_rapid
        self.rapid_window = rapid_window
        self.max_giveup = max_giveup
        self.crash_times: list[float] = []
        self.giveup_strikes = 0

    def record_death(self, uptime: float, now: float) -> dict:
        if uptime >= self.rapid_window:
            self.giveup_strikes = 0          # healthy run — reset the strike count
        self.crash_times.append(now)
        self.crash_times = [t for t in self.crash_times if now - t <= self.rapid_window]
        recent = len(self.crash_times)
        rapid = recent >= self.max_rapid
        give_up = False
        if rapid:
            self.giveup_strikes += 1
            give_up = self.giveup_strikes >= self.max_giveup
            if not give_up:
                self.crash_times.clear()     # fresh window after a backoff
        return {"rapid_backoff": rapid, "give_up": give_up,
                "recent": recent, "strikes": self.giveup_strikes}


def _notify_owner_down(reason: str) -> None:
    """Best-effort owner alert when the watchdog gives up — sent from THIS
    standalone process with the stdlib only (urllib), so it works even if the
    FastAPI app that owns owner_notify is the very thing that won't start."""
    import urllib.parse
    import urllib.request

    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_USER_ID", "").strip()
    msg = ("🛑 J.A.R.V.I.S. WATCHDOG: the server keeps crashing on startup and I "
           f"have stopped restarting it. {reason} It needs manual attention, Sir.")
    log(msg)
    if not (token and chat_id):
        if DOTENV_ERROR:
            # Do NOT say the credentials are missing — we never got to look.
            log(f"   (Owner alert NOT sent: {DOTENV_ERROR}. The credentials may "
                f"be present in .env; this process could not read it. "
                f"Re-launch with the venv interpreter.)")
        else:
            log("   (No TELEGRAM_BOT_TOKEN / TELEGRAM_USER_ID in a .env that WAS "
                "read — owner alert not sent.)")
        return
    try:
        data = urllib.parse.urlencode({"chat_id": chat_id, "text": msg}).encode()
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{token}/sendMessage", data=data)
        urllib.request.urlopen(req, timeout=10).read()
        log("   Owner alerted via Telegram.")
    except Exception as e:  # noqa: BLE001 — alerting must never crash the watchdog
        log(f"   Owner alert failed to send: {e}")


# ════════════════════════════════════════════════════════════════════════════
# WP-4.5 — health probing (pure decision logic; no sockets, no processes)
# ════════════════════════════════════════════════════════════════════════════
PROBE_WARMUP_S = 30.0         # no probing until the child has been up this long
PROBE_INTERVAL_S = 5.0
PROBE_MAX_FAILURES = 3        # consecutive failures that trigger a restart
PROBE_LAG_LIMIT_MS = 2000.0   # strictly greater than this counts as a lag strike
PROBE_LAG_STRIKES = 2         # consecutive over-limit probes that trigger a restart
# Misses only count once /health has answered at least once. Until then the child
# is still booting, and is restarted only if it has not answered by this ceiling.
# 2026-12-21: Start 3 on desk-20261221-224514.log was still importing at 43 s and
# three misses from the 30 s mark killed it (watchdog.log:757-760).
PROBE_BOOT_CEILING_S = 120.0
ENSURE_OLLAMA_TIMEOUT_S = 40.0
# Limits `ollama serve` is started with: one 4-bit model, 4096 context, quantised
# KV cache — sized so it stays inside the RX 7600's 8 GB and never spills into
# system RAM. Mirrors $OllamaEnv in tools/ensure_ollama.ps1 (test_watchdog_policy
# fails if they drift). A value already in the environment wins.
OLLAMA_ENV = {
    "OLLAMA_KEEP_ALIVE": "2m",
    "OLLAMA_MAX_LOADED_MODELS": "1",
    "OLLAMA_NUM_PARALLEL": "1",
    "OLLAMA_CONTEXT_LENGTH": "4096",
    "OLLAMA_FLASH_ATTENTION": "1",
    "OLLAMA_KV_CACHE_TYPE": "q8_0",
}
CREATE_NO_WINDOW = 0x08000000   # subprocess.CREATE_NO_WINDOW; literal so it imports anywhere


def ollama_env(base=None) -> dict:
    """The environment for the ensure_ollama child: `base` plus OLLAMA_ENV defaults."""
    env = dict(os.environ if base is None else base)
    for key, value in OLLAMA_ENV.items():
        if not str(env.get(key, "")).strip():
            env[key] = value
    return env


class HealthDecider:
    """Probe-result sequence -> action. Pure: callers pass results in.

    due(uptime)                          -> True once warm-up has passed
    observe(ok, loop_lag_ms, uptime=None) -> "ok" | "lag" | "fail" | "booting" | "restart"
    A missing / None / non-numeric loop_lag_ms is NOT a failure by itself.

    Before the first successful probe the child is BOOTING: a miss is not
    counted, and the only restart is the boot ceiling (no answer by
    `boot_ceiling_s` of uptime). After it, the 3-miss and lag rules apply
    exactly as before, and the ceiling never applies again.
    """

    def __init__(self, warmup_s: float = PROBE_WARMUP_S,
                 max_failures: int = PROBE_MAX_FAILURES,
                 lag_limit_ms: float = PROBE_LAG_LIMIT_MS,
                 boot_ceiling_s: float = PROBE_BOOT_CEILING_S):
        self.warmup_s = warmup_s
        self.max_failures = max_failures
        self.lag_limit_ms = lag_limit_ms
        self.boot_ceiling_s = boot_ceiling_s
        self.ready = False
        self.failures = 0
        self.reason = ""
        self.lag_strikes = 0
        self.lag_strikes_needed = PROBE_LAG_STRIKES

    def due(self, uptime: float) -> bool:
        return uptime >= self.warmup_s

    def reset(self) -> None:
        self.failures = 0
        self.reason = ""

    def observe(self, ok: bool, loop_lag_ms=None, uptime=None) -> str:
        if ok:
            self.ready = True
            lag = None
            if isinstance(loop_lag_ms, (int, float)) and not isinstance(loop_lag_ms, bool):
                lag = float(loop_lag_ms)
            self.failures = 0
            if lag is not None and lag > self.lag_limit_ms:
                # One reading over the limit is a spike, not a wedge: a model
                # load or the first face scan's import can stall the loop for a
                # couple of seconds on this CPU-only box, and killing the server
                # in the middle of a login is worse than the stall. A wedged loop
                # is still over the limit one probe (5 s) later.
                self.lag_strikes += 1
                if self.lag_strikes >= self.lag_strikes_needed:
                    self.reason = (f"event-loop lag {lag:.0f}ms > {self.lag_limit_ms:.0f}ms "
                                   f"on {self.lag_strikes} consecutive probes")
                    self.lag_strikes = 0
                    return "restart"
                return "lag"
            self.lag_strikes = 0
            return "ok"
        self.lag_strikes = 0
        if not self.ready:
            # Still booting: not a miss. Only a boot that never answers is killed.
            if isinstance(uptime, (int, float)) and uptime >= self.boot_ceiling_s:
                self.reason = (f"no /health answer within {self.boot_ceiling_s:.0f}s of launch "
                               f"- the boot never finished")
                return "restart"
            return "booting"
        self.failures += 1
        if self.failures >= self.max_failures:
            self.reason = f"{self.failures} consecutive /health probe failures"
            return "restart"
        return "fail"


def probe_health(url: str, timeout: float = 3.0):
    """Blocking GET of the server /health -> (ok, loop_lag_ms|None, reason).
    `reason` is "" for a good answer and says what went wrong for a miss: run 170819
    ended in three misses and nothing could say whether the server was gone, slow or
    answering with an error. Never raises."""
    import urllib.error
    import urllib.request
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            if r.status != 200:
                return False, None, f"HTTP {r.status}"
            try:
                data = json.loads(r.read().decode("utf-8", "replace"))
            except Exception:
                return True, None, ""
            lag = data.get("loop_lag_ms") if isinstance(data, dict) else None
            return True, lag, ""
    except urllib.error.HTTPError as e:
        return False, None, f"HTTP {e.code} {e.reason}"
    except Exception as e:  # noqa: BLE001
        cause = getattr(e, "reason", None) or e      # URLError wraps a failed connect
        if isinstance(cause, TimeoutError) and getattr(cause, "winerror", None) is None:
            what = "connection not accepted, " if cause is not e else ""
            return False, None, f"{what}no answer within {timeout:.1f} s"
        return False, None, f"{type(cause).__name__}: {cause}"


def run_ensure_ollama(runner=None, script_path: str | None = None,
                      timeout: float = ENSURE_OLLAMA_TIMEOUT_S) -> bool:
    """Best-effort tools/ensure_ollama.ps1 before a spawn. Bounded; failure is
    logged and NEVER blocks the spawn. Returns True when it ran cleanly."""
    runner = runner or subprocess.run
    path = script_path or os.path.join(os.path.dirname(HERE), "tools", "ensure_ollama.ps1")
    try:
        if script_path is None and not os.path.isfile(path):
            log(f"ensure_ollama: {path} not found — skipping.")
            return False
        # Headless end to end: no console for powershell (CREATE_NO_WINDOW), and
        # the script starts `ollama serve` with -WindowStyle Hidden.
        r = runner(["powershell", "-NoProfile", "-WindowStyle", "Hidden",
                    "-ExecutionPolicy", "Bypass", "-File", path],
                   timeout=timeout, capture_output=True, env=ollama_env(),
                   creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0)
        code = getattr(r, "returncode", 0)
        if code != 0:
            log(f"ensure_ollama exited {code} — continuing to spawn anyway.")
            return False
        return True
    except Exception as e:  # noqa: BLE001 — must never block the spawn
        log(f"ensure_ollama failed ({type(e).__name__}: {e}) — continuing to spawn anyway.")
        return False


def parse_args(argv=None, env=None) -> dict:
    """--with-ollama or JARVIS_ENSURE_OLLAMA=1 opts in to ensure_ollama.ps1.
    Default is OFF: on a 16 GB box an unconditional Ollama start costs gigabytes
    of RAM while the reasoning path runs on cloud models."""
    argv = list(sys.argv[1:] if argv is None else argv)
    env = os.environ if env is None else env
    flag = str(env.get("JARVIS_ENSURE_OLLAMA", "")).strip().lower()
    return {"with_hud": "--with-hud" in argv,
            "with_ollama": "--with-ollama" in argv or flag in ("1", "true", "yes", "on")}


def _hud_command() -> list[str]:
    npm = "npm.cmd" if os.name == "nt" else "npm"
    return [npm, "run", "electron:dev"]


def _hud_cwd() -> str:
    return os.path.join(os.path.dirname(HERE), "jarvis-frontend")


def _notify_owner_restart(reason: str) -> None:
    """Best-effort Telegram note that the server was force-restarted (stdlib only)."""
    import urllib.parse
    import urllib.request
    msg = f"J.A.R.V.I.S. WATCHDOG: the server stopped answering ({reason}); restarting it, Sir."
    log(msg)
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_USER_ID", "").strip()
    if not (token and chat_id):
        return
    try:
        data = urllib.parse.urlencode({"chat_id": chat_id, "text": msg}).encode()
        urllib.request.urlopen(urllib.request.Request(
            f"https://api.telegram.org/bot{token}/sendMessage", data=data), timeout=10).read()
    except Exception as e:  # noqa: BLE001
        log(f"   Restart notice failed to send: {e}")


def _terminate_child(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            proc.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            proc.terminate()
        proc.wait(timeout=10)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def main(argv=None) -> None:
    opts = parse_args(argv)
    log("=" * 70)
    log("J.A.R.V.I.S. WATCHDOG ONLINE — the server is now unkillable.")
    if DOTENV_ERROR:
        # Loud, at boot, before anything depends on it (F-03).
        log(f"⚠️  CONFIG NOT LOADED — {DOTENV_ERROR}.")
        log("⚠️  Every setting in .env reads as absent, including the Telegram "
            "credentials this watchdog needs to tell you it gave up.")
        log("⚠️  Re-launch with: venv\\Scripts\\python.exe watchdog.py")
    if _TOKEN_AUTOGEN:
        log(f"🔑 No WATCHDOG_TOKEN set — generated session token: {TOKEN}")
        log("   (Set WATCHDOG_TOKEN in .env for a stable token across restarts.)")
    log(f"Server command: {' '.join(_server_command())}")
    log("=" * 70)

    _start_control_server()

    # Ctrl+C / SIGTERM → graceful stop of the whole supervisor.
    def _on_signal(signum, frame):
        log(f"Received signal {signum} — shutting down watchdog.")
        _shutdown_event.set()
    try:
        signal.signal(signal.SIGINT, _on_signal)
        signal.signal(signal.SIGTERM, _on_signal)
        # SIGBREAK is Ctrl+Break, and on Windows it is a normal way to stop a
        # console program. Without this the supervisor died on the default
        # handler and left the uvicorn child RUNNING and unsupervised - a
        # half-stopped system that looks stopped from the console it was stopped
        # from. Same handler, because there is only one right answer to "stop".
        if hasattr(signal, "SIGBREAK"):
            signal.signal(signal.SIGBREAK, _on_signal)
    except Exception:
        pass

    # On Windows, a new process group lets us deliver CTRL_BREAK to the child only.
    creationflags = 0
    if os.name == "nt":
        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP

    policy = RespawnPolicy(MAX_RAPID_FAILS, RAPID_WINDOW, MAX_GIVEUP_CYCLES)
    restart_count = 0
    gave_up = False
    # A wildcard bind address is not a destination: probe loopback instead.
    _probe_host = "127.0.0.1" if HOST in ("0.0.0.0", "::", "") else HOST
    health_url = f"http://{_probe_host}:{PORT}/health"
    hud = {"proc": None, "off": False, "start": 0.0,
           "policy": RespawnPolicy(MAX_RAPID_FAILS, RAPID_WINDOW, MAX_GIVEUP_CYCLES)}

    def _supervise_hud() -> None:
        """--with-hud only: same RespawnPolicy, one tick at a time."""
        if hud["off"]:
            return
        p = hud["proc"]
        if p is not None and p.poll() is None:
            return
        if p is not None:
            d = hud["policy"].record_death(time.time() - hud["start"], time.time())
            log(f"HUD exited with code {p.returncode}.")
            if d["give_up"]:
                log("HUD keeps crashing - no more HUD restarts.")
                hud["off"] = True
                return
        try:
            hud["proc"] = subprocess.Popen(_hud_command(), cwd=_hud_cwd(),
                                           creationflags=creationflags)
            hud["start"] = time.time()
            log("HUD launched.")
        except Exception as e:
            hud["proc"] = None
            hud["off"] = True
            log(f"Failed to launch HUD: {e}. HUD supervision disabled.")

    while not _shutdown_event.is_set() and not gave_up:
        if opts["with_ollama"]:
            run_ensure_ollama()
        log(f"Launching FastAPI server (start #{restart_count + 1})…")
        try:
            proc = subprocess.Popen(
                _server_command(),
                cwd=HERE,
                creationflags=creationflags,
            )
        except Exception as e:
            log(f"❌ Failed to launch server: {e}. Retrying in 5s.")
            if _shutdown_event.wait(5):
                break
            continue
        child_start = time.time()
        decider = HealthDecider()
        next_probe = child_start + PROBE_WARMUP_S

        # Block until the child exits OR a shutdown is requested.
        while True:
            if _shutdown_event.is_set():
                log("Shutdown requested — terminating the server child.")
                _terminate_child(proc)
                if opts["with_hud"] and hud["proc"] is not None:
                    _terminate_child(hud["proc"])
                break
            if opts["with_hud"]:
                _supervise_hud()
            ret = proc.poll()
            if ret is None and time.time() >= next_probe and decider.due(time.time() - child_start):
                next_probe = time.time() + PROBE_INTERVAL_S
                ok, lag, why = probe_health(health_url)
                verdict = decider.observe(ok, lag, uptime=time.time() - child_start)
                if not ok:
                    count = (f"miss {decider.failures}/{decider.max_failures}" if decider.ready
                             else "still booting, not counted")
                    log(f"🩺 /health probe failed ({count}, up {time.time() - child_start:.0f}s): {why}")
                if verdict == "restart":
                    last = f"; the last one: {why}" if why else ""
                    log(f"🩺 Server unhealthy ({decider.reason}{last}) — terminating for respawn.")
                    _notify_owner_restart(decider.reason)
                    _terminate_child(proc)
                    ret = proc.poll()
                    if ret is None:
                        ret = -1
            if ret is not None:
                # Child died on its own.
                if _shutdown_event.is_set():
                    break
                uptime = time.time() - child_start
                log(f"💥 Server process exited with code {ret} after {uptime:.0f}s. Restarting…")
                restart_count += 1
                d = policy.record_death(uptime, time.time())
                if d["give_up"]:
                    # Permanently broken: too many rapid-crash cycles, no healthy
                    # run in between. Stop respawning and alert the owner.
                    log(f"🛑 Gave up after {d['strikes']} rapid-crash cycles — "
                        f"the server cannot start. No more restarts.")
                    _notify_owner_down(
                        f"{d['strikes']} rapid-crash cycles "
                        f"({MAX_RAPID_FAILS}+ crashes / {RAPID_WINDOW}s each), last exit code {ret}.")
                    gave_up = True
                    break
                if d["rapid_backoff"]:
                    # Flapping: back off hard so we don't spin the CPU restarting a
                    # server that can't start.
                    log(f"⚠️  {d['recent']} crashes within {RAPID_WINDOW}s "
                        f"(give-up strike {d['strikes']}/{MAX_GIVEUP_CYCLES}) — "
                        f"likely a startup fault. Backing off 30s before retry.")
                    if _shutdown_event.wait(30):
                        return
                else:
                    time.sleep(2)  # brief breather before respawn
                break
            time.sleep(1)

    log("Watchdog stopped. J.A.R.V.I.S. is offline.")


if __name__ == "__main__":
    main()
