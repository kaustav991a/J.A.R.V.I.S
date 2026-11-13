import modules.utf8_stdout  # noqa: F401  -- must be first
import asyncio
import json
import os
import sys
import threading
import time
import traceback
from pathlib import Path

_ENV_BACKUP = dict(os.environ)
os.environ["JARVIS_LOG_JSONL"] = "false"

from modules.config import get_settings  # noqa: E402

get_settings.cache_clear()

import modules.event_bus as event_bus_mod  # noqa: E402
from modules.contracts import (  # noqa: E402
    Ev, GestureCursorPayload, Priority, Source, VoiceState, VoiceStatePayload, make_event,
)
from modules.event_bus import EventBus, get_bus, set_bus  # noqa: E402

passed = 0
total = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global passed, total
    total += 1
    if cond:
        passed += 1
        print(f"  PASS {name}")
    else:
        print(f"  FAIL {name} {detail}".rstrip())


def section(title: str, fn) -> None:
    print(f"[{title}]")
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        check(f"{title}: raised {type(exc).__name__}", False, str(exc))
        traceback.print_exc(file=sys.stdout)


def ev(t=Ev.AGENT_STEP, src=Source.BRAIN, pri=Priority.AMBIENT, **payload):
    return make_event(t, src, payload, priority=pri)


