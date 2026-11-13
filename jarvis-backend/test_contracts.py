import modules.utf8_stdout  # noqa: F401  -- must be first
import json
import subprocess
import sys
import threading
import time
import traceback

import pydantic

from modules.config import BACKEND_DIR
from modules.contracts import (
    COALESCED, ActionResult, DaemonHealth, DemandTier, Ev, GestureStatePayload, HudCommandPayload,
    JarvisEvent, LevelPayload, MemoryEntry, Priority, SensorDaemon, Source, ToolDefinition,
    VoiceState, VoiceStatePayload, _SENTINEL_PREFIX, make_event,
)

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


# ── helpers ─────────────────────────────────────────────────────────────────
class FakeClock:
    def __init__(self) -> None:
        self._t = 1000.0
        self._lock = threading.Lock()

    def __call__(self) -> float:
        with self._lock:
            return self._t

    def advance(self, s: float) -> None:
        with self._lock:
            self._t += s


class Probe(SensorDaemon):
    name = "probe"
    BACKOFF_S = (0.0,)

    def __init__(self, publish, **kw) -> None:
        super().__init__(publish, **kw)
        self.fail_always = False
        self.fail_next_n = 0
        self.tick_sleep = 0.0
        self.setup_raises = False
        self.ticks = 0
        self.setups = 0
        self.teardowns = 0

    def _setup(self) -> None:
        self.setups += 1
        if self.setup_raises:
            raise RuntimeError("setup boom")

    def _tick(self) -> None:
        self.ticks += 1
        if self.tick_sleep:
            time.sleep(self.tick_sleep)
        if self.fail_always:
            raise ValueError("tick boom")
        if self.fail_next_n > 0:
            self.fail_next_n -= 1
            raise ValueError("tick boom once")

    def _teardown(self) -> None:
        self.teardowns += 1


class PacedProbe(Probe):
    TIER_FPS = {DemandTier.OFF: 0.0, DemandTier.IDLE: 5.0, DemandTier.WATCH: 10.0,
                DemandTier.ACTIVE: 40.0}


class FastProbe(Probe):
    TIER_FPS = {t: 1000.0 for t in DemandTier}


ENVELOPE = {"v", "ev", "id", "seq", "ts", "src", "pri", "corr", "p"}


# ── groups ──────────────────────────────────────────────────────────────────
def test_c1() -> None:
    evt = make_event(Ev.GESTURE_STATE, Source.GESTURE,
                     GestureStatePayload(state="active", pose="pinch", engaged=True))
    wire = evt.model_copy(update={"seq": 7}).to_wire()
    check("C1 ev", wire["ev"] == "gesture.state")
    check("C1 legacy type", wire.get("type") == "gesture_state")
    check("C1 flattened state", wire.get("state") == "active")
    check("C1 flattened pose", wire.get("pose") == "pinch")
    check("C1 flattened engaged", wire.get("engaged") is True)
    check("C1 seq", wire["seq"] == 7)
    check("C1 p.pose", wire["p"]["pose"] == "pinch")
    check("C1 envelope keys present", ENVELOPE <= set(wire))
    try:
        json.dumps(wire)
        ok = True
    except Exception:  # noqa: BLE001
        ok = False
    check("C1 json.dumps", ok)


def test_c2() -> None:
    hud = make_event(Ev.HUD_STATE, Source.HUD, {"mode": "x"}).to_wire()
    check("C2 hud.state -> ui_state", hud.get("type") == "ui_state")
    step = make_event(Ev.AGENT_STEP, Source.BRAIN, {"n": 1}).to_wire()
    check("C2 agent.step -> agent_step", step.get("type") == "agent_step")
    final = make_event(Ev.VOICE_FINAL, Source.VOICE, {"text": "hi", "final": True}).to_wire()
    check("C2 voice.final has no type", "type" not in final)


def test_c3() -> None:
    payload = VoiceStatePayload(state=VoiceState.LISTENING,
                                legacy={"status": "listening", "message": "Listening, Sir", "seq": 999})
    wire = make_event(Ev.VOICE_STATE, Source.VOICE, payload).to_wire()
    check("C3 status surfaced", wire.get("status") == "listening")
    check("C3 message surfaced", wire.get("message") == "Listening, Sir")
    check("C3 seq not clobbered", wire["seq"] == 0)
    check("C3 p.state", wire["p"]["state"] == "LISTENING")


def test_c4() -> None:
    evt = make_event(Ev.VOICE_FINAL, Source.VOICE, {})
    try:
        evt.seq = 5  # type: ignore[misc]
        check("C4 frozen assign raises", False)
    except pydantic.ValidationError:
        check("C4 frozen assign raises", True)
    try:
        JarvisEvent(type=Ev.VOICE_FINAL, source=Source.VOICE, bogus=1)  # type: ignore[call-arg]
        check("C4 extra field raises", False)
    except pydantic.ValidationError:
        check("C4 extra field raises", True)
    try:
        HudCommandPayload(cmd="format_drive")  # type: ignore[arg-type]
        check("C4 bad hud cmd raises", False)
    except pydantic.ValidationError:
        check("C4 bad hud cmd raises", True)
    try:
        LevelPayload(rms=1.5, peak=0)
        check("C4 rms>1 raises", False)
    except pydantic.ValidationError:
        check("C4 rms>1 raises", True)


