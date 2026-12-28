import modules.utf8_stdout  # noqa: F401

import asyncio
import re
import sys
import threading
import time
import traceback
from pathlib import Path

import socket_manager as sm
from modules.contracts import Ev, Priority, Source, make_event
from modules.event_bus import EventBus

passed = 0
total = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global passed, total
    total += 1
    if ok:
        passed += 1
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")


class _State:
    value = 1


class FakeWS:
    def __init__(self, stalled: bool = False, delay: float = 0.0, boom_after: int = -1) -> None:
        self.client_state = _State()
        self.sent: list = []
        self.times: list = []
        self.closed: list = []
        self.stalled = stalled
        self.delay = delay
        self.boom_after = boom_after
        self._never = asyncio.Event()

    async def send_json(self, d):
        if self.stalled:
            await self._never.wait()
        if self.boom_after >= 0 and len(self.sent) >= self.boom_after:
            raise RuntimeError("socket died")
        if self.delay:
            await asyncio.sleep(self.delay)
        self.sent.append(d)
        self.times.append(time.monotonic())

    async def close(self, code=1000):
        self.closed.append(code)


def evt(etype=Ev.AGENT_STEP, **p):
    return make_event(etype, Source.BRAIN, p)


async def settle(n: int = 20) -> None:
    for _ in range(n):
        await asyncio.sleep(0)
    await asyncio.sleep(0.01)


async def t_stalled_vs_healthy():
    sm._reset_for_tests()
    sm.set_app_loop(asyncio.get_running_loop())
    stalled, healthy = FakeWS(stalled=True), FakeWS()
    sm.register_client(stalled)
    sm.register_client(healthy)
    worst_backlog = 0                  # lag in loop yields, immune to timer noise
    for i in range(1000):
        await sm.broadcast(evt(i=i))
        await asyncio.sleep(0)
        if i >= 2:
            worst_backlog = max(worst_backlog, (i + 1) - len(healthy.sent))
    await settle()
    got = [f["p"]["i"] for f in healthy.sent]
    check("healthy receives all 1000 in order", got == list(range(1000)), f"n={len(got)}")
    check("healthy never more than 2 frames behind the publisher (stalled peer present)",
          worst_backlog <= 2, f"worst={worst_backlog}")
    check("stalled client closed with 1013", stalled.closed == [1013], str(stalled.closed))
    check("stalled client unregistered", sm.hub_stats()["clients"] == 1)
    check("closed_slow counted", sm.hub_stats()["closed_slow"] == 1)


async def t_coalesce_overflow():
    sm._reset_for_tests()
    sm.set_app_loop(asyncio.get_running_loop())
    stalled = FakeWS(stalled=True)
    sm.register_client(stalled)
    for i in range(300):
        await sm.broadcast(make_event(Ev.GESTURE_CURSOR, Source.GESTURE, {"x": 0.1, "y": 0.2, "i": i}))
        await asyncio.sleep(0)
    await settle()
    st = sm.hub_stats()
    check("coalescable overflow does not close", stalled.closed == [] and st["clients"] == 1,
          str(stalled.closed))
    check("coalesced_dropped > 0", st["coalesced_dropped"] > 0, str(st))
    check("closed_slow stays 0", st["closed_slow"] == 0)


async def t_order_cseq():
    sm._reset_for_tests()
    loop = asyncio.get_running_loop()
    sm.set_app_loop(loop)
    bus = EventBus(loop)
    try:
        sm.attach_bus(bus)
        a, b = FakeWS(), FakeWS(delay=0.0005)
        sm.register_client(a)
        sm.register_client(b)
        for i in range(60):
            bus.publish(evt(i=i))
            if i % 7 == 0:
                await asyncio.sleep(0)
        for _ in range(300):
            if len(b.sent) >= 60:
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        for name, w in (("A", a), ("B", b)):
            seqs = [f["seq"] for f in w.sent]
            cs = [f["cseq"] for f in w.sent]
            check(f"{name} frames in seq order", len(seqs) == 60 and seqs == sorted(seqs), str(len(seqs)))
            check(f"{name} cseq 1..N contiguous", cs == list(range(1, len(cs) + 1)))
    finally:
        await bus.close()


async def t_captions():
    sm._reset_for_tests()
    loop = asyncio.get_running_loop()
    sm.set_app_loop(loop)
    bus = EventBus(loop)
    try:
        sm.attach_bus(bus)
        a, b = FakeWS(), FakeWS()
        sm.register_client(a)
        sm.register_client(b)
        sm.set_captions(a, True)
        sm.set_captions(b, False)
        for i in range(5):
            bus.publish(make_event(Ev.VOICE_PARTIAL, Source.VOICE, {"text": f"p{i}"}))
            bus.publish(evt(i=i))
        await asyncio.sleep(0.1)
        check("captions-on gets 10", len(a.sent) == 10, str(len(a.sent)))
        check("captions-off gets 5", len(b.sent) == 5, str(len(b.sent)))
        check("both cseq contiguous",
              [f["cseq"] for f in a.sent] == list(range(1, 11))
              and [f["cseq"] for f in b.sent] == list(range(1, 6)))
        check("seq gaps allowed on filtered client",
              any(b.sent[k + 1]["seq"] - b.sent[k]["seq"] > 1 for k in range(4)))
    finally:
        await bus.close()


