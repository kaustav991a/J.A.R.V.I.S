import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_proactive_return.py - the return greeting is spoken and the HUD unlocks.

WHY THIS EXISTS
---------------
WP-4.8 run 214046 (desk-20261223-214046.log), 2026-12-23. He said "jarvis
stop" over the proactive "I notice you've stepped away" line (D:527-534).
When he came back, the HUD showed "Welcome back, sir. ... Unlocking the
interface now." under STATUS: SECURITY_LOCKED, and nothing was spoken.

Three faults, one per layer:
  * barge_in: a barge-in always set INTERRUPTED then LISTENING. On a proactive
    line spoken from STANDBY no voice turn is waiting to capture, so the state
    stayed LISTENING with nothing behind it.
  * orchestrator: a PROACTIVE stimulus while LISTENING is SHOW, HUD-only and
    never retried, so the greeting reached the screen and not the speaker. Its
    decision was not logged either, so the desk log could not say why.
  * App.jsx: the absence lock frame is proactive and its status starts with
    "security_", so it put the UI to sleep; the unlock frame is proactive too,
    and the asleep gate dropped it.

Now:
  * barge_in: LISTENING only inside a voice turn (TURN_STATES); otherwise the
    state goes back to what it was (STANDBY here). main.py passes it the
    orchestrator's state.
  * orchestrator: a greeting DEFERs while he is mid-turn, for its own 20 s
    ttl, and is spoken when the turn ends. Every decision with something to
    say or show is logged with its reason.
  * background_monitor marks its unlock frame `unlock: True`; App.jsx lets
    exactly that frame through to lift a lock that a proactive frame set.

