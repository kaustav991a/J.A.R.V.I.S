import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_hud_interrupted.py - what the HUD must hold on screen long enough to be read.

WHY THIS EXISTS
---------------
WP-4.8 run 222558, 2026-12-25:
  * A palm stop cut him off, and the status pill never said INTERRUPTED. It had no such
    label. barge_in.py also goes on to LISTENING at once, and the store notifies once per
    animation frame, so the state was replaced before it could be drawn.
  * "I notice you've stepped away" was never seen in SYSTEM_LOG. The panel is on screen
    during `security_*` states, and the absence lock covers it for exactly that time.
  * An alert toast that came while he was away ran out of its 8 s behind the lock.

Now INTERRUPTED stays 1.5 s, SYSTEM_LOG stays 10 s after an unlock with the lines of the
absence, and a toast's clock starts at the unlock. The backend is not slowed down for it.

The real barge_in controller makes the frames. The real hudStore.js, voicePill.js and
toastTimers.js run under Node on a fake clock. The wiring in the JSX files is checked in
their source. No browser, no socket, no network, no .env.
"""
import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

_TMP = tempfile.TemporaryDirectory(prefix="jarvis-hudint-", ignore_cleanup_errors=True)
os.environ["JARVIS_LOG_DIR"] = _TMP.name
os.environ["JARVIS_LOG_JSONL"] = "false"

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from modules import config as _config  # noqa: E402

_config.Settings.model_config["env_file"] = None
_config.get_settings.cache_clear()

from modules.barge_in import BargeIn  # noqa: E402
from modules.contracts import (AlertPayload, Ev, Source, VoiceState, VoiceStatePayload,  # noqa: E402
                               make_event)

FRONTEND = HERE.parent / "jarvis-frontend"
SRC = FRONTEND / "src"
# Each run is a list of [ms to wait, frame or null, legacy status or null]. After every
# step it says what an animation frame at that moment would draw.
SCRIPT = """
import { readFileSync } from "node:fs";
import { mock } from "node:test";
mock.timers.enable({ apis: ["setTimeout", "Date"], now: 1_000_000 });
const { dispatchEvent, getSnapshot, resetHudStore } = await import("./src/hudStore.js");
const { pillState } = await import("./src/voicePill.js");
const { syncToastTimers } = await import("./src/toastTimers.js");
const { runs, statuses } = JSON.parse(readFileSync(0, "utf8"));
const out = { runs: {}, pills: {} };
for (const [name, steps] of Object.entries(runs)) {
  resetHudStore();
  const timers = new Map();
  let status = "online";
  // as AlertToasts.jsx does, whenever the toasts or the lock change
  const sync = () => syncToastTimers(timers, getSnapshot().alerts.slice(-3).reverse(), getSnapshot().absenceLock,
    (id) => { dispatchEvent({ ev: "hud.local.dismiss_alert", p: { id } }); sync(); });
  out.runs[name] = steps.map(([ms, frame, st]) => {
    mock.timers.tick(ms);
    if (st) status = st;
    if (frame) { dispatchEvent(frame); sync(); }
    const s = getSnapshot();
    return { refused: s.lockRefused, pill: pillState(status, s.voice.interrupted).label, state: s.voice.state,
             away: s.awayLog && s.awayLog.map((l) => l.text), toasts: s.alerts.map((a) => a.title || a.message) };
  });
}
for (const st of statuses) for (const cut of [false, true]) out.pills[`${st}|${cut}`] = pillState(st, cut).label;
out.pills["undefined|true"] = pillState(undefined, true).label;
out.pills["null|false"] = pillState(null).label;
console.log(JSON.stringify(out));
process.exit(0);
"""

_checks = 0
_fails: list[str] = []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")


def voice(state, prev=None):
    return make_event(Ev.VOICE_STATE, Source.SYSTEM, VoiceStatePayload(state=state, prev=prev)).to_wire()


def alert(text, level="info", **kw):
    return make_event(Ev.SYS_ALERT, Source.SYSTEM, AlertPayload(level=level, title=text, **kw)).to_wire()


def lock(on):
    return {"ev": "hud.local.absence_lock", "p": {"locked": on}}


def barge_in_frames(reason):
    """The voice.state frames the real controller sends when he is cut off."""
    frames = []

    async def go():
        async def set_state(state, *, reason=""):
            frames.append(voice(state, VoiceState.SPEAKING))
        c = BargeIn(None, stop_fn=lambda why: None, set_state=set_state,
                              voice_state=lambda: VoiceState.SPEAKING)
        c._active = True
        await c.trigger(reason)
    asyncio.run(go())
    return frames


def replay(runs, statuses):
    node = shutil.which("node")
    check(node is not None, "node is on PATH (the HUD is built with it)")
    if node is None:
        return None
    p = subprocess.run([node, "--input-type=module", "-e", SCRIPT], cwd=FRONTEND,
                       input=json.dumps({"runs": runs, "statuses": statuses}).encode("utf-8"),
                       capture_output=True, timeout=60)
    check(p.returncode == 0, f"the HUD's own modules run ({p.stderr.decode('utf-8', 'replace')[-300:]})")
    return json.loads(p.stdout) if p.returncode == 0 else None


AWAY = "I notice you've stepped away, sir. Securing the interface until your return."
BACK = "Welcome back, sir."
STATUSES = ["online", "offline", "listening", "security_listening", "calibrating", "processing_llm", "searching",
            "speaking", "executing", "interrupted", "security_locked", "waking", "booting", "complete", "error",
            "a status nobody has written yet", ""]


def test_the_hud():
    runs = {}
    for why in ("voice", "gesture", "hud"):
        cut, after = barge_in_frames(why)
        check([cut["p"]["state"], after["p"]["state"]] == ["INTERRUPTED", "LISTENING"],
              f"{why}: the backend goes on to LISTENING at once ({[cut['p']['state'], after['p']['state']]})")
        runs[why] = [[0, voice(VoiceState.SPEAKING), "speaking"], [100, cut, None], [0, after, None],
                     [16, None, "listening"], [1400, None, None], [100, None, None], [5000, None, None]]
    cut, after = barge_in_frames("voice")
    runs["twice"] = [[0, cut, "speaking"], [0, after, "listening"], [1000, cut, None], [0, after, None],
                     [1400, None, None], [200, None, None]]
    runs["speaks_again"] = [[0, cut, "speaking"], [0, after, None],
                            [300, make_event(Ev.SPEECH_START, Source.VOICE, {"utterance_id": "u2", "text": "Yes."}).to_wire(), None]]
    runs["link_lost"] = [[0, cut, "speaking"], [100, {"ev": "hud.local.disconnected"}, "offline"]]
    runs["no_stop"] = [[0, voice(VoiceState.SPEAKING), "speaking"], [500, voice(VoiceState.LISTENING), "listening"]]

    runs["away"] = [[0, alert("before he left"), "online"], [1000, lock(True), "security_locked"], [5, alert(AWAY), None],
                    [60_000, alert("Disk is filling up", "warn"), None], [60_000, None, None],
                    [0, lock(False), "online"], [5, alert(BACK), None],
                    [7900, None, None], [200, None, None], [1880, None, None], [30, None, None]]
    runs["long_absence"] = ([[0, lock(True), None], [0, alert(AWAY), None]]
                            + [[1000, alert(f"news {i}"), None] for i in range(8)] + [[0, lock(False), None]])
    no = {"ev": "hud.local.absence_lock", "p": {"locked": True, "refused": True}}
    runs["refused"] = [[0, lock(True), None], [100, no, None], [4000, no, None], [4900, None, None], [200, None, None],
                       [0, no, None], [0, lock(False), None]]
    runs["quiet_absence"] = [[0, lock(True), None], [0, lock(False), None], [10_100, None, None]]
    runs["gone_again"] = [[0, lock(True), None], [0, alert(AWAY), None], [0, lock(False), None],
                          [3000, lock(True), None], [8000, None, None]]
    runs["critical"] = [[0, lock(True), None], [0, alert("Intruder", "critical"), None], [0, lock(False), None],
                        [60_000, None, None]]
    runs["at_the_desk"] = [[0, alert("Tea is ready"), "online"], [7900, None, None], [200, None, None]]

    got = replay(runs, STATUSES)
    if got is None:
        return
    r = got["runs"]
    for why in ("voice", "gesture", "hud"):
        pills = [s["pill"] for s in r[why]]
        check(pills[0] == "SPEAKING" and pills[1:5] == ["INTERRUPTED"] * 4,
              f"{why} stop: INTERRUPTED from the stop until 1.4 s later ({pills})")
        check(r[why][2]["state"] == "LISTENING", f"{why} stop: he is listening all the while ({r[why][2]['state']})")
        check(pills[5:] == ["LISTENING"] * 2, f"{why} stop: after 1.5 s it is LISTENING ({pills})")
    pills = [s["pill"] for s in r["twice"]]
    check(pills[4] == "INTERRUPTED" and pills[5] == "LISTENING", f"a second stop gets its own 1.5 s ({pills})")
    check(r["speaks_again"][-1]["pill"] == "SPEAKING", f"when he speaks again it says so ({r['speaks_again'][-1]['pill']})")
    check(r["link_lost"][-1]["pill"] == "MIC OFF", f"a lost backend is MIC OFF ({r['link_lost'][-1]['pill']})")
    check([s["pill"] for s in r["no_stop"]] == ["SPEAKING", "LISTENING"], "a reply that ends by itself was not interrupted")

    pills = got["pills"]
    check(all(isinstance(v, str) and v.strip() for v in pills.values()), f"there is always a word in the pill ({pills})")
    check(pills["a status nobody has written yet|false"] == "READY", "an unknown status is READY")

    a = r["away"]
    check(a[5]["away"] == [AWAY, "Disk is filling up"], f"the unlock brings the lines of the absence, oldest first ({a[5]['away']})")
    check(a[9]["away"] == [AWAY, "Disk is filling up"] and a[10]["away"] is None, "they stay 10 s, then the panel goes")
    check(all(s["away"] is None for s in a[:5]), "nothing before the unlock")
    check(len(a[4]["toasts"]) == 3, f"two minutes behind the lock, no toast has gone ({a[4]['toasts']})")
    check(AWAY in a[7]["toasts"] and "Disk is filling up" in a[7]["toasts"], f"7.9 s after the unlock they are still there ({a[7]['toasts']})")
    check(a[8]["toasts"] in ([], ["before he left"]), f"after 8 s they go ({a[8]['toasts']})")
    lines = r["long_absence"][-1]["away"]
    check(lines == [AWAY, "news 5", "news 6", "news 7"], f"a long absence: why it locked, and the last three ({lines})")
    said_no = [s["refused"] for s in r["refused"]]
    check(said_no == [False, True, True, True, False, True, False],
          f"a refused voice stands on the lock screen for 5 s after the last one, and goes with the lock ({said_no})")
    check(r["quiet_absence"][1]["away"] == [] and r["quiet_absence"][2]["away"] is None, "a quiet absence still opens the panel")
    check(r["gone_again"][-1]["away"] is None, "gone again: the panel does not wait behind the lock")
    check(r["critical"][-1]["toasts"] == ["Intruder"], "a critical alert waits for him, as before")
    d = [s["toasts"] for s in r["at_the_desk"]]
    check(d == [["Tea is ready"], ["Tea is ready"], []], f"at the desk a toast has its 8 s, as before ({d})")


def test_the_wiring():
    def src(rel):
        return (SRC / rel).read_text(encoding="utf-8")
    pill, toasts, app = src("components/MicIndicator.jsx"), src("components/AlertToasts.jsx"), src("App.jsx")
    check("pillState(status, interrupted)" in pill and "s.voice.interrupted" in pill and "{s.label}" in pill,
          "the pill draws pillState, with the store's own hold")
    check(".is-interrupted" in src("components/MicIndicator.scss").replace("&", ""), "it has a colour of its own")
    check(re.search(r"syncToastTimers\(timers\.current, visible, locked, dismiss\);.{0,120}\[visibleKey, locked\]", toasts, re.S)
          and "useHudStore((s) => s.absenceLock)" in toasts, "the toasts follow the lock")
    show = app[app.index("const showSystemLog ="):]
    show = show[:show.index(";")]
    check("awayLog !== null" in show and 'status.startsWith("security_")' in show and "uiBridgeLogPinned" in show,
          "SYSTEM_LOG shows after an unlock, and whenever it did before")
    panel = app[app.index("SYSTEM_LOG // STATUS"):]
    check(0 < panel.index("(awayLog || []).map") < panel.index("<TypewriterText text={logTextRaw}"),
          "the lines of the absence stand above the newest one")


if __name__ == "__main__":
    for _name, _fn in [(n, f) for n, f in list(globals().items()) if n.startswith("test_")]:
        try:
            _fn()
        except Exception:  # noqa: BLE001
            check(False, f"{_name} raised")
            traceback.print_exc(file=sys.stdout)
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    sys.exit(1 if _fails else 0)