LEGACY = [
    {"status": "listening", "message": "Listening..."},
    {"type": "gesture_state", "state": "active", "pose": "pinch"},
    {"type": "agent_step", "step": 1},
    {"type": "ui_state", "widgets": []},
    {"status": "sync", "type": "weather", "data": {"temp": 30}},
    {"foo": 1},
]


async def t_legacy():
    for use_bus in (False, True):
        sm._reset_for_tests()
        loop = asyncio.get_running_loop()
        sm.set_app_loop(loop)
        bus = EventBus(loop) if use_bus else None
        try:
            if bus:
                sm.attach_bus(bus)
            w = FakeWS()
            sm.register_client(w)
            for d in LEGACY:
                await sm.send_ui_update(dict(d))
            await asyncio.sleep(0.1)
            tag = "bus" if use_bus else "direct"
            check(f"legacy {tag}: all 6 delivered", len(w.sent) == 6, str(len(w.sent)))
            for d, f in zip(LEGACY, w.sent):
                ok = all(f.get(k) == v for k, v in d.items()) and "ev" in f and "seq" in f and "cseq" in f
                check(f"legacy {tag}: round-trip {sorted(d)}", ok, str(f))
        finally:
            if bus:
                await bus.close()


async def t_threads():
    sm._reset_for_tests()
    loop = asyncio.get_running_loop()
    sm.set_app_loop(loop)
    w = FakeWS()
    sm.register_client(w)
    await asyncio.to_thread(sm.schedule_ui_update, {"status": "x", "message": "from thread"})
    await asyncio.sleep(0.1)
    check("schedule_ui_update (no bus) from thread delivers",
          len(w.sent) == 1 and w.sent[0]["message"] == "from thread", str(w.sent))
    bus = EventBus(loop)
    detach = None
    try:
        detach = sm.attach_bus(bus)
        await asyncio.to_thread(sm.schedule_ui_update, {"type": "agent_step", "step": 9})
        await asyncio.sleep(0.1)
        check("schedule_ui_update (bus) from thread delivers",
              len(w.sent) == 2 and w.sent[1]["step"] == 9, str(w.sent))
    finally:
        if detach:
            detach()
        await bus.close()
    # register from a worker thread
    w2 = FakeWS()
    await asyncio.to_thread(sm.register_client, w2)
    await sm.send_ui_update({"status": "y"})
    await asyncio.sleep(0.1)
    check("register_client from thread gets a writer", len(w2.sent) >= 1)
    sm._reset_for_tests()
    w3 = FakeWS()
    sm.register_client(w3)
    try:
        await asyncio.to_thread(sm.schedule_ui_update, {"status": "z"})
        ok = True
    except Exception:  # noqa: BLE001
        ok = False
    await asyncio.sleep(0.05)
    check("no loop set: no raise, no delivery", ok and w3.sent == [])


async def t_failures():
    sm._reset_for_tests()
    sm.set_app_loop(asyncio.get_running_loop())
    bad, good = FakeWS(boom_after=0), FakeWS()
    sm.register_client(bad)
    sm.register_client(good)
    for i in range(3):
        await sm.send_ui_update({"status": "s", "i": i})
        await asyncio.sleep(0.02)
    check("raising client unregistered", sm.hub_stats()["clients"] == 1)
    check("other client unaffected", [f["i"] for f in good.sent] == [0, 1, 2])
    try:
        for junk in (None, 5, "str", [1]):
            await sm.send_ui_update(junk)  # type: ignore[arg-type]
        ok = True
    except Exception:  # noqa: BLE001
        ok = False
    check("non-dict ignored without raising", ok)
    sm.unregister_client(good)
    sm.unregister_client(good)
    check("unregister idempotent", sm.hub_stats()["clients"] == 0)