async def wait_until(pred, timeout: float = 1.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        await asyncio.sleep(0.005)
    return bool(pred())


def new_bus(**kw) -> EventBus:
    return EventBus(asyncio.get_running_loop(), **kw)


def sub_of(bus: EventBus, name: str):
    return next(s for s in bus._subs if s.name == name)


# ── groups ──────────────────────────────────────────────────────────────────
async def test_a() -> None:
    bus = new_bus()
    try:
        slow_started: list = []
        fast: list = []

        async def slow(e):
            slow_started.append(e)
            await asyncio.sleep(1.0)

        bus.subscribe(Ev.AGENT_STEP, slow, name="slow")
        bus.subscribe(Ev.AGENT_STEP, fast.append, name="fast")
        worst = 0.0
        for i in range(5):
            t0 = time.perf_counter()
            bus.publish(ev(n=i))
            worst = max(worst, time.perf_counter() - t0)
        check("B-a each publish < 5ms", worst < 0.005, f"{worst * 1000:.2f}ms")
        ok = await wait_until(lambda: len(fast) == 5, 0.1)
        check("B-a fast sub got 5 within 100ms", ok, str(len(fast)))
        check("B-a slow sub processed <= 1", len(slow_started) <= 1, str(len(slow_started)))
    finally:
        await bus.close()


async def test_b() -> None:
    bus = new_bus()
    try:
        got: list = []
        bus.subscribe(Ev.GESTURE_CURSOR, got.append, name="cur")
        n = 10000
        events = [make_event(Ev.GESTURE_CURSOR, Source.GESTURE,
                             GestureCursorPayload(x=i / n, y=0.5)) for i in range(n)]
        last_ret = None
        t0 = time.perf_counter()
        for i in range(n):
            last_ret = bus.publish(events[i])
            if i % 10 == 9:
                await asyncio.sleep(0)
                while time.perf_counter() - t0 < i / n:
                    await asyncio.sleep(0)
        await asyncio.sleep(0.2)
        seqs = [e.seq for e in got]
        check("B-b received 1..35", 1 <= len(got) <= 35, str(len(got)))
        check("B-b last x is final", bool(got) and got[-1].payload["x"] == 9999 / 10000
              and got[-1].seq > 0)
        check("B-b seqs strictly increasing", all(b > a for a, b in zip(seqs, seqs[1:])))
        st = bus.stats()
        check("B-b superseded >= 9900", st["superseded"] >= 9900, str(st["superseded"]))
        check("B-b published >= 10000", st["published"] >= 10000, str(st["published"]))
        check("B-b coalesced publish returns seq 0", last_ret is not None and last_ret.seq == 0)
    finally:
        await bus.close()


async def test_c() -> None:
    bus = new_bus()
    try:
        e1 = ev(Ev.VISION_PRESENCE, Source.VISION, Priority.PROACTIVE, event="arrived")
        e2 = ev(Ev.VOICE_FINAL, Source.VOICE, Priority.USER, text="a")
        e3 = ev(Ev.HUD_COMMAND, Source.HUD, Priority.SAFETY, cmd="stop")
        e4 = ev(Ev.VOICE_FINAL, Source.VOICE, Priority.USER, text="b")
        e5 = ev(Ev.TOOL_RESULT, Source.TOOL, Priority.TASK)
        for e in (e1, e2, e3, e4, e5,
                  ev(Ev.VOICE_FINAL, Source.VOICE, Priority.AMBIENT),
                  ev(Ev.AGENT_STEP, Source.BRAIN, Priority.USER)):
            bus.publish(e)
        order = [(await bus.next_stimulus()).id for _ in range(5)]
        check("B-c priority order 3,2,4,5,1", order == [e3.id, e2.id, e4.id, e5.id, e1.id], str(order))
        try:
            await asyncio.wait_for(bus.next_stimulus(), 0.1)
            check("B-c queue drained", False)
        except asyncio.TimeoutError:
            check("B-c queue drained", True)
        check("B-c stimulus_queued == 5", bus.stats()["stimulus_queued"] == 5,
              str(bus.stats()["stimulus_queued"]))
    finally:
        await bus.close()


async def test_c2() -> None:
    bus = new_bus(stimulus_max=3)
    try:
        for _ in range(5):
            bus.publish(ev(Ev.SYS_ALERT, Source.SYSTEM, Priority.PROACTIVE, title="x"))
        st = bus.stats()
        check("B-c2 dropped 2", st["stimulus_dropped"] == 2, str(st))
        check("B-c2 pending 3", st["stimulus_pending"] == 3, str(st))
    finally:
        await bus.close()


async def test_d() -> None:
    bus = new_bus()
    try:
        got: list = []
        bus.subscribe(Ev.AGENT_STEP, got.append, name="all", maxsize=20000)

        def producer(t: int) -> None:
            for i in range(2000):
                bus.publish_threadsafe(ev(th=t, i=i))

        threads = [threading.Thread(target=producer, args=(t,)) for t in range(8)]
        for th in threads:
            th.start()
        for th in threads:
            await asyncio.to_thread(th.join)
        ok = await wait_until(lambda: len(got) == 16000, 10.0)
        check("B-d all 16000 delivered", ok, str(len(got)))
        pairs = [(e.payload["th"], e.payload["i"]) for e in got]
        check("B-d unique pairs", len(set(pairs)) == len(pairs))
        seqs = [e.seq for e in got]
        check("B-d seq strictly increasing", all(b > a for a, b in zip(seqs, seqs[1:])))
        per_thread = {t: [i for (tt, i) in pairs if tt == t] for t in range(8)}
        check("B-d per-thread order", all(v == list(range(2000)) for v in per_thread.values()))
        check("B-d nothing dropped", bus.stats()["dropped"] == 0)
    finally:
        await bus.close()


async def test_e() -> None:
    bus = new_bus()
    try:
        peer: list = []

        def bad(e):
            raise ValueError("handler boom")

        bus.subscribe(Ev.AGENT_STEP, bad, name="bad")
        bus.subscribe(Ev.AGENT_STEP, peer.append, name="peer")
        for i in range(3):
            bus.publish(ev(i=i))
        await wait_until(lambda: len(peer) == 3 and bus.stats()["handler_errors"] == 3)
        check("B-e handler_errors == 3", bus.stats()["handler_errors"] == 3, str(bus.stats()))
        check("B-e worker survives", not sub_of(bus, "bad").task.done())
        check("B-e peer unaffected", len(peer) == 3)

        done: list = []

        def half(e):
            if e.payload["i"] % 2 == 0:
                raise ValueError("even boom")
            done.append(e.payload["i"])

        bus.subscribe(Ev.STIMULUS, half, name="half")
        before = bus.stats()["handler_errors"]
        for i in range(4):
            bus.publish(ev(Ev.STIMULUS, Source.BRAIN, i=i))
        await wait_until(lambda: len(done) == 2)
        check("B-e half-raising processed 1 and 3", done == [1, 3], str(done))
        check("B-e errors +2", bus.stats()["handler_errors"] - before == 2,
              str(bus.stats()["handler_errors"] - before))
    finally:
        await bus.close()


async def test_f() -> None:
    bus = new_bus()
    try:
        g: list = []
        a: list = []
        v: list = []
        bus.subscribe("gesture.*", g.append, name="g")
        bus.subscribe("*", a.append, name="a")
        bus.subscribe(Ev.VOICE_FINAL, v.append, name="v")
        bus.publish(ev(Ev.GESTURE_STATE, Source.GESTURE, state="idle"))
        bus.publish(ev(Ev.GESTURE_INTENT, Source.GESTURE, intent="click"))
        bus.publish(ev(Ev.VOICE_FINAL, Source.VOICE, text="x"))
        await wait_until(lambda: len(a) == 3)
        check("B-f gesture.* matches gesture events only",
              [e.type for e in g] == [Ev.GESTURE_STATE, Ev.GESTURE_INTENT], str([e.type for e in g]))
        check("B-f * gets all", len(a) == 3)
        check("B-f exact Ev", [e.type for e in v] == [Ev.VOICE_FINAL])
        for label, kw in (("gesture", dict(pattern="gesture", name="x1")),
                          ("nope.*", dict(pattern="nope.*", name="x2")),
                          ("voice.finale", dict(pattern="voice.finale", name="x3")),
                          ("duplicate name", dict(pattern="*", name="a")),
                          ("maxsize=0", dict(pattern="*", name="x4", maxsize=0)),
                          ("overflow=block", dict(pattern="*", name="x5", overflow="block"))):
            pattern = kw.pop("pattern")
            try:
                bus.subscribe(pattern, lambda e: None, **kw)
                check(f"B-f ValueError: {label}", False)
            except ValueError:
                check(f"B-f ValueError: {label}", True)
    finally:
        await bus.close()


async def test_g() -> None:
    for policy, expected, drops in (("drop_oldest", [3, 4, 5], 2), ("drop_new", [1, 2, 3], 2)):
        bus = new_bus()
        try:
            gate = asyncio.Event()
            got: list = []

            async def handler(e):
                await gate.wait()
                got.append(e.payload["n"])

            bus.subscribe(Ev.AGENT_STEP, handler, name="g", maxsize=3, overflow=policy)
            for n in range(1, 6):
                bus.publish(ev(n=n))
            gate.set()
            await wait_until(lambda: len(got) >= 3)
            await asyncio.sleep(0.02)
            check(f"B-g {policy} contents", got == expected, str(got))
            check(f"B-g {policy} drops", bus.stats()["dropped"] == drops, str(bus.stats()["dropped"]))
        finally:
            await bus.close()


async def test_h() -> None:
    bus = new_bus()
    try:
        got: list = []
        bus.subscribe("*", got.append, name="all")
        bus.publish(make_event(Ev.GESTURE_CURSOR, Source.GESTURE, GestureCursorPayload(x=0.1, y=0.2)))
        bus.publish(ev(Ev.AGENT_STEP, Source.BRAIN))
        await asyncio.sleep(0.1)
        check("B-h agent step before cursor",
              [e.type for e in got] == [Ev.AGENT_STEP, Ev.GESTURE_CURSOR], str([e.type for e in got]))
        check("B-h seqs consecutive", len(got) == 2 and got[1].seq == got[0].seq + 1,
              str([e.seq for e in got]))
    finally:
        await bus.close()


async def test_i() -> None:
    bus = new_bus()
    try:
        got: list = []
        bus.subscribe(Ev.VOICE_LEVEL, got.append, name="lv")
        bus.publish(ev(Ev.VOICE_LEVEL, Source.VOICE, rms=0.1, peak=0.2))
        bus.publish(ev(Ev.VOICE_LEVEL, Source.SYSTEM, rms=0.3, peak=0.4))
        await asyncio.sleep(0.1)
        check("B-i both sources delivered",
              sorted(e.source.value for e in got) == ["system", "voice"], str([e.source for e in got]))
    finally:
        await bus.close()


async def test_j() -> None:
    bus = new_bus()
    try:
        bus.publish(make_event(Ev.VOICE_STATE, Source.VOICE, VoiceStatePayload(state=VoiceState.LISTENING)))
        bus.publish(make_event(Ev.VOICE_STATE, Source.VOICE, VoiceStatePayload(state=VoiceState.THINKING)))
        bus.publish(ev(Ev.SYS_TELEMETRY, Source.SYSTEM, cpu_percent=5.0))
        bus.publish(ev(Ev.AGENT_STEP, Source.BRAIN))
        await asyncio.sleep(0.1)
        snap = bus.snapshot()
        vs = snap.get("voice.state", {})
        check("B-j voice.state is THINKING", vs.get("p", {}).get("state") == "THINKING" and vs.get("seq", 0) > 0)
        check("B-j sys.telemetry present", snap.get("sys.telemetry", {}).get("seq", 0) > 0)
        check("B-j agent.step absent", "agent.step" not in snap)
        try:
            json.dumps(snap)
            ok = True
        except Exception:  # noqa: BLE001
            ok = False
        check("B-j snapshot json-able", ok)
    finally:
        await bus.close()


async def test_k() -> None:
    bus = new_bus()
    try:
        e = ev()
        out = bus.publish(e)
        check("B-k stamped copy", out.seq > 0 and e.seq == 0 and out.id == e.id)
        check("B-k last_seq agrees", bus.last_seq() == out.seq == bus.stats()["last_seq"])
        try:
            bus.publish({"type": "x"})  # type: ignore[arg-type]
            check("B-k publish(dict) TypeError", False)
        except TypeError:
            check("B-k publish(dict) TypeError", True)
        st = bus.stats()
        expected = {"published", "delivered", "dropped", "superseded", "handler_errors",
                    "stimulus_queued", "stimulus_dropped", "stimulus_pending",
                    "threadsafe_dropped", "subscribers", "last_seq"}
        check("B-k stats keys", set(st) == expected and len(st) == 11, str(set(st) ^ expected))
        check("B-k stats ints", all(isinstance(v, int) for v in st.values()))
    finally:
        await bus.close()


async def test_l() -> None:
    bus = new_bus()
    try:
        got: list = []
        bus.subscribe("*", got.append, name="all")
        out = await asyncio.to_thread(bus.publish, ev())
        check("B-l off-thread publish returns seq 0", out.seq == 0)
        ok = await wait_until(lambda: len(got) == 1 and got[0].seq > 0, 0.2)
        check("B-l delivered with seq", ok, str([e.seq for e in got]))
    finally:
        await bus.close()


async def test_m() -> None:
    bus = new_bus()
    try:
        got: list = []
        unsub = bus.subscribe(Ev.AGENT_STEP, got.append, name="m")
        task = sub_of(bus, "m").task
        bus.publish(ev(n=1))
        await wait_until(lambda: len(got) == 1)
        n_subs = bus.stats()["subscribers"]
        unsub()
        await asyncio.sleep(0)
        check("B-m task done", await wait_until(task.done, 0.2))
        bus.publish(ev(n=2))
        await asyncio.sleep(0.05)
        check("B-m no more deliveries", len(got) == 1, str(len(got)))
        try:
            unsub()
            check("B-m second unsubscribe ok", True)
        except Exception as exc:  # noqa: BLE001
            check("B-m second unsubscribe ok", False, str(exc))
        check("B-m subscribers decreased", bus.stats()["subscribers"] == n_subs - 1)
    finally:
        await bus.close()


async def test_n() -> None:
    bus = new_bus()
    bus.subscribe("*", lambda e: None, name="a")
    bus.subscribe(Ev.AGENT_STEP, lambda e: None, name="b")
    tasks = list(bus._tasks)
    bus.publish(ev())
    await bus.close()
    check("B-n tracked tasks done", all(t.done() for t in tasks))
    me = asyncio.current_task()
    others = [t for t in asyncio.all_tasks() if t is not me and not t.done()]
    check("B-n no other tasks remain", others == [], str(others))
    published = bus.stats()["published"]
    try:
        out = bus.publish(ev())
        check("B-n publish after close", out.seq == 0 and bus.stats()["published"] == published)
    except Exception as exc:  # noqa: BLE001
        check("B-n publish after close", False, str(exc))
    try:
        bus.publish_threadsafe(ev())
        check("B-n publish_threadsafe after close", True)
    except Exception as exc:  # noqa: BLE001
        check("B-n publish_threadsafe after close", False, str(exc))
    try:
        await bus.close()
        check("B-n double close", True)
    except Exception as exc:  # noqa: BLE001
        check("B-n double close", False, str(exc))


def test_o() -> None:
    async def make(force_open: bool) -> EventBus:
        bus = new_bus()
        await bus.close()
        if force_open:
            bus._closed = False
        return bus

    closed_bus = asyncio.run(make(False))
    try:
        closed_bus.publish_threadsafe(ev())
        check("B-o closed bus after loop closed", True)
    except Exception as exc:  # noqa: BLE001
        check("B-o closed bus after loop closed", False, str(exc))
    reopened = asyncio.run(make(True))
    try:
        reopened.publish_threadsafe(ev())
        check("B-o dead loop RuntimeError swallowed", True)
    except Exception as exc:  # noqa: BLE001
        check("B-o dead loop RuntimeError swallowed", False, str(exc))
    check("B-o counted as dropped", reopened.stats()["threadsafe_dropped"] == 1,
          str(reopened.stats()["threadsafe_dropped"]))


def test_p() -> None:
    async def run() -> None:
        bus = new_bus()
        try:
            set_bus(None)
            try:
                get_bus()
                check("B-p get_bus uninitialised raises", False)
            except RuntimeError:
                check("B-p get_bus uninitialised raises", True)
            set_bus(bus)
            check("B-p get_bus returns bus", get_bus() is bus)
        finally:
            set_bus(None)
            await bus.close()

    asyncio.run(run())


def test_q() -> None:
    src = Path(event_bus_mod.__file__).read_text(encoding="utf-8")
    for bad in ("print(", "time.sleep", ".join(", "open(", "os.getenv", "os.environ", "import requests"):
        check(f"B-q source has no {bad!r}", bad not in src)


def arun(coro_fn):
    return lambda: asyncio.run(coro_fn())


if __name__ == "__main__":
    try:
        for title, fn in (("B-a", arun(test_a)), ("B-b", arun(test_b)), ("B-c", arun(test_c)),
                          ("B-c2", arun(test_c2)), ("B-d", arun(test_d)), ("B-e", arun(test_e)),
                          ("B-f", arun(test_f)), ("B-g", arun(test_g)), ("B-h", arun(test_h)),
                          ("B-i", arun(test_i)), ("B-j", arun(test_j)), ("B-k", arun(test_k)),
                          ("B-l", arun(test_l)), ("B-m", arun(test_m)), ("B-n", arun(test_n)),
                          ("B-o", test_o), ("B-p", test_p), ("B-q", test_q)):
            section(title, fn)
    finally:
        set_bus(None)
        os.environ.clear()
        os.environ.update(_ENV_BACKUP)
        get_settings.cache_clear()
    print(f"{passed}/{total} passed.")
    sys.exit(0 if passed == total else 1)
