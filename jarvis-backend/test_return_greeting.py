import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_return_greeting.py - he comes back, and JARVIS greets him and unlocks
within seconds, once.

WHY THIS EXISTS
---------------
WP-4.8 run 000541, Step 10. The return greeting was spoken about 10 s after he
sat down, and the HUD's SECURITY_LOCKED state was never checked. Three causes:

  * Ambient vision polled an empty room every 10 s (idle_interval), even
    while user_absent was set.
  * The first frame of a return often cannot name him. The "arrived" event
    then carries no identity, and background_monitor ignored the "identified"
    that followed. Only the 60 s poller could unlock the HUD and say "welcome
    back".
  * Nothing in the log marked the return, so the delay could not be measured.

Now:
  * While user_absent is set, the room is polled every 2 s.
  * Ambient vision prints `[PRESENCE] <who> returned ...` when he is named.
  * An "identified" after an unnamed arrival counts as a return. If the
    absence lock is up, the event path sends unlock: True, says the welcome
    line, and clears was_absent, so the 60 s poll has nothing left to do.

Fakes only: no camera, no speaker, no network. Settings are kept off .env.
"""
import ast
import asyncio
import contextlib
import io
import sys
import traceback
import types
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from modules import config as _config  # noqa: E402

_config.Settings.model_config["env_file"] = None      # never parse the desk's .env
_config.get_settings.cache_clear()

# background_monitor imports sensors, which calls load_dotenv(override=True)
# at import. Stub it for the import, so the desk's .env is never read.
_real_dotenv = sys.modules.get("dotenv")
sys.modules["dotenv"] = types.SimpleNamespace(load_dotenv=lambda *a, **k: False)
try:
    import ambient_vision as av  # noqa: E402
    import background_monitor as bm  # noqa: E402
finally:
    if _real_dotenv is not None:
        sys.modules["dotenv"] = _real_dotenv
    else:
        sys.modules.pop("dotenv", None)
from modules import absence_lock  # noqa: E402
from modules.contracts import DemandTier, Ev, Source, VoiceState, make_event  # noqa: E402

_checks = 0
_fails: list[str] = []
WELCOME_KAUSTAV = ("Welcome back, sir. I've been keeping the systems secure in your "
                   "absence. Unlocking the interface now.")


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")
    else:
        print(f"PASS  {label}")


# ── ambient vision: 2 s while away, and a return line ───────────────────────
@contextlib.contextmanager
def absent(flag):
    saved = av.shared_optical_cache.get("user_absent")
    av._swap_cache({**av.shared_optical_cache, "user_absent": flag})
    try:
        yield
    finally:
        av._swap_cache({**av.shared_optical_cache, "user_absent": saved})


def test_an_away_owner_is_watched_every_2_s():
    d = av.AmbientVisionDaemon(interval=6.0)
    d.no_person_streak = 3
    with absent(True):
        away = d._target_fps()
        d._tier = DemandTier.OFF
        off = d._target_fps()
        d._tier = DemandTier.WATCH
    with absent(False):
        empty = d._target_fps()
    check(abs(away - 0.5) < 1e-9, f"user_absent: one look every 2 s ({away} fps)")
    check(abs(empty - 0.1) < 1e-9, f"an empty room with nobody away: 10 s as before ({empty} fps)")
    check(off == 0.0, "the OFF tier stays off")


def _transition(d, people, now):
    d.no_person_streak = 0 if people else 3
    d._presence_transitions(set(people), len(people), 0.9 if people else 0.0, False, False, now)


def test_a_return_named_late_logs_one_presence_line():
    sent = []
    d = av.AmbientVisionDaemon(interval=6.0, publish=sent.append)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        _transition(d, {"KAUSTAV"}, 100.0)                # first sighting: not a return
        _transition(d, set(), 110.0)                       # left
        _transition(d, {"Unknown Person"}, 160.0)          # back, face not yet named
        first = buf.getvalue()
        _transition(d, {"KAUSTAV"}, 162.0)                 # named
    lines = [l for l in buf.getvalue().splitlines() if l.startswith("[PRESENCE]")]
    events = [(e.payload.get("event"), e.payload.get("identity")) for e in sent
              if e.type == Ev.VISION_PRESENCE]
    check(events == [("arrived", "KAUSTAV"), ("left", None), ("arrived", None),
                     ("identified", "KAUSTAV")], f"the presence events are unchanged ({events})")
    check("[PRESENCE]" not in first, "no return line before he is named")
    check(len(lines) == 1 and "KAUSTAV returned (via identified) after 50.0 s away at " in lines[0],
          f"one return line when he is named ({lines})")


def test_a_return_named_at_once_logs_via_arrived():
    d = av.AmbientVisionDaemon(interval=6.0, publish=lambda e: None)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        _transition(d, {"KAUSTAV"}, 100.0)
        _transition(d, set(), 110.0)
        _transition(d, {"KAUSTAV"}, 140.0)
    lines = [l for l in buf.getvalue().splitlines() if l.startswith("[PRESENCE]")]
    check(len(lines) == 1 and "KAUSTAV returned (via arrived) after 30.0 s away" in lines[0],
          f"a named arrival logs its return ({lines})")


# ── background_monitor: the event path greets and unlocks ───────────────────
class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class FakeBus:
    def __init__(self):
        self.events, self.handlers = [], {}

    def publish(self, e):
        self.events.append(e)
        return e

    def subscribe(self, pattern, handler, *, name, **kw):
        self.handlers[pattern] = handler
        return lambda: self.handlers.pop(pattern, None)

    async def fire(self, evt):
        await self.handlers[evt.type](evt)

    def of(self, ev):
        return [e for e in self.events if e.type == ev]


class FakeOrch:
    def __init__(self, state=VoiceState.STANDBY):
        self.state = state

    def voice_state(self):
        return self.state


SETTINGS = types.SimpleNamespace(jarvis_greet_after_s=600.0, jarvis_greet_cooldown_s=1800.0)


def presence(identity, event="arrived", away_s=45.0):
    return make_event(Ev.VISION_PRESENCE, Source.VISION,
                      {"event": event, "identity": identity, "people": 1, "away_s": away_s})


def mk(state=VoiceState.STANDBY, locked=True):
    clock, bus, orch, sent = Clock(), FakeBus(), FakeOrch(state), []

    async def broadcast(payload):
        sent.append(payload)

    async def speak(text):
        pass

    agent = bm.ProactiveAgent(broadcast, speak, None, clock=clock, settings_fn=lambda: SETTINGS,
                              queue_results_fn=lambda: [], top_process_fn=lambda kind: None,
                              lock=absence_lock.AbsenceLock(code_fn=lambda: "a code", never_fn=lambda: False))
    agent.attach(bus, orch)
    if locked:
        agent._lock.arm()
        agent.was_absent = agent.absence_notified = True
    return agent, bus, orch, clock, sent


def run(coro):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        asyncio.run(coro)
    return buf.getvalue()


def _greetings(bus):
    return [e.payload.get("say") for e in bus.of(Ev.STIMULUS) if e.payload.get("kind") == "greeting"]


def test_identified_after_an_unnamed_arrival_unlocks_at_once():
    agent, bus, orch, clock, sent = mk()

    async def go():
        await bus.fire(presence(None))
        go.before = (list(sent), _greetings(bus))
        clock.t += 1.5
        await bus.fire(presence("KAUSTAV", event="identified"))
    out = run(go())
    check(go.before == ([], []), f"nothing happens on the unnamed arrival ({go.before})")
    check([s.get("unlock") for s in sent] == [True] and sent[0].get("status") == "online",
          f"the event path sends unlock: True ({sent})")
    check(_greetings(bus) == [WELCOME_KAUSTAV], f"and says the welcome-back line ({_greetings(bus)})")
    check(agent.was_absent is False and agent.absence_notified is False,
          "was_absent and absence_notified are cleared")
    check("[PRESENCE] return greeting + unlock sent for KAUSTAV (via identified) at " in out,
          "the greeting is logged for the latency measurement")


def test_it_happens_once():
    agent, bus, orch, clock, sent = mk()

    async def go():
        await bus.fire(presence(None))
        await bus.fire(presence("KAUSTAV", event="identified"))
        await bus.fire(presence("KAUSTAV", event="identified"))
        await bus.fire(presence("KAUSTAV"))
    run(go())
    check(len(sent) == 1 and len(_greetings(bus)) == 1,
          f"one unlock and one greeting, however many events follow ({len(sent)}, {_greetings(bus)})")


def test_a_named_arrival_to_the_lock_unlocks_without_a_second_greeting():
    agent, bus, orch, clock, sent = mk()
    run(bus.fire(presence("KAUSTAV", away_s=700.0)))
    check([s.get("unlock") for s in sent] == [True] and _greetings(bus) == [WELCOME_KAUSTAV],
          f"unlock plus the welcome-back line only ({sent}, {_greetings(bus)})")


def test_without_the_lock_a_late_name_is_an_ordinary_return():
    agent, bus, orch, clock, sent = mk(locked=False)

    async def go():
        await bus.fire(presence(None, away_s=700.0))
        await bus.fire(presence("KAUSTAV", event="identified"))
    run(go())
    check(sent == [] and len(_greetings(bus)) == 1 and _greetings(bus)[0] in bm.GREETING_LINES,
          f"no unlock, one ordinary greeting ({sent}, {_greetings(bus)})")
    agent, bus, orch, clock, sent = mk(locked=False)

    async def short():
        await bus.fire(presence(None, away_s=45.0))
        await bus.fire(presence("KAUSTAV", event="identified"))
    run(short())
    check(_greetings(bus) == [], "a short absence is still not greeted")


def test_the_guards_hold():
    agent, bus, orch, clock, sent = mk()

    async def stranger():
        await bus.fire(presence(None))
        await bus.fire(presence("stranger", event="identified"))
    run(stranger())
    check(sent == [] and agent.was_absent is True, "a stranger's name unlocks nothing")

    agent, bus, orch, clock, sent = mk(state=VoiceState.OFFLINE)

    async def offline():
        await bus.fire(presence(None))
        await bus.fire(presence("KAUSTAV", event="identified"))
    run(offline())
    check(sent == [] and agent.was_absent is True and _greetings(bus) == [],
          "standby: the HUD wakes, nothing unlocks")

    agent, bus, orch, clock, sent = mk()

    async def stale():
        await bus.fire(presence(None))
        clock.t += bm.RETURN_IDENTIFY_WINDOW_S + 1
        await bus.fire(presence("KAUSTAV", event="identified"))
    run(stale())
    check(sent == [], "an identification long after the arrival is not a return")

    agent, bus, orch, clock, sent = mk()

    async def left():
        await bus.fire(presence(None))
        await bus.fire(make_event(Ev.VISION_PRESENCE, Source.VISION, {"event": "left", "people": 0}))
        await bus.fire(presence("KAUSTAV", event="identified"))
    run(left())
    check(sent == [], "a 'left' cancels the pending arrival")

    agent, bus, orch, clock, sent = mk(locked=False)
    run(bus.fire(presence("KAUSTAV", event="identified")))
    check(sent == [] and _greetings(bus) == [], "an identified with no arrival before it greets nobody")


def test_the_poll_shares_the_one_welcome_back():
    tree = ast.parse((HERE / "background_monitor.py").read_text(encoding="utf-8"))
    calls, strings = [], []
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "_check_cycle":
            for sub in ast.walk(node):
                if (isinstance(sub, ast.Call) and getattr(sub.func, "attr", None) == "_welcome_back"):
                    calls.append([kw.value.value for kw in sub.keywords if kw.arg == "via"])
                if isinstance(sub, ast.Constant) and isinstance(sub.value, str) \
                        and "Unlocking the interface" in sub.value:
                    strings.append(sub.value)
    check(calls == [["poll"]] and strings == [],
          f"the 60 s poll greets through _welcome_back, never with its own copy ({calls}, {strings})")


if __name__ == "__main__":
    tests = sorted(((n, f) for n, f in globals().items()
                    if n.startswith("test_") and callable(f)),
                   key=lambda nf: nf[1].__code__.co_firstlineno)
    for name, fn in tests:
        try:
            fn()
        except Exception:
            _checks += 1                     # a raising test is one failed check
            _fails.append(name)
            print(f"FAIL  {name} raised")
            traceback.print_exc()
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    sys.exit(1 if _fails else 0)