async def t_stimulus_hud_frames():
    """Orchestrator -> bus -> socket fan-out -> what the client receives, for the
    stimulus -> toast path. The reducer keys a toast on `frame.corr ?? frame.id`
    (brain.stimulus) / `frame.corr` (sys.alert); one stimulus must map to one key."""
    from modules.contracts import AlertPayload, StimulusPayload, VoiceState
    from modules.orchestrator import Orchestrator
    sm._reset_for_tests()
    loop = asyncio.get_running_loop()
    sm.set_app_loop(loop)
    bus = EventBus(loop)
    spoken: list = []

    async def speak(text):
        spoken.append(text)

    orch = Orchestrator(bus, speak=speak)
    task = asyncio.create_task(orch.run())
    detach = sm.attach_bus(bus)
    w = FakeWS()
    sm.register_client(w)

    def stim(say, hud=None, key=None, kind="proactive"):
        s = StimulusPayload(kind=kind, say=say,
                            hud=AlertPayload(level="warn", title="T-" + say, message=say) if hud else None)
        return make_event(Ev.STIMULUS, Source.SYSTEM, s, priority=Priority.TASK, dedup_key=key)

    def toast_keys():
        keys = []
        for f in w.sent:
            if f.get("ev") == "brain.stimulus" and (f.get("p") or {}).get("hud"):
                keys.append(f.get("corr") or f.get("id"))
            elif f.get("ev") == "sys.alert":
                keys.append(f.get("corr"))
        return keys

    try:
        await orch.set_voice_state(VoiceState.LISTENING)
        await settle()
        w.sent.clear()
        shown = stim("shown with hud", hud=True, key="k1")
        bus.publish(shown)
        await asyncio.sleep(0.2)
        st = [f for f in w.sent if f.get("ev") == "brain.stimulus"]
        al = [f for f in w.sent if f.get("ev") == "sys.alert"]
        check("SHOWn stimulus reaches the client as brain.stimulus with nested hud",
              len(st) == 1 and st[0]["p"]["hud"]["title"] == "T-shown with hud"
              and st[0]["p"]["hud"]["level"] == "warn", str(st))
        check("SHOWn stimulus is re-emitted once as sys.alert", len(al) == 1, str(al))
        check("sys.alert wire carries level/title/message/dismiss_after_s",
              bool(al) and all(k in al[0]["p"] for k in ("level", "title", "message", "dismiss_after_s")))
        check("sys.alert corr is the stimulus' key (its id when it had no corr)",
              bool(al) and bool(st) and al[0]["corr"] == (st[0].get("corr") or st[0]["id"]))
        check("a SHOWn stimulus is exactly one toast key", len(set(toast_keys())) == 1, str(toast_keys()))
        check("a SHOWn stimulus is not spoken", spoken == [])
        # no hud, still SHOWn (busy) -> says it on the HUD once
        w.sent.clear()
        bus.publish(stim("shown no hud", key="k2"))
        await asyncio.sleep(0.2)
        check("SHOWn stimulus without hud still produces one sys.alert",
              len([f for f in w.sent if f.get("ev") == "sys.alert"]) == 1 and len(toast_keys()) == 1)
        # SPOKEN with hud: toast from brain.stimulus alone, and it is spoken
        await orch.set_voice_state(VoiceState.STANDBY)
        await settle()
        w.sent.clear()
        bus.publish(stim("spoken with hud", hud=True, key="k3"))
        await asyncio.sleep(0.2)
        check("SPOKEN stimulus with hud shows exactly one toast", len(toast_keys()) == 1, str(toast_keys()))
        check("SPOKEN stimulus was spoken, no sys.alert re-emit",
              spoken == ["spoken with hud"] and not [f for f in w.sent if f.get("ev") == "sys.alert"], str(spoken))
        # neither hud nor SHOW: nothing for the HUD
        w.sent.clear()
        bus.publish(stim("spoken no hud", key="k4"))
        await asyncio.sleep(0.2)
        check("spoken stimulus with no hud shows nothing", toast_keys() == [], str(toast_keys()))
        check("...but is still spoken", spoken[-1] == "spoken no hud")
        # a reminder waits for his turn to end (M3A): on the HUD at once, said afterwards
        await orch.set_voice_state(VoiceState.LISTENING)
        await settle()
        w.sent.clear()
        bus.publish(stim("reminder", hud=True, key="k5", kind="reminder"))
        await asyncio.sleep(0.2)
        check("a reminder that waits is already on the HUD, unspoken",
              len(toast_keys()) == 1 and spoken[-1] != "reminder", str(toast_keys()))
        await orch.set_voice_state(VoiceState.STANDBY)
        await orch.tick()
        await asyncio.sleep(0.2)
        check("...then it is said, and the toast is still one",
              spoken[-1] == "reminder" and len(set(toast_keys())) == 1, str((spoken, toast_keys())))
    finally:
        orch.stop()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        detach()
        await bus.close()
        sm._reset_for_tests()


def t_source_pins():
    src = (Path(__file__).parent / "socket_manager.py").read_text(encoding="utf-8")
    check("no time.sleep", "time.sleep" not in src)
    check("no os.getenv", "os.getenv" not in src and "os.environ" not in src)
    check("send_json appears once", len(re.findall(r"\.send_json\(", src)) == 1)


def run(coro_fn):
    try:
        asyncio.run(coro_fn())
    except Exception:  # noqa: BLE001
        traceback.print_exc(file=sys.stdout)
        check(f"{coro_fn.__name__} did not crash", False)


if __name__ == "__main__":
    for fn in (t_stalled_vs_healthy, t_coalesce_overflow, t_order_cseq, t_captions,
               t_legacy, t_threads, t_failures, t_stimulus_hud_frames):
        print(fn.__name__)
        run(fn)
    try:
        t_source_pins()
    except Exception:  # noqa: BLE001
        traceback.print_exc(file=sys.stdout)
        check("source pins did not crash", False)
    print(f"{passed}/{total} passed.")
    sys.exit(0 if passed == total else 1)
