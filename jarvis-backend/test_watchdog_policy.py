r"""
test_watchdog_policy.py — G5.7 watchdog give-up logic (no processes)

Run: venv\Scripts\python.exe test_watchdog_policy.py

The watchdog used to respawn a permanently-broken server forever (backing off
30s each rapid-crash cycle, but never stopping). RespawnPolicy adds a give-up:
after MAX_GIVEUP_CYCLES rapid-crash cycles with no healthy run in between it
signals give_up so the loop stops and alerts the owner. A run that survived the
rapid window resets the strike count (transient crash, not a startup fault).
Pure decision logic — no subprocess, no server.
"""

import modules.utf8_stdout  # noqa: F401

import inspect
import re
import sys
import io
import os
import shutil
import tempfile
from contextlib import redirect_stdout

import watchdog
from watchdog import RespawnPolicy

_passed = 0
_failed = 0


def check(cond, label):
    global _passed, _failed
    if cond:
        _passed += 1
    else:
        _failed += 1
        print(f"  FAIL: {label}")


def test_first_rapid_cycle_backs_off_not_give_up():
    p = RespawnPolicy(max_rapid=3, rapid_window=60, max_giveup=3)
    now = 0.0
    r = None
    for _ in range(3):                 # 3 rapid crashes = 1 backoff cycle
        now += 1.0
        r = p.record_death(uptime=1.0, now=now)
    check(r["rapid_backoff"] and not r["give_up"], "first rapid cycle backs off, no give-up")
    check(r["strikes"] == 1, "first cycle records strike 1")


def test_gives_up_after_max_cycles():
    p = RespawnPolicy(max_rapid=3, rapid_window=60, max_giveup=2)
    now = 0.0
    results = []
    for _ in range(6):                 # two full rapid cycles of 3 crashes
        now += 1.0
        results.append(p.record_death(uptime=1.0, now=now))
    give_ups = [i for i, r in enumerate(results) if r["give_up"]]
    check(give_ups == [5], f"give_up fires on the 6th crash (2nd cycle), got {give_ups}")
    check(results[2]["rapid_backoff"] and not results[2]["give_up"],
          "the 1st cycle (crash #3) backs off without giving up")


def test_healthy_run_resets_strikes():
    p = RespawnPolicy(max_rapid=2, rapid_window=60, max_giveup=3)
    now = 0.0
    now += 1.0; p.record_death(uptime=1.0, now=now)
    now += 1.0; r = p.record_death(uptime=1.0, now=now)     # strike 1
    check(r["strikes"] == 1 and r["rapid_backoff"], "one rapid cycle -> strike 1")
    now += 200.0
    r2 = p.record_death(uptime=61.0, now=now)               # healthy run (>= window)
    check(p.giveup_strikes == 0, "a healthy run resets the give-up strike count")
    check(not r2["give_up"], "a healthy-then-crash never gives up")


def test_spaced_crashes_never_give_up():
    p = RespawnPolicy(max_rapid=3, rapid_window=10, max_giveup=2)
    now = 0.0
    ok = True
    for _ in range(20):
        now += 20.0                     # 20s apart, window 10s -> never rapid
        r = p.record_death(uptime=5.0, now=now)
        ok = ok and not r["give_up"] and not r["rapid_backoff"]
    check(ok, "crashes spaced beyond the window never flag rapid/give-up")


