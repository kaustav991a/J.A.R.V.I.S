import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_hud_daemon_log.py - SYSTEM_LOG gets a line when a daemon CHANGES state, once.

WHY THIS EXISTS
---------------
WP-4.8 run 004205, 2026-12-25, Kaustav's screen recording: SYSTEM_LOG typed
"DAEMON SCREEN_CONTEXT RUNNING", then "DAEMON AMBIENT_VISION RUNNING", then the
first one again, for the whole session. Each sensor daemon beats every 2 s
(contracts.SensorDaemon.BEAT_EVERY_S), hudStore.js pushed a log line for every
beat, and App.jsx retypes the panel for every new line. Nothing had happened,
and a line that did mean something was typed over within 2 s.

The beat has to stay: the gauges read fps and state from it. So the reducer
keeps every beat in `daemons` and logs only a state that differs from the last.

Run 170819, the same day: his spoken lines came out twice, "<line> // <line>". Every
producer of a spoken line sends it as the message and its first 80 characters as the
title, because the contract wants a title, and the log joined the two.

This runs the real src/hudStore.js under Node, on frames built from the real
DaemonHealth contract. No browser, no socket, no network, no .env.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

_TMP = tempfile.TemporaryDirectory(prefix="jarvis-hudlog-", ignore_cleanup_errors=True)
os.environ["JARVIS_LOG_DIR"] = _TMP.name
os.environ["JARVIS_LOG_JSONL"] = "false"

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from modules import config as _config  # noqa: E402

_config.Settings.model_config["env_file"] = None
_config.get_settings.cache_clear()

from modules.contracts import (AlertPayload, DaemonHealth, Ev, SensorDaemon, Source,  # noqa: E402
                               StimulusPayload, make_event)

FRONTEND = HERE.parent / "jarvis-frontend"
# Feeds each list of frames to a fresh store, and counts what App.jsx would type:
# it retypes the panel whenever the newest log line has a new id.
SCRIPT = """
import { readFileSync } from "node:fs";
import { initialState, reducer } from "./src/hudStore.js";
const out = {};
for (const [name, frames] of Object.entries(JSON.parse(readFileSync(0, "utf8")))) {
  let s = initialState(), lastId = 0;
  const typed = [], fps = [];
  let everyFrameLanded = true;
  frames.forEach((f, i) => {
    const next = reducer(s, f, 1000 + i);
    if (next === s) everyFrameLanded = false;
    s = next;
    const last = s.syslog[s.syslog.length - 1];
    if (last && last.id > lastId) { lastId = last.id; typed.push(last.text); }
    fps.push(s.daemons.screen_context ? s.daemons.screen_context.fps_actual : null);
  });
  const ids = s.syslog.map((l) => l.id);
  out[name] = { lines: s.syslog.map((l) => l.text), typed, fps, everyFrameLanded,
                alerts: s.alerts.map((a) => [a.title, a.message]),
                daemons: s.daemons, uniqueIds: new Set(ids).size === ids.length };
}
console.log(JSON.stringify(out));
"""

_checks = 0
_fails: list[str] = []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")


def beat(name, state="running", **kw):
    return make_event(Ev.SYS_DAEMON, Source.SYSTEM, DaemonHealth(name=name, state=state, **kw)).to_wire()


def alert(title):
    return make_event(Ev.SYS_ALERT, Source.SYSTEM, AlertPayload(level="info", title=title)).to_wire()


def spoken(text, ev=Ev.SYS_ALERT, level="info"):
    """As background_monitor._say, orchestrator._show and overwatch build it."""
    hud = AlertPayload(level=level, title=text[:80], message=text)
    p = hud if ev == Ev.SYS_ALERT else StimulusPayload(kind="reminder", say=text, hud=hud)
    return make_event(ev, Source.SYSTEM, p).to_wire()


def named(title, message, level="warn"):
    return make_event(Ev.SYS_ALERT, Source.SYSTEM,
                      AlertPayload(level=level, title=title, message=message)).to_wire()


def tool(ev, **p):
    return make_event(ev, Source.TOOL, p).to_wire()


def minute():
    """60 s of two healthy daemons: a beat every BEAT_EVERY_S, fps never quite the same."""
    frames = []
    for i in range(int(60 / SensorDaemon.BEAT_EVERY_S)):
        frames.append(beat("screen_context", fps_actual=round(1 + i / 10, 1), last_beat_age_s=0.1 * i))
        frames.append(beat("ambient_vision", fps_actual=0.2))
    return frames


def replay(groups):
    node = shutil.which("node")
    check(node is not None, "node is on PATH (the HUD is built with it)")
    if node is None:
        return None
    p = subprocess.run([node, "--input-type=module", "-e", SCRIPT], cwd=FRONTEND,
                       input=json.dumps(groups).encode("utf-8"), capture_output=True, timeout=60)
    check(p.returncode == 0, f"the real hudStore.js runs ({p.stderr.decode('utf-8', 'replace')[-300:]})")
    return json.loads(p.stdout) if p.returncode == 0 else None