def test_c5() -> None:
    check("C5 ttl None never expires", make_event(Ev.AGENT_STEP, Source.BRAIN, {}).expired() is False)
    e = JarvisEvent(type=Ev.AGENT_STEP, source=Source.BRAIN, mono=100.0, ttl_s=1.0)
    check("C5 not expired at 100.5", e.expired(now=100.5) is False)
    check("C5 expired at 101.5", e.expired(now=101.5) is True)
    z = JarvisEvent(type=Ev.AGENT_STEP, source=Source.BRAIN, mono=0.0, ttl_s=1.0)
    check("C5 mono 0.0 now 0.0 not expired", z.expired(now=0.0) is False)
    m = MemoryEntry(tier="fact", content="x", expires_ts=10.0)
    check("C5 live(now=0.0)", m.live(now=0.0) is True)


def test_c6() -> None:
    from modules.agent_tools import SENTINELS
    check("C6 sentinel sets equal", set(SENTINELS) == set(_SENTINEL_PREFIX),
          f"{set(SENTINELS) ^ set(_SENTINEL_PREFIX)}")
    for prefix, name in _SENTINEL_PREFIX.items():
        text = f"{prefix} detail"
        r = ActionResult.from_engine_output(text, tool="t", action_type="a")
        check(f"C6 {name}",
              r.ok is False and r.sentinel == name and r.denied == (name != "VALIDATION_ERROR")
              and r.output == text and r.verified is False,
              repr(r))
    done = ActionResult.from_engine_output("done", tool="t", action_type="a")
    check("C6 plain ok", done.ok is True and done.sentinel is None)
    none = ActionResult.from_engine_output(None, tool="t", action_type="a")
    check("C6 None output empty", none.output == "")


def test_c7() -> None:
    check("C7 priority order",
          Priority.SAFETY < Priority.USER < Priority.CONFIRM < Priority.TASK
          < Priority.PROACTIVE < Priority.AMBIENT)
    check("C7 COALESCED set",
          COALESCED == {Ev.GESTURE_CURSOR, Ev.VOICE_LEVEL, Ev.SPEECH_LEVEL,
                        Ev.VISION_DETECTIONS, Ev.SYS_TELEMETRY})
    td = ToolDefinition(name="n", description="d", action_type="a", tier="AUTO")
    check("C7 definition keys", set(td.definition) == {"name", "description", "input_schema"})
    try:
        SensorDaemon(lambda e: None)  # type: ignore[abstract]
        check("C7 abstract SensorDaemon", False)
    except TypeError:
        check("C7 abstract SensorDaemon", True)


def test_c8() -> None:
    code = ("import time,sys,json\n"
            "t=time.perf_counter()\n"
            "import modules.contracts\n"
            "ms=(time.perf_counter()-t)*1000\n"
            "heavy=[m for m in ('cv2','torch','pygame') if m in sys.modules]\n"
            "print(json.dumps({'ms':ms,'heavy':heavy}))\n")
    runs = []
    for _ in range(3):
        out = subprocess.run([sys.executable, "-c", code], cwd=str(BACKEND_DIR), timeout=60,
                             capture_output=True, text=True, encoding="utf-8")
        runs.append(json.loads(out.stdout.strip().splitlines()[-1]))
    best = min(r["ms"] for r in runs)
    check("C8 import < 300ms (min of 3)", best < 300, f"min={best:.0f}ms runs={[round(r['ms']) for r in runs]}")
    check("C8 no heavy modules", all(r["heavy"] == [] for r in runs), str(runs))


def test_c9() -> None:
    published: list = []
    d = PacedProbe(published.append)
    d.set_demand(DemandTier.ACTIVE)
    try:
        d.start()
        time.sleep(0.2)
        d.ticks = 0
        time.sleep(1.0)
        n1 = d.ticks
        check("C9 ACTIVE ~40fps", 20 <= n1 <= 48, f"n1={n1}")
        d.throttle(0.5)
        time.sleep(0.2)
        d.ticks = 0
        time.sleep(1.0)
        n2 = d.ticks
        check("C9 throttle 0.5 halves", 8 <= n2 <= 24 and n2 < n1, f"n1={n1} n2={n2}")
        d.set_demand(DemandTier.OFF)
        time.sleep(0.2)
        d.ticks = 0
        time.sleep(0.4)
        check("C9 OFF -> 0 ticks", d.ticks == 0, f"ticks={d.ticks}")
        d.set_demand(DemandTier.ACTIVE)
        t0 = time.time()
        while d.ticks < 1 and time.time() - t0 < 0.3:
            time.sleep(0.01)
        check("C9 wakes from OFF within 0.3s", d.ticks >= 1, f"ticks={d.ticks}")
    finally:
        d.stop(timeout=1.0)