def test_notify_owner_down_unconfigured_is_safe():
    """The alert must not raise or hit the network when Telegram is unconfigured.

    `watchdog.LOG_PATH` is redirected to a temp file for the duration: this test
    used to append real "the server keeps crashing" lines to the live
    jarvis-backend/watchdog.log, which then reads as a genuine production
    incident when someone opens the log. Asserting on the temp file turns that
    leak into coverage of what the alert actually writes.
    """
    saved = {k: os.environ.pop(k, None) for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_USER_ID")}
    tmpdir = tempfile.mkdtemp(prefix="jarvis_watchdog_test_")
    real_log = watchdog.LOG_PATH
    real_before = os.path.getmtime(real_log) if os.path.exists(real_log) else None
    watchdog.LOG_PATH = os.path.join(tmpdir, "watchdog.log")
    buf = io.StringIO()
    try:
        with redirect_stdout(buf):       # log() also prints; keep it out of the report
            watchdog._notify_owner_down("test reason")   # must not raise, no network
        check(True, "give-up alert with no Telegram config does not raise")

        written = ""
        if os.path.exists(watchdog.LOG_PATH):
            with open(watchdog.LOG_PATH, encoding="utf-8") as f:
                written = f.read()
        check("stopped restarting it" in written, "give-up reason is logged")
        check("test reason" in written, "the caller's reason is included")
        check("owner alert not sent" in written,
              "logs that no alert went out, so silence isn't mistaken for delivery")
        check("stopped restarting it" in buf.getvalue(),
              "the alert also reaches stdout for a console-attached operator")

        real_after = os.path.getmtime(real_log) if os.path.exists(real_log) else None
        check(real_after == real_before,
              "the LIVE watchdog.log is untouched (no test lines in production logs)")
    except Exception as e:  # noqa: BLE001
        check(False, f"unconfigured alert raised: {e}")
    finally:
        watchdog.LOG_PATH = real_log
        shutil.rmtree(tmpdir, ignore_errors=True)
        for k, v in saved.items():
            if v is not None:
                os.environ[k] = v


# ── F-03: a watchdog must not run blind about its own config ─────────────────
# On 2026-08-08 the watchdog was launched under an interpreter without
# python-dotenv. `except Exception: pass` swallowed it, so it ran with NO
# environment, then gave up on a crash loop and reported "No TELEGRAM_BOT_TOKEN
# / TELEGRAM_USER_ID — owner alert not sent" while .env contained both. The one
# signal that says the server is unrecoverable failed silently and blamed the
# wrong thing — the most misleading shape a failure can take.

import ast as _ast
import pathlib as _pathlib

_WD_SRC = (_pathlib.Path(__file__).resolve().parent / "watchdog.py").read_text(
    encoding="utf-8", errors="replace")


def test_a_missing_dotenv_is_not_silently_swallowed():
    tree = _ast.parse(_WD_SRC)
    bare_pass_on_dotenv = False
    for node in _ast.walk(tree):
        if not isinstance(node, _ast.Try):
            continue
        if "load_dotenv" not in _ast.dump(node):
            continue
        for handler in node.handlers:
            body = handler.body
            if len(body) == 1 and isinstance(body[0], _ast.Pass):
                bare_pass_on_dotenv = True
    check(not bare_pass_on_dotenv,
          "the dotenv import is no longer swallowed by a bare `except: pass`")
    check("DOTENV_ERROR" in _WD_SRC,
          "the failure is REMEMBERED, so later code can say which thing went wrong")


def test_the_boot_banner_says_config_was_not_loaded():
    check("CONFIG NOT LOADED" in _WD_SRC,
          "a config failure is announced loudly at boot, before anything depends on it")


def test_the_owner_alert_does_not_blame_a_token_it_never_looked_for():
    # The specific lie from 2026-08-08: reporting the credentials as missing
    # when the process never managed to read the file that holds them.
    check("The credentials may" in _WD_SRC and "could not read it" in _WD_SRC,
          "when .env was unreadable the alert says so, instead of calling the token missing")
    check("in a .env that WAS" in _WD_SRC,
          "and the genuinely-absent case is worded distinctly from the unreadable one")

# ── WP-4.5 self-healing ─────────────────────────────────────────────────────
def _drive(decider, seq, uptime=60.0):
    """Feed (ok, lag) probes through the decider exactly as main() would."""
    out = []
    for ok, lag in seq:
        out.append(decider.observe(ok, lag) if decider.due(uptime) else "skipped")
    return out


def test_no_probe_during_warmup():
    d = watchdog.HealthDecider()
    check(not d.due(0.0) and not d.due(29.9), "no probing during the 30s warm-up")
    check(d.due(30.0), "probing starts once the child has been up 30s")
    check(_drive(d, [(False, None)] * 5, uptime=10.0) == ["skipped"] * 5,
          "warm-up failures are never observed")
    check(d.failures == 0, "warm-up leaves the failure counter at zero")


def test_two_failures_then_success_resets():
    d = watchdog.HealthDecider()
    # Intentional, 2026-12-21: misses only count once /health has answered.
    check(d.observe(True, 5.0) == "ok", "the server answered once - it is up")
    r = _drive(d, [(False, None), (False, None), (True, 5.0)])
    check(r == ["fail", "fail", "ok"], f"2 failures then success -> no restart ({r})")
    check(d.failures == 0, "success resets the counter")
    r = _drive(d, [(False, None), (False, None)])
    check(r == ["fail", "fail"], "the counter restarted from zero after the reset")


def test_three_consecutive_failures_restart():
    d = watchdog.HealthDecider()
    # Intentional, 2026-12-21: misses only count once /health has answered.
    check(d.observe(True, 5.0) == "ok", "the server answered once - it is up")
    r = _drive(d, [(False, None)] * 3)
    check(r == ["fail", "fail", "restart"], f"3rd consecutive failure restarts ({r})")
    check("3" in d.reason, "the reason names the failure count")


def test_loop_lag_threshold():
    d = watchdog.HealthDecider()
    # One over-limit reading is a spike (a model load, the first face scan's
    # import); a wedged loop is still over the limit on the next probe.
    check(d.observe(True, 2001) == "lag", "one loop_lag_ms 2001 reading -> a strike, not a restart")
    check(d.observe(True, 2001) == "restart", "second consecutive 2001 reading -> restart")
    check("lag" in d.reason, "lag restart carries a lag reason")
    d = watchdog.HealthDecider()
    r = [d.observe(True, 5000), d.observe(True, 10), d.observe(True, 5000)]
    check(r == ["lag", "ok", "lag"], f"a healthy probe between spikes resets the strike ({r})")
    d = watchdog.HealthDecider()
    r = [d.observe(True, 5000), d.observe(False, None), d.observe(True, 5000)]
    check(r == ["lag", "fail", "lag"], f"a failed probe between spikes resets the strike too ({r})")
    src = open(watchdog.__file__, encoding="utf-8").read()
    check('"0.0.0.0"' in src and "_probe_host" in src,
          "a wildcard bind address is probed on loopback")
    d = watchdog.HealthDecider()
    check(d.observe(True, 2000) == "ok", "loop_lag_ms 2000 -> not a restart")
    check(d.observe(True, 2000.0) == "ok", "float 2000.0 -> not a restart")


# ── boot grace + ceiling (2026-12-21) ────────────────────────────────────────
# Start 3 on desk-20261221-224514.log was still importing at 43 s: probing
# starts at 30 s and three misses killed it 15 s later (watchdog.log:757-760).
# A boot is now given until its first /health answer, up to a hard ceiling.

def test_a_slow_boot_is_not_killed_before_its_first_answer():
    d = watchdog.HealthDecider()
    r = [d.observe(False, None, uptime=u) for u in range(30, 120, 5)]
    check(r == ["booting"] * len(r),
          f"30-115 s of misses before the first answer -> never a kill ({set(r)})")
    check(d.failures == 0, "booting misses are not counted toward the 3-miss rule")
    check(d.observe(True, 5.0, uptime=118.0) == "ok", "the late boot is then simply up")


def test_a_wedged_boot_is_killed_at_the_ceiling():
    d = watchdog.HealthDecider()
    check(watchdog.PROBE_BOOT_CEILING_S == 120.0, "the boot ceiling is 120 s")
    check(d.observe(False, None, uptime=119.9) == "booting", "119.9 s with no answer -> still booting")
    check(d.observe(False, None, uptime=120.0) == "restart", "120 s with no answer -> restart")
    check("120" in d.reason and "boot" in d.reason, f"the reason says the boot never finished: {d.reason!r}")


def test_after_the_first_answer_three_misses_kill_exactly_as_before():
    d = watchdog.HealthDecider()
    check(d.observe(True, 5.0, uptime=35.0) == "ok", "first answer at 35 s")
    r = [d.observe(False, None, uptime=u) for u in (40.0, 45.0, 50.0)]
    check(r == ["fail", "fail", "restart"], f"then the 3-miss rule is unchanged ({r})")
    check("3 consecutive /health probe failures" in d.reason, "with the same reason as before")
    d = watchdog.HealthDecider()
    d.observe(True, 5.0, uptime=35.0)
    r = [d.observe(False, None, uptime=u) for u in (500.0, 505.0)]
    check(r == ["fail", "fail"], f"the boot ceiling never applies to a server that was up ({r})")
    d = watchdog.HealthDecider()
    d.observe(True, 5.0, uptime=35.0)
    r = [d.observe(True, 5000, uptime=40.0), d.observe(True, 5000, uptime=45.0)]
    check(r == ["lag", "restart"], f"and the lag rule is unchanged ({r})")


def test_the_watchdog_loop_passes_the_uptime():
    src = open(watchdog.__file__, encoding="utf-8").read()
    check("decider.observe(ok, lag, uptime=" in src, "main() gives the decider the child's uptime")


def test_missing_lag_is_not_a_failure():
    d = watchdog.HealthDecider()
    check(d.observe(True, None) == "ok", "None loop_lag_ms is not a failure")
    check(d.observe(True) == "ok", "absent loop_lag_ms is not a failure")
    check(d.observe(True, "n/a") == "ok", "non-numeric loop_lag_ms is not a failure")
    check(d.failures == 0, "no failure counted for missing lag")


def test_restart_goes_through_respawn_policy():
    p = RespawnPolicy(max_rapid=2, rapid_window=60, max_giveup=2)
    d = watchdog.HealthDecider()
    now = 0.0
    results = []
    alerts = []
    for _ in range(4):                 # 4 health-forced restarts in quick succession
        d.observe(True, 5000)          # first over-limit probe: a strike
        if d.observe(True, 5000) == "restart":   # second consecutive: restart
            now += 1.0
            r = p.record_death(uptime=35.0, now=now)
            results.append(r)
            if r["give_up"]:
                alerts.append(1)
    check(results[1]["rapid_backoff"] and not results[1]["give_up"],
          "health restarts hit the same rapid-backoff as crashes")
    check([r["give_up"] for r in results] == [False, False, False, True],
          "give-up still gives up under health-driven restarts")
    check(len(alerts) == 1, "and alerts exactly once")


def test_ensure_ollama_before_spawn_and_nonblocking():
    calls = []

    class _R:
        returncode = 0

    def ok_runner(cmd, **kw):
        calls.append((cmd, kw))
        return _R()

    buf = io.StringIO()
    with redirect_stdout(buf):
        r1 = watchdog.run_ensure_ollama(runner=ok_runner, script_path="x/ensure_ollama.ps1")
    check(r1 is True and len(calls) == 1, "ensure_ollama runner invoked")
    check("ensure_ollama.ps1" in calls[0][0][-1], "it targets tools/ensure_ollama.ps1")
    check(calls[0][1].get("timeout"), "its run is time-bounded")

    def boom(cmd, **kw):
        raise OSError("no powershell")

    def bad(cmd, **kw):
        class _B:
            returncode = 1
        return _B()

    with redirect_stdout(buf):
        check(watchdog.run_ensure_ollama(runner=boom, script_path="x.ps1") is False,
              "a raising ensure_ollama returns False instead of raising")
        check(watchdog.run_ensure_ollama(runner=bad, script_path="x.ps1") is False,
              "a non-zero ensure_ollama returns False instead of raising")
    main_src = inspect.getsource(watchdog.main)
    check(main_src.index("run_ensure_ollama()") < main_src.rindex("subprocess.Popen("),
          "main() runs ensure_ollama before each spawn")
    check(re.search(r'if opts\["with_ollama"\]:\s*\n\s*run_ensure_ollama\(\)', main_src),
          "main() runs ensure_ollama ONLY when opted in")


def test_ollama_is_started_headless_and_inside_the_vram_budget():
    calls = []

    class _R:
        returncode = 0

    buf = io.StringIO()
    with redirect_stdout(buf):
        watchdog.run_ensure_ollama(runner=lambda cmd, **kw: calls.append((cmd, kw)) or _R(),
                                   script_path="x/ensure_ollama.ps1")
    cmd, kw = calls[0]
    check("-WindowStyle" in cmd and cmd[cmd.index("-WindowStyle") + 1] == "Hidden",
          "powershell is asked for a hidden window")
    check(kw.get("creationflags") == (watchdog.CREATE_NO_WINDOW if os.name == "nt" else 0),
          "the child is created with CREATE_NO_WINDOW on Windows")
    check(watchdog.CREATE_NO_WINDOW == 0x08000000, "CREATE_NO_WINDOW is the Win32 value")
    env = kw.get("env") or {}
    check(all(env.get(k) for k in watchdog.OLLAMA_ENV), "every OLLAMA_* limit reaches the child")

    want = {"OLLAMA_KEEP_ALIVE": "2m", "OLLAMA_MAX_LOADED_MODELS": "1",
            "OLLAMA_NUM_PARALLEL": "1", "OLLAMA_CONTEXT_LENGTH": "4096",
            "OLLAMA_FLASH_ATTENTION": "1", "OLLAMA_KV_CACHE_TYPE": "q8_0"}
    check(watchdog.OLLAMA_ENV == want, "the limits are the six agreed values")
    check(watchdog.ollama_env({}) == want, "an empty environment gets all six defaults")
    check(watchdog.ollama_env({"OLLAMA_KEEP_ALIVE": "10m"})["OLLAMA_KEEP_ALIVE"] == "10m",
          "a value already set by the user wins")
    check(watchdog.ollama_env({"PATH": "p"})["PATH"] == "p", "the rest of the environment is kept")

    ps1 = open(os.path.join(os.path.dirname(os.path.abspath(watchdog.__file__)), "..",
                            "tools", "ensure_ollama.ps1"), encoding="utf-8").read()
    block = ps1[ps1.index("$OllamaEnv = [ordered]@{"):]
    block = block[:block.index("}")]
    in_ps1 = dict(re.findall(r"(OLLAMA_\w+)\s*=\s*'([^']*)'", block))
    check(in_ps1 == watchdog.OLLAMA_ENV,
          f"ensure_ollama.ps1 and watchdog.OLLAMA_ENV carry the same table, ps1 has {in_ps1}")
    check(re.search(r"Start-Process -FilePath \$exe -ArgumentList 'serve' -WindowStyle Hidden", ps1),
          "the script starts `ollama serve` with a hidden window")
    starts = [ln for ln in ps1.splitlines() if ln.lstrip().startswith("Start-Process")]
    check(len(starts) == 1 and "ollama app" not in starts[0],
          "that is the only process it starts — never the tray app")


def test_with_hud_flag():
    check(watchdog.parse_args([], env={})["with_hud"] is False, "--with-hud is off by default")
    check(watchdog.parse_args(["--with-hud"], env={})["with_hud"] is True, "--with-hud parses")


def test_with_ollama_is_opt_in():
    check(watchdog.parse_args([], env={})["with_ollama"] is False,
          "Ollama is NOT ensured by default")
    check(watchdog.parse_args(["--with-ollama"], env={})["with_ollama"] is True,
          "--with-ollama opts in")
    check(watchdog.parse_args([], env={"JARVIS_ENSURE_OLLAMA": "1"})["with_ollama"] is True,
          "JARVIS_ENSURE_OLLAMA=1 opts in")
    check(watchdog.parse_args([], env={"JARVIS_ENSURE_OLLAMA": "0"})["with_ollama"] is False,
          "JARVIS_ENSURE_OLLAMA=0 stays off")
    check(watchdog.parse_args(["--with-hud"], env={})["with_ollama"] is False,
          "--with-hud alone does not start Ollama")


def test_health_route_source_pins():
    src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "main.py"),
               encoding="utf-8").read()
    i = src.index("def health():")
    j = src.index("@app.", i)
    body = src[i:j]
    for key in ("status", "hud", "loop_lag_ms", "daemons", "voice_state", "bus", "commit"):
        check(f'"{key}"' in body, f"/health still/now carries {key!r}")
    check("subprocess" not in body and "git " not in body and "_sp." not in body,
          "no subprocess/git call inside the /health handler body")
    check("_COMMIT_CACHE" in body, "the commit is read from a startup-resolved cache")
    check("try:" in body and "except Exception" in body, "new fields degrade, not raise")



