import modules.utf8_stdout  # noqa: F401
import ast
import asyncio
import pathlib
import sys
import traceback

from modules import orchestrator as orch_mod
from modules import owner_notify
from modules import event_bus as eb
from modules.contracts import Ev, Priority, Source, StimulusPayload, VoiceState, make_event
from modules.orchestrator import Floor, Orchestrator, decide

passed = 0
total = 0


def check(name, cond, detail=""):
    global passed, total
    total += 1
    if cond:
        passed += 1
    else:
        print(f"FAILED: {name} {detail}")


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


class FakeBus:
    def __init__(self):
        self.events = []

    def publish(self, e):
        self.events.append(e)
        return e


def stim(pri, say="hello", **kw):
    payload = kw.pop("payload", None) or StimulusPayload(kind="t", say=say).model_dump()
    evt = make_event(Ev.STIMULUS, Source.SYSTEM, payload, priority=pri, **kw)
    return evt.model_copy(update={"mono": 0.0})   # fake-clock epoch


def mk(clock=None, **kw):
    clock = clock or Clock()
    bus = FakeBus()
    spoken, order = [], []

    async def speak(text):
        order.append(("speak", text))
        spoken.append((text, clock.t))

    def cancel(reason):
        order.append(("cancel", reason))

    o = Orchestrator(bus, speak=speak, cancel_all=cancel, clock=clock, **kw)
    return o, bus, spoken, order, clock


P = Priority
V = VoiceState
FL = Floor("x", P.TASK, 0.0)
EXPECT = {
    # priority: (LISTENING, THINKING, SPEAKING+floor, STANDBY, LOCKDOWN)
    P.SAFETY: ("PREEMPT", "PREEMPT", "PREEMPT", "SPEAK", "SPEAK"),
    P.USER: ("SHOW", "SHOW", "DEFER", "SPEAK", "SPEAK"),
    P.CONFIRM: ("SPEAK", "SPEAK", "DEFER", "SPEAK", "SPEAK"),
    P.TASK: ("SHOW", "SHOW", "DEFER", "SPEAK", "SHOW"),
    P.PROACTIVE: ("SHOW", "SHOW", "DEFER", "SPEAK", "SHOW"),
    P.AMBIENT: ("DROP",) * 5,
}


def t_table():
    states = [(V.LISTENING, None), (V.THINKING, None), (V.SPEAKING, FL), (V.STANDBY, None), (V.LOCKDOWN, None)]
    for pri, row in EXPECT.items():
        for (st, fl), want in zip(states, row):
            got = decide(stim(pri), st, fl)
            check(f"table {pri.name} x {st.value}", got == want, f"{got}!={want}")
    check("floor-held in STANDBY counts as speaking", decide(stim(P.PROACTIVE), V.STANDBY, FL) == "DEFER")


def t_barge():
    check("USER speaking barge_in -> PREEMPT",
          decide(stim(P.USER, payload={"barge_in": True}), V.SPEAKING, FL) == "PREEMPT")
    check("USER speaking no barge_in -> DEFER", decide(stim(P.USER), V.SPEAKING, FL) == "DEFER")


async def t_expired():
    o, bus, spoken, order, clk = mk()
    e = stim(P.PROACTIVE, ttl_s=1)
    clk.t = 2.0
    v = await o.handle(e)
    check("expired -> DROP", v == "DROP" and not spoken)


async def t_dedup():
    o, bus, spoken, order, clk = mk()
    await o.handle(stim(P.PROACTIVE, dedup_key="k"))
    await o.handle(stim(P.PROACTIVE, dedup_key="k"))
    check("dedup within cooldown spoken once", len(spoken) == 1)
    clk.t = 301.0
    await o.handle(stim(P.PROACTIVE, dedup_key="k"))
    check("spoken again after cooldown", len(spoken) == 2)


