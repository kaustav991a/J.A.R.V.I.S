import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_followup_window.py - after a reply he may go on without the wake word, for 14 s.

The state is FOLLOWUP_LISTENING. It is sent once, with the milliseconds that are left, and
the HUD counts down by itself. It never opens after a farewell, after he was cut off, or
while the desk is locked, and a lock that comes up closes it at once.

Real: the policy, the recorder's capture, main.py's voice loop and full-duplex door (lifted
from the source), the voice session, the orchestrator, the event bus, and the HUD's own
store and ring code run in node. Not real: the microphone, the speech recognition, the
model. No network, no .env, no row in logs/.

Run: venv\\Scripts\\python.exe test_followup_window.py
"""
import ast
import asyncio
import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
import traceback
import types

import test_empty_capture as rig        # first: it isolates .env and logs/, and runs the voice loop
import test_farewell_guard as guard

import recorder  # noqa: E402
from modules import absence_lock, contracts, fast_path, followup, speech_level  # noqa: E402
from modules.config import Settings  # noqa: E402
from modules.contracts import Ev, Priority, Source, VoiceState, VoiceStatePayload, make_event  # noqa: E402
from modules.event_bus import EventBus  # noqa: E402
from modules.orchestrator import BUSY_USER, Orchestrator  # noqa: E402
from modules.voice_session import VoiceSession  # noqa: E402

# A desk turn that ends asks about the lock too, for the phone's copy of it (desk_sync.py).
# lock() below counts who asks, so that copy is off here. test_m2b_desk_sync.py has it.
os.environ["JARVIS_SYNC_DESK_TURNS"] = "false"

FRONTEND = rig.HERE.parent / "jarvis-frontend"
STANDBY = "RESUMING STANDBY PROTOCOLS."
WEATHER = "what is the weather"
_checks = 0
_fails: list[str] = []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")


@contextlib.contextmanager
def lock(up_after=None):
    """The absence lock, up from the `up_after`-th time somebody asks once armed."""
    class Lock:
        left = up_after

        @property
        def up(self):
            if self.left is None:
                return False
            self.left -= 1
            return self.left < 0

    real, absence_lock.LOCK = absence_lock.LOCK, Lock()
    try:
        yield absence_lock.LOCK
    finally:
        absence_lock.LOCK = real


def windows(r):
    return [f["followup_remaining_ms"] for f in r.frames if "followup_remaining_ms" in f]


def standby(r):
    return any(f.get("message") == STANDBY for f in r.frames[-2:])


# ── the policy ───────────────────────────────────────────────────────────────

class Clock:
    t = 100.0

    def __call__(self):
        return self.t


def policy(ms=14000, locked=False):
    clock = Clock()
    return clock, followup.FollowUp(clock=clock, window_ms=lambda: ms, locked=lambda: locked)


def t_when_it_opens():
    plain = {"cut": False, "asked": False}
    fast_path.note_reply("")
    clock, f = policy()
    check(not f.waiting and f.next(**plain) == ("listen", 0), "after the wake word: the plain capture")
    f.turn()
    check(f.waiting and f.next(**plain) == ("followup", 14000), "after a reply: 14 s")
    clock.t += 5
    check(f.next(**plain) == ("followup", 9000), "a cough does not start it over")
    clock.t += 8.5
    check(f.next(**plain) == ("over", 0), "half a second is no window")
    f.turn()
    check(f.next(**plain) == ("followup", 14000), "the next reply opens a new one")
    for ms, want in ((0, ("over", 0)), (30000, ("followup", 30000))):
        _, f = policy(ms)
        f.turn()
        check(f.next(**plain) == want, f"a window of {ms} ms: {want}")
    _, f = policy(locked=True)
    f.turn()
    check(f.next(cut=True, asked=False) == ("locked", 0), "a locked desk listens to nobody, cut off or not")
    _, f = policy()
    f.turn()
    check(f.next(cut=True, asked=False) == ("listen", 0), "cut off: the plain capture, never the window")
    f.turn()
    check(f.next(cut=False, asked=True) == ("listen", 0), "an open question keeps its own capture")
    f = followup.FollowUp()
    f.turn()
    fast_path.note_reply("Good night, Sir.")
    check(f.next(**plain) == ("farewell", 0), "after a farewell: standby")
    f.turn()
    check(f.next(**plain)[0] == "followup", "a farewell from before this turn does not count")
    fast_path.note_reply("")


def t_the_setting():
    check(Settings().jarvis_followup_window_ms == 14000, "14 s by default")
    for given, want in ((-5, 0), (0, 0), ("12000", 12000), (99999, 30000), ("soon", 14000), ("", 14000), (None, 14000)):
        got = Settings(jarvis_followup_window_ms=given).jarvis_followup_window_ms
        check(got == want, f"{given!r} gives {want} ({got})")
    old = os.environ.get("JARVIS_FOLLOWUP_WINDOW_MS")
    os.environ["JARVIS_FOLLOWUP_WINDOW_MS"] = "13000"
    try:
        check(Settings().jarvis_followup_window_ms == 13000, "JARVIS_FOLLOWUP_WINDOW_MS sets it")
    finally:
        os.environ.pop("JARVIS_FOLLOWUP_WINDOW_MS")
        if old is not None:
            os.environ["JARVIS_FOLLOWUP_WINDOW_MS"] = old


def t_any_lock_counts():
    from modules import soft_lock
    with lock():
        check(followup.desk_locked() is False, "an open desk")
        real, soft_lock.is_up = soft_lock.is_up, lambda: True
        try:
            check(followup.desk_locked() is True, "the lock he asks for by voice")
        finally:
            soft_lock.is_up = real
    with lock(0):
        check(followup.desk_locked() is True, "the absence lock")


# ── the capture ──────────────────────────────────────────────────────────────

def listen(ear, hub, **kw):
    recorder.set_hub(hub)
    with contextlib.redirect_stdout(io.StringIO()):
        return recorder.listen_to_mic(**kw)


def t_the_capture():
    with rig.desk() as ear:
        ear.text, began = "open the door", []
        got = listen(ear, rig.Hub(rig.SPEECH), start_timeout_s=14.0, on_speech=lambda: began.append(1))
        check(got == "open the door" and began == [1], f"he speaks: told once ({got!r}, {began})")
        began.clear()
        got = listen(ear, rig.Hub(), start_timeout_s=14.0, on_speech=lambda: began.append(1))
        check(got == "TIMEOUT" and began == [], f"silence: a timeout, and nobody began ({got!r})")
        late = rig.np.concatenate([rig.quiet(3.0), rig.SPEECH])
        check(listen(ear, rig.Hub(late), start_timeout_s=2.0) == "TIMEOUT", "a short window ends before he begins")
        check(listen(ear, rig.Hub(late), start_timeout_s=14.0) == "open the door", "a long one does not")
        check(listen(ear, rig.Hub(rig.SPEECH), on_speech=lambda: 1 / 0) == "open the door",
              "a HUD that fails does not cost him the sentence")
        for when, name in ((1, "before he speaks"), (45, "while he speaks")):
            ear.audio.clear()
            asked = iter(range(10 ** 6))
            got = listen(ear, rig.Hub(rig.SPEECH), cancelled=lambda: next(asked) >= when)
            check(got == recorder.CANCELLED and ear.audio == [],
                  f"a lock {name} ends it, and what was heard is thrown away ({got!r}, {len(ear.audio)} sent)")
        check(recorder._listen_legacy(cancelled=lambda: True) == recorder.CANCELLED,
              "the legacy microphone is not opened on a locked desk")


# ── main.py's voice loop ─────────────────────────────────────────────────────

def t_he_goes_on_without_the_wake_word():
    with lock():
        r = guard.talk([WEATHER, "and tomorrow"])
        check(r.asked == [WEATHER, "and tomorrow"], f"the second line needs no wake word ({r.asked})")
        check(windows(r) == [14000, 14000], f"one frame for each window, with its length ({windows(r)})")
        check([sorted(k) for k in r.captures[:3]] == [["cancelled"], ["cancelled", "on_speech", "start_timeout_s"]],
              f"the first capture is the plain one ({[sorted(k) for k in r.captures]})")
        check(r.captures[1]["start_timeout_s"] == 14.0, "the microphone stays open as long as the HUD says")
        at = next(i for i, f in enumerate(r.frames) if "followup_remaining_ms" in f)
        check(r.frames[at]["status"] == "listening", f"an old HUD still reads 'listening' ({r.frames[at]})")
        check({"status": "listening", "message": "LISTENING..."} in r.frames[at + 1:],
              "he began to speak: the countdown gives way to LISTENING")


def t_silence_ends_it():
    with lock():
        r = guard.talk([WEATHER, (rig.SILENCE, ""), "and tomorrow"])
        check(r.asked == [WEATHER] and standby(r), f"standby after the window ({r.asked}, {r.frames[-2:]})")
        check(len(windows(r)) == 1 and len(r.captures) == 2, f"sent once ({windows(r)}, {len(r.captures)} captures)")
        r = guard.talk([WEATHER, (rig.KNOCK, ""), "and tomorrow"])
        ms = windows(r)
        check(r.asked == [WEATHER, "and tomorrow"] and len(ms) == 3 and ms[1] < 14000 and ms[1] > 1000,
              f"a knock leaves what is left of it, not a new one ({ms})")


def t_a_cough_gets_no_answer_and_no_new_window():
    """Run 171716, 17:23:01: speech=480ms without a transcript inside the window. He said
    "I didn't catch that, Sir." and opened a fresh 14000 ms."""
    with lock():
        r = guard.talk([WEATHER, (rig.SPEECH, ""), "and tomorrow"])
        ms = windows(r)
        check(not any(rig.MISSED in s for s in r.said) and
              not any(f.get("message") == rig.MISSED for f in r.frames), f"not a word about it ({r.said})")
        check(r.asked == [WEATHER, "and tomorrow"], f"he may still go on ({r.asked})")
        check(len(ms) == 3 and ms[0] == 14000 and 1000 < ms[1] < 14000 and ms[2] == 14000,
              f"what is left goes on, and only the next reply starts it over ({ms})")
        check(r.captures[2]["start_timeout_s"] * 1000 == ms[1], "the microphone closes with it")

        r = guard.talk([WEATHER] + [(rig.SPEECH, "")] * 3 + [(rig.SILENCE, "")])
        ms = windows(r)
        check(len(ms) == 5 - 1 and ms == sorted(ms, reverse=True) and len(set(ms)) == len(ms),
              f"three coughs: always less ({ms})")
        check(standby(r) and not any(rig.MISSED in s for s in r.said), f"then standby, in silence ({r.frames[-2:]})")

        settings, real = rig._config.get_settings(), rig.recorder.listen_to_mic
        was = settings.jarvis_followup_window_ms

        def slow(cb=None, **kw):                        # a cough at the end of the window
            got = real(cb, **kw)
            time.sleep(0.15 if "start_timeout_s" in kw else 0)
            return got

        try:
            object.__setattr__(settings, "jarvis_followup_window_ms", 1100)
            rig.recorder.listen_to_mic = slow
            r = guard.talk([WEATHER, (rig.SPEECH, ""), "and tomorrow"])
        finally:
            rig.recorder.listen_to_mic = real
            object.__setattr__(settings, "jarvis_followup_window_ms", was)
        check(r.asked == [WEATHER] and windows(r) == [1100] and standby(r) and not r.said,
              f"nothing left after the cough: standby, in silence ({r.asked}, {windows(r)}, {r.said})")

        r = guard.talk([(rig.SPEECH, ""), WEATHER])
        check(r.said[:1] == [rig.MISSED] and r.asked == [WEATHER], f"called by name, he still says so ({r.said})")


def t_no_window():
    with lock():
        r = guard.talk(["good night Jarvis", "YouTube"])
        check(windows(r) == [] and len(r.captures) == 1 and standby(r), f"after a farewell ({windows(r)}, {len(r.captures)})")

        flag = asyncio.Event()
        r = guard.talk([WEATHER, "open the terminal", "and tomorrow"], interrupt_flag=flag,
                       on_turn=lambda text: flag.set() if text == WEATHER else None)
        check([sorted(c) for c in r.captures[:2]] == [["cancelled"], ["cancelled"]],
              f"after 'Jarvis, stop' ({[sorted(c) for c in r.captures]})")
        check(r.asked == [WEATHER, "open the terminal", "and tomorrow"] and windows(r) == [14000, 14000],
              f"...but what he says with the stop is still heard, and the next reply has a window ({r.asked})")

        flag = asyncio.Event()
        r = guard.talk([WEATHER, "hide the chat", "and tomorrow"], interrupt_flag=flag,
                       on_turn=lambda text: flag.set() if text == WEATHER else None)
        check(windows(r) == [14000, 14000] and not flag.is_set(),
              f"a stop is over once he said something else, whoever answers it ({windows(r)})")

    settings = rig._config.get_settings()
    was = settings.jarvis_followup_window_ms
    with lock():
        try:
            object.__setattr__(settings, "jarvis_followup_window_ms", 0)
            r = guard.talk([WEATHER, "and tomorrow"])
        finally:
            object.__setattr__(settings, "jarvis_followup_window_ms", was)
        check(windows(r) == [] and len(r.captures) == 1 and standby(r), f"when it is switched off ({windows(r)})")


def t_the_lock_closes_it():
    for reads, opened, name in ((0, 0, "before it opens"), (1, 1, "as it opens"), (45, 1, "while he speaks")):
        with lock() as l:
            r = guard.talk([WEATHER, "read my mail", "and tomorrow"],
                           on_turn=lambda text: setattr(l, "left", reads))
        check(r.asked == [WEATHER] and len(windows(r)) == opened, f"a lock {name}: nothing is heard ({r.asked}, {windows(r)})")
        check(standby(r) and len(r.said) == 0, f"...standby, and not a word ({r.frames[-2:]}, {r.said})")


# ── the full-duplex microphone ───────────────────────────────────────────────

def t_the_full_duplex_door_knows_the_echo():
    main = ast.parse(guard.MAIN_SRC)
    found = {n.name: n for n in ast.walk(main) if getattr(n, "name", "") in ("_voice_reply", "_fd_on_final")}
    ran, shift, over_him, ns = [], [0.0], [], {}

    async def speak_text(text, **kw):
        for line in over_him:
            await asyncio.to_thread(ns["_fd_on_final"], line)

    async def run_remote_command(text, channel):
        ran.append(text)

    async def go():
        ns.update({"speaker": types.SimpleNamespace(speak_text=speak_text), "asyncio": asyncio, "fast_path": fast_path,
              "run_remote_command": run_remote_command, "_voice_channel": None, "send_ui_update": None,
              "_fd_loop": asyncio.get_running_loop()})
        exec(compile(ast.Module(body=[found["_voice_reply"], found["_fd_on_final"]], type_ignores=[]), "main.py", "exec"), ns)

        async def hears(*lines):
            ran.clear()
            with contextlib.redirect_stdout(io.StringIO()):
                for line in lines:
                    await asyncio.to_thread(ns["_fd_on_final"], line)
                await asyncio.sleep(0.02)
            return list(ran)

        over_him.append("you too")
        with contextlib.redirect_stdout(io.StringIO()):
            await ns["_voice_reply"]("Good night, Sir.")
        await asyncio.sleep(0.02)
        check(ran == [], f"nor does one said while he is still saying it ({ran})")
        over_him.clear()
        check(await hears("you too", "YouTube", "Youtube.") == [], f"'you too' after his good night runs nothing ({ran})")
        check(await hears("open youtube") == ["open youtube"], "a request is still a request")
        shift[0] = 21.0
        check(await hears("youtube") == ["youtube"], "and so is 'youtube' 21 s later")
        shift[0] = 0.0
        await ns["_voice_reply"]("Good night, Sir.")
        await ns["_voice_reply"]("Notepad is open, Sir.")
        check(await hears("youtube") == ["youtube"], "or after any other reply")

    real, fast_path.time = fast_path.time, types.SimpleNamespace(monotonic=lambda: time.monotonic() + shift[0])
    try:
        with lock():
            asyncio.run(go())
    finally:
        fast_path.time = real
        fast_path.note_reply("")


# ── the frame, from the voice session to the HUD ─────────────────────────────

NODE = """
import { readFileSync } from "node:fs";
import { dispatchEvent, getLevels, getSnapshot, resetHudStore } from "./src/hudStore.js";
const src = readFileSync("src/components/Visualizer.jsx", "utf8").replaceAll("\\r\\n", "\\n");
const at = src.indexOf("function readBands(");
const bandCount = Number(/const BANDS = (\\\\d+);/.exec(src)[1]);
const readBands = new Function("BANDS", src.slice(at, src.indexOf("\\n}\\n", at) + 2) + "\\nreturn readBands;")(bandCount);
resetHudStore();
const out = [];
for (const frame of JSON.parse(readFileSync(0, "utf8"))) {
  dispatchEvent(frame, 1000);
  const ring = new Array(bandCount).fill(-1);
  const glow = readBands(ring, getLevels().speech);
  const { state, followup } = getSnapshot().voice;
  out.push({ state, followup, ring, glow, bandCount });
}
console.log(JSON.stringify(out));
"""


async def _wire():
    """What the HUD receives, made by the real session, orchestrator and bus."""
    bus, got = EventBus(asyncio.get_running_loop(), coalesce_s=0.01), []
    bus.subscribe("*", lambda e: got.append(e.to_wire()), name="t")

    async def nothing(*a, **k):
        pass

    orc = Orchestrator(bus, speak=nothing)
    speaking = [False]
    s = VoiceSession(run_body=nothing, broadcast=nothing, set_state=orc.set_voice_state, is_speaking=lambda: speaking[0])
    await s.safe_send({"status": "processing_llm", "message": WEATHER})
    speaking[0] = True
    waiting = asyncio.ensure_future(s.before_listen(after_reply=True))
    await asyncio.sleep(0.02)
    spoken_over = [f["p"]["state"] for f in got if f["ev"] == "voice.state"][-1]
    speaking[0] = False
    await waiting
    await s.safe_send({"status": "listening", "message": "AWAITING INPUT...", "followup_remaining_ms": 14000})
    late = dict(s._last_frame)
    await s.safe_send({"status": "listening", "message": "LISTENING..."})
    await s.safe_send({"status": "listening", "message": "AWAITING INPUT...", "followup_remaining_ms": 9000})
    await s.safe_send({"status": "online", "message": STANDBY})
    t = rig.np.arange(800) / 16000
    voice = (9000 * rig.np.sin(2 * rig.np.pi * 200 * t)).astype(rig.np.int16)
    for p, pri in ((speech_level.measure(voice), Priority.AMBIENT), (speech_level.silent(), Priority.SAFETY)):
        bus.publish(make_event(Ev.SPEECH_LEVEL, Source.VOICE, p, priority=pri))
        await asyncio.sleep(0.05)
    return got, late, spoken_over


def t_the_hud_reads_what_the_backend_sends():
    got, late, spoken_over = asyncio.run(asyncio.wait_for(_wire(), 10))
    states = [f["p"] for f in got if f["ev"] == "voice.state"]
    opened = [p for p in states if p["state"] == "FOLLOWUP_LISTENING"]
    check([p["followup_remaining_ms"] for p in opened] == [14000, 9000]
          and all(type(p["followup_remaining_ms"]) is int for p in opened), f"the state and a whole number ({opened})")
    check(all("followup_remaining_ms" not in p for p in states if p not in opened), "no other state carries it")
    check("followup_remaining_ms" not in opened[0]["legacy"] and "followup_remaining_ms" not in late,
          "nor does the old frame, or the one a late HUD is given")
    check(opened[0]["legacy"].get("status") == "listening", "the old frame says 'listening'")
    check(spoken_over == "SPEAKING", f"while he still says his reply the state is SPEAKING ({spoken_over})")

    node = shutil.which("node")
    check(node is not None, "node is on PATH (the HUD is built with it)")
    if node is None:
        return
    p = subprocess.run([node, "--input-type=module", "-e", NODE.replace("\\\\d", "\\d")], cwd=FRONTEND,
                       input=json.dumps(got), capture_output=True, text=True, encoding="utf-8", timeout=60)
    check(p.returncode == 0, f"the HUD's store ran ({p.stderr[-400:]})")
    if p.returncode != 0:
        return
    seen = json.loads(p.stdout)
    by = [(s["state"], s["followup"]) for f, s in zip(got, seen) if f["ev"] == "voice.state"]
    rings = [f for _, f in by if f]
    check(rings == [{"endsAt": 15000, "total": 14000}, {"endsAt": 10000, "total": 9000}], f"its ring counts down from there ({rings})")
    check(by[-1] == ("STANDBY", None), f"and is gone on standby ({by[-1]})")
    loud, zero = [s for f, s in zip(got, seen) if f["ev"] == "speech.level"]
    check(loud["bandCount"] == contracts.SPEECH_BANDS == 8, "both sides count eight bands")
    check(loud["ring"].index(max(loud["ring"])) == 1 and loud["glow"] > 0.1, f"200 Hz lights the second band ({loud['ring']})")
    check(zero["ring"] == [0] * 8 and zero["glow"] == 0, f"the zero frame shuts it ({zero['ring']}, {zero['glow']})")


def t_the_names_are_the_huds_own():
    src = {n: (FRONTEND / "src" / n).read_text(encoding="utf-8")
           for n in ("hudStore.js", "voiceVisual.js", "components/Visualizer.jsx", "components/HudReticle.jsx")}
    check(Ev.SPEECH_LEVEL.value == "speech.level" and f'"{Ev.SPEECH_LEVEL.value}"' in src["hudStore.js"], "speech.level")
    check(Ev.VOICE_STATE.value == "voice.state" and f'"{Ev.VOICE_STATE.value}"' in src["hudStore.js"], "voice.state")
    for n, s in src.items():
        check(VoiceState.FOLLOWUP_LISTENING.value in s, f"{n} knows {VoiceState.FOLLOWUP_LISTENING.value}")
    read = set(re.findall(r"\bp\.(followup\w+)", src["hudStore.js"]))
    check(read == {"followup_remaining_ms"} and read < set(VoiceStatePayload.model_fields), f"the HUD reads {read}")
    body = src["components/Visualizer.jsx"].split("function readBands(", 1)[1].split("\n}\n", 1)[0]
    read = set(re.findall(r"\bp\.(\w+)", body))
    check(read == {"rms", "bands"} and read < set(contracts.SpeechLevelPayload.model_fields), f"and {read}")


def t_whoever_asks_whether_the_mic_is_open():
    """What held for LISTENING after a reply holds for the state that replaced it."""
    import background_monitor
    from modules import barge_in, screen_context
    s = VoiceState.FOLLOWUP_LISTENING
    check(s in BUSY_USER, "a proactive line stays on the HUD while the microphone is open")
    check(s in barge_in.TURN_STATES and s in background_monitor._VOICE_ACTIVE and s.value in screen_context._WATCH_STATES,
          "barge-in, the monitor and the screen watcher count it as a conversation")


if __name__ == "__main__":
    for _name, _fn in [(n, f) for n, f in list(globals().items()) if n.startswith("t_")]:
        try:
            _fn()
        except BaseException:  # noqa: BLE001 -- a raising test is one failed check
            _checks += 1
            _fails.append(_name)
            print(f"FAIL  {_name} raised")
            traceback.print_exc(file=sys.stdout)
    check(str(rig._config.get_settings().jarvis_log_dir) == rig._TMP.name, "log rows go to a temp dir, not logs/")
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    sys.exit(1 if _fails else 0)