TESTS = [test_first_rapid_cycle_backs_off_not_give_up, test_gives_up_after_max_cycles,
         test_healthy_run_resets_strikes, test_spaced_crashes_never_give_up,
         test_notify_owner_down_unconfigured_is_safe,
         test_a_missing_dotenv_is_not_silently_swallowed,
         test_the_boot_banner_says_config_was_not_loaded,
         test_the_owner_alert_does_not_blame_a_token_it_never_looked_for,
         test_no_probe_during_warmup, test_two_failures_then_success_resets,
         test_three_consecutive_failures_restart, test_loop_lag_threshold,
         test_a_slow_boot_is_not_killed_before_its_first_answer,
         test_a_wedged_boot_is_killed_at_the_ceiling,
         test_after_the_first_answer_three_misses_kill_exactly_as_before,
         test_the_watchdog_loop_passes_the_uptime,
         test_missing_lag_is_not_a_failure, test_restart_goes_through_respawn_policy,
         test_ensure_ollama_before_spawn_and_nonblocking, test_with_hud_flag, test_with_ollama_is_opt_in,
         test_ollama_is_started_headless_and_inside_the_vram_budget,
         test_health_route_source_pins]


def main():
    print("=" * 60)
    print("watchdog RespawnPolicy harness")
    print("=" * 60)
    for t in TESTS:
        try:
            t()
        except Exception as e:  # noqa: BLE001 - one FAILED check, never a crash
            import traceback
            check(False, f"{t.__name__} raised {type(e).__name__}: {e}")
            traceback.print_exc(file=sys.stdout)
    print("-" * 60)
    print(f"{_passed} passed, {_failed} failed")
    return 0 if _failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