async def t_preempt_order():
    o, bus, spoken, order, clk = mk()
    await o.request_floor(stim(P.PROACTIVE))
    await o.set_voice_state(V.SPEAKING)
    v = await o.handle(stim(P.SAFETY, say="INTRUDER"))
    check("SAFETY PREEMPT", v == "PREEMPT")
    check("cancel before speak", order[:2] == [("cancel", "preempt"), ("speak", "INTRUDER")], str(order))
    check("floor released after speak", o.floor() is None)


async def t_defer():
    o, bus, spoken, order, clk = mk()
    e0 = stim(P.TASK)
    await o.request_floor(e0)
    v = await o.handle(stim(P.PROACTIVE, say="later"))
    check("DEFER while floor held", v == "DEFER" and not spoken and o.pending() == 1)
    o.release_floor(e0.corr or e0.id)
    await asyncio.sleep(0.05)
    check("spoken on release", [s[0] for s in spoken] == ["later"], str(spoken))
    # ttl lapses before release
    o2, _, spoken2, _, clk2 = mk()
    e1 = stim(P.TASK)
    await o2.request_floor(e1)
    await o2.handle(stim(P.PROACTIVE, say="stale"))
    clk2.t = 31.0  # default proactive defer ttl is 30 s
    o2.release_floor(e1.corr or e1.id)
    await asyncio.sleep(0.05)
    check("expired deferred dropped", not spoken2 and o2.pending() == 0)


async def t_watchdog():
    o, bus, spoken, order, clk = mk()
    await o.request_floor(stim(P.TASK))
    clk.t = 61.0
    await o.tick()
    check("watchdog released floor", o.floor() is None)


async def t_guard():
    orig = orch_mod.guard_spoken
    orch_mod.guard_spoken = lambda text, fallback=None: text.upper()
    try:
        o, bus, spoken, order, clk = mk()
        await o.handle(stim(P.PROACTIVE, say="quiet please"))
        check("speak receives guarded text", spoken and spoken[0][0] == "QUIET PLEASE", str(spoken))
        orch_mod.guard_spoken = None
        o, bus, spoken, order, clk = mk()
        v = await o.handle(stim(P.PROACTIVE, say="x"))
        check("no guard -> never speak, SHOW", v == "SHOW" and not spoken)
    finally:
        orch_mod.guard_spoken = orig


async def t_show():
    o, bus, spoken, order, clk = mk()
    await o.set_voice_state(V.LISTENING)
    st = [e for e in bus.events if e.type == Ev.VOICE_STATE]
    check("voice state published with prev", len(st) == 1 and st[0].payload["prev"] == "STANDBY"
          and st[0].payload["state"] == "LISTENING")
    bus.events.clear()
    v = await o.handle(stim(P.TASK, say="done"))
    alerts = [e for e in bus.events if e.type == Ev.SYS_ALERT]
    check("SHOW publishes HUD alert", v == "SHOW" and len(alerts) == 1 and alerts[0].priority == P.AMBIENT)
    se = stim(P.TASK, say="keyed")
    bus.events.clear()
    await o.handle(se)
    al2 = [e for e in bus.events if e.type == Ev.SYS_ALERT]
    check("SHOW alert carries the stimulus id as corr (HUD de-dup key)",
          len(al2) == 1 and al2[0].corr == se.id, str([e.corr for e in al2]))
    se2 = stim(P.TASK, say="with corr", corr="turn-7")
    bus.events.clear()
    await o.handle(se2)
    check("SHOW alert keeps an existing corr",
          [e.corr for e in bus.events if e.type == Ev.SYS_ALERT] == ["turn-7"])


async def t_user_forward():
    got = []
    o, bus, spoken, order, clk = mk(on_user=lambda e: got.append(e))
    await o.set_voice_state(V.THINKING)
    ue = make_event(Ev.VOICE_FINAL, Source.SYSTEM, {"text": "hi"}, priority=P.USER)
    v = await o.handle(ue)
    check("USER busy -> SHOW + forwarded", v == "SHOW" and got == [ue] and not spoken)