No microphone, no speaker, no network.
"""
import asyncio
import contextlib
import io
import os
import re
import sys
import threading
import time
import traceback
import types
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import background_monitor as bm  # noqa: E402
from background_monitor import ProactiveAgent  # noqa: E402
from modules import voice_session as vs  # noqa: E402
from modules.barge_in import BargeIn  # noqa: E402
from modules.contracts import Ev, Priority, Source, VoiceState, make_event  # noqa: E402
from modules.event_bus import EventBus  # noqa: E402
from modules.orchestrator import Orchestrator  # noqa: E402
from test_proactive_rules import SETTINGS, FakeBus, FakeOrch, _FakeSpeaker, quiet  # noqa: E402

V = VoiceState
_checks = 0
_fails: list[str] = []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")


def _src(rel):
    return (HERE / rel).read_text(encoding="utf-8")


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


async def _drain():
    for _ in range(4):
        await asyncio.sleep(0.01)


def _barge(bus, clock, set_state, voice_state):
    kw = dict(stop_fn=lambda reason: None, interrupt_flag=threading.Event(),
              set_state=set_state, clock=clock, has_reference=lambda: True,
              register_preroll=lambda p: None, enabled=True)
    try:
        bi = BargeIn(bus, voice_state=voice_state, **kw)
    except TypeError:
        # no state seam (pre-fix): built anyway, so the checks fail on behaviour
        bi = BargeIn(bus, **kw)
    bi.start()
    return bi


async def _interrupt(bus, clock):
    """One utterance starts, he stops it with the HUD stop (no echo rules)."""
    bus.publish(make_event(Ev.SPEECH_START, Source.VOICE, {"utterance_id": "u1"}))
    await _drain()
    clock.t += 2.0                                   # past the wake-phrase tail
    bus.publish(make_event(Ev.HUD_COMMAND, Source.HUD, {"cmd": "stop"}))
    await _drain()


# ── barge_in ─────────────────────────────────────────────────────────────────

async def t_barge_in_restores_the_state_outside_a_turn():
    for before, after in ((V.STANDBY, V.STANDBY), (V.OFFLINE, V.OFFLINE),
                          (V.SPEAKING, V.LISTENING), (V.THINKING, V.LISTENING)):
        bus = EventBus(asyncio.get_running_loop())
        clock = Clock()
        states = []

        async def set_state(state, *, reason=""):
            states.append(state)

        bi = _barge(bus, clock, set_state, lambda b=before: b)
        await _interrupt(bus, clock)
        check(states == [V.INTERRUPTED, after],
              f"barge-in from {before.value}: INTERRUPTED then {after.value} ({[s.value for s in states]})")
        bi.stop()
        await bus.close()


def t_barge_in_is_wired_to_the_orchestrator_state():
    made = {}

    class Barge:
        def __init__(self, bus, **kw):
            made.update(kw)

        def start(self):
            return True

    stack = types.SimpleNamespace(spotter=None, hub=None, barge=None)

    def vstate():
        return V.STANDBY
    try:
        vs.start_barge_in(stack, barge_factory=Barge, bus="B", stop_fn=print,
                          interrupt_flag=None, set_state=None, enabled=True,
                          voice_state=vstate)
    except TypeError:
        pass
    check(made.get("voice_state") is vstate, "start_barge_in hands BargeIn the voice-state reader")
    main_src = _src("main.py")
    call = main_src[main_src.index("_vs.start_barge_in("):][:400]
    check("voice_state=_ORCHESTRATOR.voice_state" in call,
          "main.py passes the orchestrator's own state to the barge-in")


# ── orchestrator ─────────────────────────────────────────────────────────────

def _greeting(say="Welcome back, sir. Unlocking the interface now.", ttl=20.0):
    return make_event(Ev.STIMULUS, Source.SYSTEM,
                      {"kind": "greeting", "say": say, "cooldown_s": 1800.0},
                      priority=Priority.PROACTIVE, ttl_s=ttl, dedup_key="greeting:KAUSTAV")


def _orch():
    spoken = []

    async def speak(text):
        spoken.append(text)

    return Orchestrator(FakeBus(), speak=speak), spoken


async def t_greeting_waits_for_the_turn_then_speaks():
    o, spoken = _orch()
    await o.set_voice_state(V.LISTENING)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        v = await o.handle(_greeting())
    check(v == "DEFER" and spoken == [] and o.pending() == 1,
          f"a greeting while he is mid-turn waits (DEFER), not HUD-only ({v}, pending {o.pending()})")
    check(re.search(r"\[ORCH\] decision DEFER why=waits-for-turn kind=greeting", out.getvalue()),
          f"...and the decision is logged with its reason ({out.getvalue().strip()!r})")
    await o.set_voice_state(V.STANDBY)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        await o.tick()
    check(len(spoken) == 1 and spoken[0].startswith("Welcome back"),
          f"when the turn ends the greeting is spoken ({spoken})")
    check("[ORCH] decision SPEAK why=floor-free kind=greeting" in out.getvalue(),
          f"...and that is logged too ({out.getvalue().strip()!r})")


async def t_greeting_that_outlives_its_ttl_is_dropped_and_logged():
    clock = Clock()
    spoken = []

    async def speak(text):
        spoken.append(text)

    o = Orchestrator(FakeBus(), speak=speak, clock=clock)
    await o.set_voice_state(V.LISTENING)
    g = _greeting().model_copy(update={"mono": clock.t})
    with contextlib.redirect_stdout(io.StringIO()):
        await o.handle(g)
    clock.t += 21.0
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        await o.tick()
    check(spoken == [] and o.pending() == 0, "a greeting still blocked after its 20 s ttl is dropped")
    check("decision DROP why=expired-while-deferred" in out.getvalue(),
          f"...and the drop is logged ({out.getvalue().strip()!r})")


async def t_other_proactive_lines_stay_hud_only_mid_turn():
    o, spoken = _orch()
    await o.set_voice_state(V.LISTENING)
    remark = make_event(Ev.STIMULUS, Source.SYSTEM, {"kind": "ambient", "say": "It is raining."},
                        priority=Priority.PROACTIVE)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        v = await o.handle(remark)
    check(v == "SHOW" and spoken == [], f"a non-greeting proactive line mid-turn is still SHOW ({v})")
    check("decision SHOW why=user-turn kind=ambient" in out.getvalue(),
          f"...and the SHOW is logged ({out.getvalue().strip()!r})")


async def t_dedup_drop_is_logged():
    o, spoken = _orch()
    with contextlib.redirect_stdout(io.StringIO()):
        await o.handle(_greeting())
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        v = await o.handle(_greeting().model_copy(update={"id": "again"}))
    check(v == "DROP" and "decision DROP why=dedup-cooldown" in out.getvalue(),
          f"a deduped greeting is a logged DROP ({v}, {out.getvalue().strip()!r})")


async def t_textless_events_are_not_logged():
    o, _ = _orch()
    intent = make_event(Ev.GESTURE_INTENT, Source.GESTURE, {"intent": "scroll"},
                        priority=Priority.USER)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        await o.handle(intent)
    check("decision" not in out.getvalue(),
          "a gesture intent (nothing to say or show) adds no decision line")


async def t_the_214046_sequence():
    """Stepped-away line spoken from STANDBY, barged, then he returns."""
    bus = EventBus(asyncio.get_running_loop())
    spoken = []

    async def speak(text):
        spoken.append(text)

    o = Orchestrator(bus, speak=speak)
    clock = Clock()
    bi = _barge(bus, clock, o.set_voice_state, o.voice_state)
    await _interrupt(bus, clock)
    check(o.voice_state() == V.STANDBY,
          f"after 'jarvis stop' on a proactive line the state is STANDBY ({o.voice_state().value})")
    with contextlib.redirect_stdout(io.StringIO()):
        v = await o.handle(_greeting())
    check(v == "SPEAK" and len(spoken) == 1, f"...so the return greeting is spoken ({v})")
    bi.stop()
    await bus.close()


# ── the unlock frame ─────────────────────────────────────────────────────────

async def t_monitor_marks_its_unlock_frame():
    frames = []

    async def broadcast(p):
        frames.append(dict(p))

    async def speak(t):
        pass

    agent = ProactiveAgent(broadcast, speak, None, settings_fn=lambda: SETTINGS,
                           queue_results_fn=lambda: [], top_process_fn=lambda k: None)
    agent._alert_phone = lambda m: asyncio.sleep(0)
    bus = FakeBus()
    agent.attach(bus, FakeOrch())
    quiet(agent)
    # nothing else vouches for him (C2's gesture/voice holds would mask the absence)
    agent._owner_at_desk_fn = lambda: False
    agent._last_voice_t = 0.0
    c = bm.shared_optical_cache
    keys = ("camera_active", "intruder_detected", "people_in_view", "user_absent", "last_known_user")
    saved = {k: c.get(k, "<unset>") for k in keys}
    saved_sensors, saved_speaker = bm.sensors, sys.modules.get("speaker")

    async def no_weather():
        return None

    bm.sensors = types.SimpleNamespace(get_weather_data=no_weather, get_system_telemetry=lambda: {})
    sys.modules["speaker"] = _FakeSpeaker("speaker")
    try:
        c.update({"camera_active": True, "intruder_detected": False, "people_in_view": set(),
                  "user_absent": True, "last_known_user": "KAUSTAV"})
        await agent._check_cycle()
        c.update({"user_absent": False, "people_in_view": {"KAUSTAV"}})
        await agent._check_cycle()
    finally:
        for k, v in saved.items():
            if v == "<unset>":
                c.pop(k, None)
            else:
                c[k] = v
        bm.sensors = saved_sensors
        if saved_speaker is None:
            sys.modules.pop("speaker", None)
        else:
            sys.modules["speaker"] = saved_speaker
    lock = [f for f in frames if f.get("status") == "security_locked"]
    unlock = [f for f in frames if f.get("status") == "online"]
    check(len(lock) == 1 and lock[0].get("is_proactive") and "unlock" not in lock[0],
          f"the absence lock frame is proactive and unmarked ({lock})")
    check(len(unlock) == 1 and unlock[0].get("unlock") is True and unlock[0].get("is_proactive"),
          f"the return frame is marked unlock: True ({unlock})")
    greet = [e for e in bus.of(Ev.STIMULUS) if e.payload.get("kind") == "greeting"]
    check(len(greet) == 1, "and the return greeting is a stimulus for the orchestrator")


def t_hud_lets_only_that_frame_lift_a_proactive_lock():
    src = (HERE.parent / "jarvis-frontend" / "src" / "App.jsx").read_text(encoding="utf-8")
    check("const proactiveLockRef = useRef(false)" in src, "App.jsx keeps a proactive-lock ref")
    m = re.search(r"const liftsProactiveLock = ([^;]+);", src)
    check(m is not None and m.group(1).replace(" ", "") == "data.unlock===true&&proactiveLockRef.current",
          f"liftsProactiveLock needs the unlock marker AND a proactive lock ({m and m.group(1)})")
    gate_at = src.find("if (data.is_proactive")
    gate = src[gate_at:src.find("{", gate_at)]
    check("!hasWokenUpRef.current" in gate and "!isLockdownRef.current" in gate
          and "!liftsProactiveLock" in gate,
          f"the asleep gate skips exactly the unlock frame ({gate!r})")
    check(gate_at > src.find("const liftsProactiveLock"), "the marker is computed before the gate")
    body = src[gate_at:gate_at + 4000]
    lock_set = re.search(r'if \(data\.is_proactive && data\.status === "security_locked"\) \{\s*'
                         r'proactiveLockRef\.current = true;', body)
    lift = re.search(r'else if \(liftsProactiveLock && data\.status === "online"\) \{\s*'
                     r'proactiveLockRef\.current = false;\s*setHasWokenUp\(true\);', body)
    clear = re.search(r'else if \(!data\.is_proactive\) \{\s*proactiveLockRef\.current = false;', body)
    check(lock_set is not None, "a proactive security_locked frame arms the ref")
    check(lift is not None, "the unlock frame disarms it and wakes the UI back up")
    check(clear is not None, "any session frame disarms it")
    barrier = body.find('data.status.startsWith("security_")')
    check(lift is not None and barrier != -1 and body.find("setHasWokenUp(true)") > barrier,
          "the wake-up runs after the sticky security barrier, so nothing re-sleeps it")


async def _run_async():
    global _checks
    for fn in (t_barge_in_restores_the_state_outside_a_turn,
               t_greeting_waits_for_the_turn_then_speaks,
               t_greeting_that_outlives_its_ttl_is_dropped_and_logged,
               t_other_proactive_lines_stay_hud_only_mid_turn,
               t_dedup_drop_is_logged,
               t_textless_events_are_not_logged,
               t_the_214046_sequence,
               t_monitor_marks_its_unlock_frame):
        try:
            await asyncio.wait_for(fn(), 20)
        except Exception:
            _checks += 1
            _fails.append(fn.__name__)
            print(f"FAIL  {fn.__name__} raised")
            traceback.print_exc()


if __name__ == "__main__":
    for fn in (t_barge_in_is_wired_to_the_orchestrator_state,
               t_hud_lets_only_that_frame_lift_a_proactive_lock):
        try:
            fn()
        except Exception:
            _checks += 1                      # a raising test is one failed check
            _fails.append(fn.__name__)
            print(f"FAIL  {fn.__name__} raised")
            traceback.print_exc()
    asyncio.run(_run_async())
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    sys.exit(1 if _fails else 0)