def test_c10() -> None:
    d = PacedProbe(lambda e: None)
    d.set_demand(DemandTier.ACTIVE)
    check("C10 fps ACTIVE 40", d.health().fps_target == 40.0)
    d.throttle(0.5)
    check("C10 fps throttle .5 -> 20", d.health().fps_target == 20.0)
    d.throttle(0.0)
    check("C10 fps throttle 0 -> 0", d.health().fps_target == 0.0)
    d.throttle(2.0)
    check("C10 throttle clamps high", d.health().throttle == 1.0)
    d.throttle(-1)
    check("C10 throttle clamps low", d.health().throttle == 0.0)


def test_c11() -> None:
    published: list = []
    clock = FakeClock()
    d = FastProbe(published.append, clock=clock)
    d.fail_always = True
    try:
        d.start()
        d._thread.join(2.0)
        check("C11 thread dead", not d._thread.is_alive())
        h = d.health()
        check("C11 state failed", h.state == "failed", h.state)
        check("C11 ticks == 5", d.ticks == 5, str(d.ticks))
        check("C11 teardown once", d.teardowns == 1, str(d.teardowns))
        beats = [e for e in published if e.type == Ev.SYS_DAEMON and e.source == Source.SYSTEM
                 and e.payload.get("state") == "failed"]
        check("C11 failed beat published", len(beats) >= 1)
        check("C11 beat payload", bool(beats) and beats[0].payload.get("consecutive_errors") == 5
              and beats[0].payload.get("name") == "probe",
              str(beats[0].payload if beats else None))
    finally:
        d.stop(timeout=1.0)


def test_c12() -> None:
    published: list = []
    clock = FakeClock()
    d = FastProbe(published.append, clock=clock)
    d.fail_always = True
    try:
        d.start()
        d._thread.join(2.0)
        d.fail_always = False
        d.fail_next_n = 1
        d.start()
        time.sleep(0.3)
        h = d.health()
        check("C12 restarts == 1", h.restarts == 1, str(h.restarts))
        check("C12 running", h.state == "running", h.state)
        check("C12 errors reset", h.consecutive_errors == 0, str(h.consecutive_errors))
        check("C12 alive", d._thread.is_alive())
        th = d._thread
        d.start()
        check("C12 idempotent start", d._thread is th and d.health().restarts == 1)
    finally:
        d.stop(timeout=1.0)


def test_c13() -> None:
    d = FastProbe(lambda e: None, clock=FakeClock())
    d.setup_raises = True
    try:
        d.start()
        d._thread.join(1.0)
        check("C13 thread exited", not d._thread.is_alive())
        h = d.health()
        check("C13 state failed", h.state == "failed", h.state)
        check("C13 error names RuntimeError", "RuntimeError" in (h.error or ""), str(h.error))
        check("C13 teardown once", d.teardowns == 1, str(d.teardowns))
    finally:
        d.stop(timeout=1.0)


def test_c14() -> None:
    clock = FakeClock()
    d = FastProbe(lambda e: None, clock=clock)
    try:
        d.start()
        time.sleep(0.1)
    finally:
        d.stop(timeout=1.0)
    clock.advance(7.0)
    age = d.health().last_beat_age_s
    check("C14 beat age tracks clock", age is not None and abs(age - 7.0) < 1e-6, str(age))


def test_c15() -> None:
    d = PacedProbe(lambda e: None)
    d.tick_sleep = 0.05
    d.set_demand(DemandTier.ACTIVE)
    try:
        d.start()
        time.sleep(0.2)
    finally:
        t0 = time.time()
        d.stop(timeout=1.0)
        dt = time.time() - t0
    check("C15 stop ACTIVE fast", dt < 0.5, f"{dt:.3f}s")
    check("C15 dead and stopped", not d._thread.is_alive() and d.health().state == "stopped")
    o = PacedProbe(lambda e: None)
    o.set_demand(DemandTier.OFF)
    try:
        o.start()
        time.sleep(0.2)
    finally:
        t0 = time.time()
        o.stop(timeout=1.0)
        dt = time.time() - t0
    check("C15 stop OFF fast", dt < 0.3, f"{dt:.3f}s")
    n = PacedProbe(lambda e: None)
    try:
        n.stop()
        check("C15 stop never-started", True)
    except Exception as exc:  # noqa: BLE001
        check("C15 stop never-started", False, str(exc))


if __name__ == "__main__":
    for title, fn in (("C1", test_c1), ("C2", test_c2), ("C3", test_c3), ("C4", test_c4),
                      ("C5", test_c5), ("C6", test_c6), ("C7", test_c7), ("C8", test_c8),
                      ("C9", test_c9), ("C10", test_c10), ("C11", test_c11), ("C12", test_c12),
                      ("C13", test_c13), ("C14", test_c14), ("C15", test_c15)):
        section(title, fn)
    print(f"{passed}/{total} passed.")
    sys.exit(0 if passed == total else 1)