def test_the_log():
    groups = {
        "idle_minute": minute(),
        "transitions": [beat("screen_context", s) for s in
                        ("starting", "running", "running", "degraded", "degraded", "running",
                         "failed", "failed", "stopped")],
        "same_state": [beat("screen_context", "degraded", error="TimeoutError: a", consecutive_errors=1),
                       beat("screen_context", "degraded", error="ValueError: b", consecutive_errors=2,
                            restarts=1, fps_actual=0.5)],
        "between_beats": minute()[:4] + [tool(Ev.TOOL_START, tool="open_app", call_id="c1")] + minute()
                         + [alert("Disk is almost full")] + minute(),
        "legacy": [{"ev": "sys.daemon", "p": {"daemon": "old", "status": "up"}}] * 3
                  + [{"ev": "sys.daemon", "p": {"daemon": "old", "status": "down"}}]
                  + [{"ev": "sys.daemon", "p": {"name": "bare"}}] * 3,
    }
    out = replay(groups)
    if out is None:
        return

    r = out["idle_minute"]
    check(r["typed"] == ["DAEMON SCREEN_CONTEXT RUNNING", "DAEMON AMBIENT_VISION RUNNING"],
          f"a quiet minute types one line per daemon, not one per beat ({len(r['typed'])} lines typed)")
    check(r["everyFrameLanded"] and r["fps"][-1] == round(1 + 29 / 10, 1),
          f"every beat still reaches the gauges (last fps {r['fps'][-1]})")
    check(sorted(r["daemons"]) == ["ambient_vision", "screen_context"], "both daemons are on the gauges")

    r = out["transitions"]
    want = [f"DAEMON SCREEN_CONTEXT {s}" for s in
            ("STARTING", "RUNNING", "DEGRADED", "RUNNING", "FAILED", "STOPPED")]
    check(r["typed"] == want and r["lines"] == want, f"each real change is one line, in order ({r['typed']})")

    r = out["same_state"]
    check(r["typed"] == ["DAEMON SCREEN_CONTEXT DEGRADED"],
          f"another error or restart count is not a state change ({r['typed']})")
    check(r["daemons"]["screen_context"]["error"] == "ValueError: b"
          and r["daemons"]["screen_context"]["restarts"] == 1, "...but the gauges have the newest one")

    r = out["between_beats"]
    check(r["typed"] == ["DAEMON SCREEN_CONTEXT RUNNING", "DAEMON AMBIENT_VISION RUNNING",
                         "TOOL OPEN_APP STARTED", "Disk is almost full"],
          f"a tool or alert line stays up instead of being typed over by a beat ({r['typed'][-4:]})")
    check(r["uniqueIds"], "log line ids stay unique (App.jsx keys on them)")

    r = out["legacy"]
    check(r["typed"] == ["DAEMON OLD UP", "DAEMON OLD DOWN", "DAEMON BARE UPDATE"],
          f"the older frame shapes follow the same rule ({r['typed']})")


SHORT = "Welcome back, Sir."
LONG = ("Sir, CPU at 97% has been critical for 60 seconds. The heaviest process is chrome.exe, "
        "and it has been for a while.")


def test_a_line_is_never_said_twice():
    out = replay({
        "short": [spoken(SHORT)],
        "short_stimulus": [spoken(SHORT, Ev.STIMULUS)],
        "long": [spoken(LONG)],
        "long_stimulus": [spoken(LONG, Ev.STIMULUS, "critical")],
        "case_and_space": [named("Microphone  lost ", "MICROPHONE lost")],
        "distinct": [named("Microphone lost", "The rear panel input stopped answering.")],
        "prefix": [named("Battery", "Battery at 10%, Sir.")],
        "title_only": [alert("Disk is almost full")],
        "message_only": [named("", "Only a message")],
    })
    if out is None:
        return
    for name, text in (("short", SHORT), ("short_stimulus", SHORT), ("long", LONG), ("long_stimulus", LONG)):
        check(out[name]["lines"] == [text], f"{name}: the line once and whole ({out[name]['lines']})")
        toast = " ".join(x for x in out[name]["alerts"][0] if x)
        check(toast == text, f"{name}: the toast says it once too ({toast!r})")
    check(out["case_and_space"]["lines"] == ["Microphone  lost"],
          f"case and spacing do not make two lines of one ({out['case_and_space']['lines']})")
    check(out["distinct"]["lines"] == ["Microphone lost // The rear panel input stopped answering."]
          and out["distinct"]["alerts"] == [["Microphone lost", "The rear panel input stopped answering."]],
          f"a title and a message that differ still join ({out['distinct']['lines']})")
    check(out["prefix"]["lines"] == ["Battery // Battery at 10%, Sir."],
          f"a short title that starts its message is a real title ({out['prefix']['lines']})")
    check(out["title_only"]["lines"] == ["Disk is almost full"], "a title alone is a line")
    check(out["message_only"]["lines"] == ["Only a message"],
          f"so is a message alone, with no stray slashes ({out['message_only']['lines']})")


def test_the_panel_retypes_only_on_a_new_line():
    src = (FRONTEND / "src" / "App.jsx").read_text(encoding="utf-8")
    check("if (last && last.id > lastLogId.current) {" in src,
          "App.jsx types the newest log line only when its id is new")


if __name__ == "__main__":
    for _fn in (test_the_log, test_a_line_is_never_said_twice, test_the_panel_retypes_only_on_a_new_line):
        try:
            _fn()
        except Exception:
            _checks += 1                          # a raising test is one failed check
            _fails.append(_fn.__name__)
            print(f"FAIL  {_fn.__name__} raised")
            traceback.print_exc()
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    sys.exit(1 if _fails else 0)