async def t_run():
    clk = Clock()
    bus = eb.EventBus(asyncio.get_running_loop())
    spoken = []
    calls = {"n": 0}

    async def speak(text):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("tts down")
        spoken.append(text)

    o = Orchestrator(bus, speak=speak, clock=clk)
    task = asyncio.create_task(o.run())
    try:
        bus.publish(stim(P.TASK, say="first"))
        await asyncio.sleep(0.15)
        bus.publish(stim(P.TASK, say="second"))
        await asyncio.sleep(0.15)
        check("run survives raising speak", spoken == ["second"], str(spoken))
        check("floor free after exception", o.floor() is None)
        e = stim(P.TASK)
        await o.request_floor(e)
        bus.publish(make_event(Ev.SPEECH_END, Source.SYSTEM, {"utterance_id": e.corr or e.id}))
        await asyncio.sleep(0.1)
        check("SPEECH_END releases floor", o.floor() is None)
    finally:
        o.stop()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await bus.close()


async def t_owner_notify():
    saved = (owner_notify._broadcast_fn, owner_notify._speak_fn, eb._BUS)
    try:
        calls = []

        async def fake_speak(t):
            calls.append(t)

        owner_notify._broadcast_fn = None
        owner_notify._speak_fn = fake_speak
        bus = eb.EventBus(asyncio.get_running_loop())
        eb.set_bus(bus)
        seen = []

        async def h(evt):
            seen.append(evt)

        bus.subscribe(Ev.STIMULUS, h, name="t")
        rep = await owner_notify.notify_owner("ram high", speak=True, phone=False)
        await asyncio.sleep(0.1)
        check("bus set: no _speak_fn call", calls == [])
        check("bus set: one stimulus say=message", len(seen) == 1 and seen[0].payload["say"] == "ram high"
              and seen[0].priority == P.PROACTIVE, str(seen))
        check("bus set: report tts True", rep["tts"] is True)
        await owner_notify.notify_owner("intruder", speak=True, phone=False, priority=P.SAFETY)
        await asyncio.sleep(0.1)
        check("priority kwarg honoured", seen[-1].priority == P.SAFETY)
        await bus.close()
        eb.set_bus(None)
        rep = await owner_notify.notify_owner("ram high", speak=True, phone=False)
        check("no bus: old _speak_fn path", calls == ["ram high"] and rep["tts"] is True)
    finally:
        owner_notify._broadcast_fn, owner_notify._speak_fn = saved[0], saved[1]
        eb.set_bus(saved[2])


def t_ast():
    src = pathlib.Path(__file__).with_name("main.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    ok = False
    for n in ast.walk(tree):
        if isinstance(n, ast.AsyncFunctionDef) and n.name == "lifespan":
            ok = any(isinstance(c, ast.Call) and getattr(c.func, "id", "") == "Orchestrator"
                     for c in ast.walk(n))
    check("lifespan references Orchestrator(", ok)


async def amain():
    for name, fn in [("table", t_table), ("barge", t_barge), ("expired", t_expired), ("dedup", t_dedup),
                     ("preempt", t_preempt_order), ("defer", t_defer), ("watchdog", t_watchdog),
                     ("guard", t_guard), ("show", t_show), ("user_forward", t_user_forward),
                     ("run", t_run), ("owner_notify", t_owner_notify), ("ast", t_ast)]:
        try:
            r = fn()
            if asyncio.iscoroutine(r):
                await asyncio.wait_for(r, 20)
        except BaseException:  # noqa: BLE001
            check(f"group {name} no exception", False, "\n" + traceback.format_exc())


if __name__ == "__main__":
    try:
        asyncio.run(amain())
    except BaseException:  # noqa: BLE001
        check("harness crashed", False, traceback.format_exc())
    print(f"{passed}/{total} passed.")
    sys.exit(0 if passed == total else 1)
