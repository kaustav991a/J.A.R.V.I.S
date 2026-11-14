r"""
test_perception_proc.py - WP-3.2 perception process isolation (blueprint 2.1/2.7)

Run: venv\Scripts\python.exe test_perception_proc.py

A REAL child (spawn) runs `perception_worker.main` with a fake daemon injected
through the `daemon_factory` option, so no camera/mediapipe is ever opened.
Pinned: events reach evt_q, frames reach frame_bus through shm, control
messages are applied, the arbiter suspend set in the parent is seen in the
child, PerceptionProxy mirrors gesture_state, the stranger event carries a JPEG
and the P1 dispatcher notifies once, presence is applied in P1, kill -> restart,
clean stop unlinks the segment, the flag defaults False, and the thread-mode
default emit performs the same side effects as before.
"""
import modules.utf8_stdout  # noqa: F401

import asyncio
import os
import sys
import tempfile
import threading
import time
import traceback
import types
import uuid

_passed = 0
_total = 0


def check(cond, label):
    global _passed, _total
    _total += 1
    if cond:
        _passed += 1
        print(f"  ok   {label}")
    else:
        print(f"  FAIL {label}")


def wait_for(pred, timeout=15.0, step=0.05):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            if pred():
                return True
        except Exception:  # noqa: BLE001
            pass
        time.sleep(step)
    return False


# --------------------------------------------------------------------------- #
# Child-side fake daemon (imported by the spawned child via "daemon_factory")
# --------------------------------------------------------------------------- #

def make_fake_daemon(emit, frame_sink):
    import numpy as np
    from gesture_daemon import GestureDaemon, gesture_state

    class FakeDaemon(GestureDaemon):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            self._cursor_overlay_enabled = False
            self._fire = False
            self._fired = False

        def set_fire(self, value):          # reached via the generic set_* passthrough
            self._fire = bool(value)

        def _session(self):
            n = 0
            while self.running:
                n += 1
                b = (n * 7 + 3) % 256
                frame = np.full((24, 32, 3), b, dtype=np.uint8)
                if self.frame_sink is not None:
                    self.frame_sink(frame)
                gesture_state["camera"] = (
                    f"fake en={int(self.gestures_enabled)} al={int(self.auto_lock)}")
                if self._fire and not self._fired:
                    self._fired = True
                    self._last_owner_t = -1e9
                    self._stranger_alert(frame, "approached the desk while you were away")
                    self.emit({"ev": "vision.presence", "p": {"owner": True}})
                self._hud(None, "idle", force=(n % 5 == 0))
                time.sleep(0.03)

    return FakeDaemon(emit=emit, frame_sink=frame_sink)


# --------------------------------------------------------------------------- #
# P1 fakes
# --------------------------------------------------------------------------- #

class Fakes:
    """Replace socket_manager / telegram_bot / owner_notify / presence_probe hooks."""

    def __init__(self, telegram_ok=True):
        self.ui = []
        self.telegram = []
        self.phone = []
        self.presence = []
        self.telegram_ok = telegram_ok
        self._saved = {}
        self._pp_orig = None

    def __enter__(self):
        outer = self
        sm = types.ModuleType("socket_manager")
        sm.schedule_ui_update = lambda f: outer.ui.append(dict(f))
        tb = types.ModuleType("modules.telegram_bot")

        async def send_document_to_owner(path, caption=""):
            outer.telegram.append((path, caption, os.path.exists(path)))
            return outer.telegram_ok
        tb.send_document_to_owner = send_document_to_owner
        on = types.ModuleType("modules.owner_notify")

        async def send_to_phone(msg):
            outer.phone.append(msg)
            return True
        on.send_to_phone = send_to_phone
        for name, mod in (("socket_manager", sm), ("modules.telegram_bot", tb),
                          ("modules.owner_notify", on)):
            self._saved[name] = sys.modules.get(name)
            sys.modules[name] = mod
        import modules
        self._pkg_attrs = {}
        for short, mod in (("telegram_bot", tb), ("owner_notify", on)):
            self._pkg_attrs[short] = getattr(modules, short, None)
            setattr(modules, short, mod)
        from modules import presence_probe
        self._pp_orig = presence_probe.note_desk_presence
        presence_probe.note_desk_presence = lambda v, *a, **k: outer.presence.append(bool(v))
        self.loop = asyncio.new_event_loop()
        self._t = threading.Thread(target=self.loop.run_forever, daemon=True)
        self._t.start()
        return self

    def __exit__(self, *exc):
        self.loop.call_soon_threadsafe(self.loop.stop)
        self._t.join(timeout=3)
        self.loop.close()
        from modules import presence_probe
        presence_probe.note_desk_presence = self._pp_orig
        import modules
        for short, old in self._pkg_attrs.items():
            if old is None:
                try:
                    delattr(modules, short)
                except AttributeError:
                    pass
            else:
                setattr(modules, short, old)
        for name, old in self._saved.items():
            if old is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = old
        return False


class InTempCwd:
    def __enter__(self):
        self._old = os.getcwd()
        self._td = tempfile.TemporaryDirectory()
        os.chdir(self._td.name)
        return self._td.name

    def __exit__(self, *exc):
        os.chdir(self._old)
        self._td.cleanup()
        return False


def guarded(fn):
    try:
        fn()
    except Exception:  # noqa: BLE001
        check(False, f"{fn.__name__} raised: {traceback.format_exc()}")


# --------------------------------------------------------------------------- #
# Groups
# --------------------------------------------------------------------------- #

def test_flag_default_false():
    from modules.config import Settings
    check(Settings.model_fields["jarvis_perception_proc"].default is False,
          "jarvis_perception_proc defaults to False")
    import gesture_daemon as gd
    check(isinstance(gd.gesture_daemon, gd.GestureDaemon), "default daemon is the thread daemon")


def test_thread_mode_default_emit_side_effects():
    import numpy as np
    import gesture_daemon as gd
    saved = dict(gd.gesture_state)
    try:
        with Fakes(telegram_ok=True) as f, InTempCwd():
            d = gd.GestureDaemon(loop=f.loop)
            d._cursor_overlay_enabled = False
            check(d.emit == d._default_emit, "default emit is the in-process dispatcher")
            d._hud(None, "idle", force=True)
            check(len(f.ui) == 1 and f.ui[0].get("type") == "gesture_state"
                  and f.ui[0].get("state") == "idle",
                  "_hud -> one gesture_state socket frame, as before")
            d._last_toast_t = -1e9
            d._ui({"type": "gesture_state", **gd.gesture_state,
                   "state": "denied", "denied": True})
            check(f.ui[-1].get("state") == "denied" and gd.gesture_state["state"] != "denied",
                  "denied toast is a socket frame and does not rewrite the mirror")
            d._last_owner_t = -1e9
            d._last_alert_t = -1e9
            frame = np.zeros((20, 30, 3), np.uint8)
            d._stranger_alert(frame, "tried to use gesture control")
            check(wait_for(lambda: len(f.telegram) == 1, 5), "stranger -> Telegram document once")
            check(f.telegram and f.telegram[0][2] is True
                  and f.telegram[0][0].replace("\\", "/").startswith("captures/stranger_"),
                  "snapshot written under captures/stranger_*.jpg before the send")
            check("unrecognised person tried to use gesture control" in f.telegram[0][1],
                  "caption text unchanged")
            check(f.phone == [], "no phone fallback when Telegram succeeded")
            # Telegram failing falls back to the phone
            f.telegram_ok = False
            d._last_alert_t = -1e9
            d._stranger_alert(frame, "approached the desk while you were away")
            check(wait_for(lambda: len(f.phone) == 1, 5), "Telegram failure -> owner_notify fallback")
            # cooldown still holds
            n = len(f.telegram)
            d._stranger_alert(frame, "again")
            time.sleep(0.2)
            check(len(f.telegram) == n, "60 s cooldown still holds")
            gd.dispatch_perception_event({"ev": gd.EV_VISION_PRESENCE, "p": {"owner": True}})
            gd.dispatch_perception_event({"ev": gd.EV_VISION_PRESENCE, "p": {"owner": False}})
            check(f.presence == [True, False], "presence event -> presence_probe.note_desk_presence")
        import inspect
        src = inspect.getsource(gd.GestureDaemon._session)
        check("EV_VISION_PRESENCE" in src and "note_desk_presence" not in src
              and "schedule_ui_update" not in src,
              "_session emits presence and no longer imports socket_manager/presence_probe")
    finally:
        gd.gesture_state.clear()
        gd.gesture_state.update(saved)


def test_arbiter_backends():
    import multiprocessing as mp
    from modules import gesture_arbiter as ga
    ga._reset()
    now = [100.0]
    ga.set_clock(lambda: now[0])
    check(not ga.is_suspended() and ga._shared_until is None, "local backend is the default")
    ga.mark("gui:click")
    check(ga.is_suspended() and ga.active_reason() == "gui:click", "local mark suspends (unchanged)")
    now[0] += ga.WINDOW_S + 0.1
    check(not ga.is_suspended(), "local window expires (unchanged)")
    with ga.hold("gui:type"):
        check(ga.is_suspended() and ga.active_reason() == "gui:type", "local hold suspends")
    check(not ga.is_suspended(), "local hold releases")
    # shared: writer + reader views of one Value pair, in one process
    until, reason = mp.Value("d", 0.0), mp.Value("i", 0)
    ga.use_shared_backend(until, reason, writer=True)
    ga.mark("gui:scroll")
    check(until.value > now[0] and reason.value == ga.REASON_CODES.index("gui:scroll"),
          "writer publishes the window + reason code")
    ga.acquire("gui:autonomous")
    check(until.value == float("inf"), "a hard hold publishes +inf")
    ga.release()
    check(until.value != float("inf"), "release withdraws the hold")
    ga.use_local_backend()
    ga._reset()
    ga.set_clock(lambda: now[0])
    until.value, reason.value = now[0] + 5.0, ga.REASON_CODES.index("gui:key")
    ga.use_shared_backend(until, reason, writer=False)
    check(ga.is_suspended() and ga.active_reason() == "gui:key", "reader sees the shared deadline")
    until.value = now[0] - 1.0
    check(not ga.is_suspended() and ga.active_reason() is None, "reader sees it expire")
    ga.use_local_backend()
    ga._reset()
    check(ga._shared_until is None, "use_local_backend restores local")


def test_worker_helpers():
    import queue
    import perception_worker as pw

    class Q:
        def __init__(self, cap):
            self.items, self.cap = [], cap

        def put_nowait(self, x):
            if len(self.items) >= self.cap:
                raise queue.Full
            self.items.append(x)

        def get_nowait(self):
            return self.items.pop(0)
    q = Q(2)
    emit = pw.make_emit(q)
    for i in range(5):
        emit({"i": i})
    check([e["i"] for e in q.items] == [3, 4] and emit.counters["dropped"] == 3,
          "full queue drops the OLDEST and counts, never blocks")

    class D:
        calls = []

        def set_gestures_enabled(self, v):
            self.calls.append(("g", v))

        def set_auto_lock(self, v):
            self.calls.append(("a", v))

        def set_extra(self, v):
            self.calls.append(("x", v))

        def evil(self, v):
            self.calls.append(("evil", v))
    d = D()
    check(pw.apply_control(d, {"cmd": "set_gestures_enabled", "value": False}) is False
          and pw.apply_control(d, {"cmd": "set_gestures", "value": True}) is False
          and pw.apply_control(d, {"cmd": "set_auto_lock", "value": 0}) is False
          and pw.apply_control(d, {"cmd": "set_extra", "value": 7}) is False,
          "setters are applied")
    check(d.calls == [("g", False), ("g", True), ("a", False), ("x", 7)], "setter calls recorded")
    pw.apply_control(d, {"cmd": "evil", "value": 1})
    check(("evil", 1) not in d.calls, "non set_* commands are not reflected into the daemon")
    check(pw.apply_control(d, {"cmd": "shutdown"}) is True and pw.apply_control(d, {"cmd": "stop"}) is True,
          "shutdown/stop end the worker")
    check(pw.apply_control(d, "garbage") is False, "a malformed message is ignored")


def test_process_end_to_end():
    import numpy as np
    import gesture_daemon as gd
    from modules import frame_bus, gesture_arbiter as ga, shm_frame

    name = f"jarvis_frame_t{uuid.uuid4().hex[:10]}"
    saved = dict(gd.gesture_state)
    proxy = None
    try:
        with Fakes(telegram_ok=True) as f, InTempCwd():
            proxy = gd.PerceptionProxy(
                loop=f.loop, shm_name=name,
                options={"daemon_factory": "test_perception_proc:make_fake_daemon"})
            proxy.start()
            check(proxy.is_alive(), "child is alive after start")
            check(proxy.thread is proxy.process, "supervisor-facing .thread is the child")

            ok = wait_for(lambda: gd.gesture_state.get("camera", "") and
                          str(gd.gesture_state.get("camera")).startswith("fake"), 25)
            check(ok, "gesture_state is mirrored from child events")
            check(any(u.get("type") == "gesture_state" for u in f.ui),
                  "the P1 dispatcher forwarded the child's HUD frames to the socket")
            check(set(["state", "pose", "locked", "suspended", "ts"]) <= set(gd.gesture_state),
                  "mirrored dict keeps the /api/gesture/state shape")

            got = wait_for(lambda: frame_bus.latest() is not None, 10)
            check(got, "frames arrive in frame_bus through shared memory")
            r = frame_bus.latest()
            if r:
                fr, seq = r
                check(fr.shape == (24, 32, 3) and int(fr.min()) == int(fr.max()),
                      "frame is intact (uniform, right shape)")
                check(wait_for(lambda: (frame_bus.latest(after_seq=seq) is not None), 5),
                      "later frames keep arriving")
            check(frame_bus.active(), "frame_bus.active() true while the child writes")

            # control messages applied
            proxy.set_gestures_enabled(False)
            check(wait_for(lambda: "en=0" in str(gd.gesture_state.get("camera")), 10),
                  "set_gestures_enabled reached the child")
            proxy.set_auto_lock(False)
            check(wait_for(lambda: "al=0" in str(gd.gesture_state.get("camera")), 10),
                  "set_auto_lock reached the child")
            check(gd.gesture_state["enabled"] is False and gd.gesture_state["auto_lock"] is False,
                  "P1 owns the switches in the mirror")
            proxy.set_gestures_enabled(True)
            check(wait_for(lambda: "en=1" in str(gd.gesture_state.get("camera")), 10),
                  "re-enable reaches the child")

            # arbiter shared into the child
            with ga.hold("gui:type"):
                check(wait_for(lambda: gd.gesture_state.get("suspended") is True
                               and gd.gesture_state.get("suspend_reason") == "gui:type", 10),
                      "a hold in P1 suspends gestures in P2 (and the reason travels)")
            check(wait_for(lambda: gd.gesture_state.get("suspended") is False, 10),
                  "releasing the hold in P1 resumes P2")

            # stranger + presence
            proxy._send({"cmd": "set_fire", "value": True})
            check(wait_for(lambda: len(f.telegram) == 1, 10),
                  "stranger event -> P1 performs the Telegram leg")
            check(f.telegram and f.telegram[0][2] is True,
                  "the JPEG crossed the process boundary and was written in P1")
            time.sleep(0.3)
            check(len(f.telegram) == 1 and f.phone == [], "the notify leg ran exactly once")
            check(wait_for(lambda: True in f.presence, 5), "presence event applied in P1")
            if f.telegram:
                with open(f.telegram[0][0], "rb") as fh:
                    check(fh.read(2) == b"\xff\xd8", "payload really is a JPEG")

            # kill -> not alive -> restart
            beat = proxy.beat_age()
            check(beat is not None and beat < 5.0, "beat_age tracks child events")
            proxy.process.kill()
            check(wait_for(lambda: not proxy.is_alive(), 10), "killed child -> proxy reports not alive")
            proxy.restart()
            check(proxy.is_alive() and proxy.restarts == 1, "restart brings the child back")
            check(wait_for(lambda: frame_bus.latest() is not None, 25),
                  "frames flow again after restart")

            proc = proxy.process
            proxy.stop()
            check(not proc.is_alive() and proc.exitcode is not None, "stop joins the child")
            check(proxy.process is None and not proxy.is_alive(), "proxy reports stopped")
            try:
                shm_frame._open(name)
                gone = False
            except Exception:  # noqa: BLE001
                gone = True
            check(gone, "the shared segment is unlinked")
            check(frame_bus.latest() is None, "frame_bus no longer reads shm after stop")
            check(ga._shared_until is None and not ga.is_suspended(),
                  "arbiter is back on the local backend after stop")
    finally:
        if proxy is not None and proxy.process is not None:
            try:
                proxy.stop()
            except Exception:  # noqa: BLE001
                pass
        frame_bus.attach_reader(None)
        gd.gesture_state.clear()
        gd.gesture_state.update(saved)


def test_main_wiring_pins():
    import inspect
    import gesture_daemon as gd
    check(callable(gd.active_daemon) and gd.active_daemon() is gd.gesture_daemon,
          "active_daemon() is the thread daemon while the flag is off")
    src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "main.py"),
               encoding="utf-8", errors="replace").read()
    check(src.count("active_daemon()") == 2, "main.py selects the backend at start and stop")
    for m in ("start", "stop", "set_gestures_enabled", "set_auto_lock", "is_alive", "restart"):
        check(callable(getattr(gd.PerceptionProxy, m, None)), f"PerceptionProxy.{m} exists")
    w = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "perception_worker.py"),
             encoding="utf-8").read()
    first = [l for l in w.splitlines() if l.startswith("import ") or l.startswith("from ")][0]
    check(first.startswith("import modules.utf8_stdout"), "utf8_stdout is the first import of the worker")
    check("psutil" in w and "BELOW_NORMAL" in w, "the worker lowers its priority via psutil")
    check("getenv" not in w and "os.environ" not in w,
          "the worker reads no env directly")


def test_soft_lock_exit_reaches_the_child():
    """In process mode the lock lives in P2. The owner's exits (`clear_soft_lock`,
    the voice toggles) must drive whatever `active_daemon()` returns and be
    forwarded — otherwise the desk locks and nothing he says can unlock it."""
    import gesture_daemon as gd
    import perception_worker as pw
    here = os.path.dirname(os.path.abspath(__file__))

    class Q:
        def __init__(self):
            self.sent = []

        def put_nowait(self, m):
            self.sent.append(m)

    saved = dict(gd.gesture_state)
    try:
        proxy = gd.PerceptionProxy()
        proxy._ctl_q = Q()
        gd.gesture_state["locked"] = True
        check(proxy._locked is True, "proxy._locked mirrors the child's lock state")
        proxy._unlock()
        check(proxy._ctl_q.sent == [{"cmd": "unlock"}], "proxy._unlock() sends the unlock control")
        gd.gesture_state["locked"] = False
        check(proxy._locked is False, "proxy._locked follows the mirror back down")
    finally:
        gd.gesture_state.clear()
        gd.gesture_state.update(saved)

    class D:
        unlocked = 0

        def _unlock(self):
            D.unlocked += 1

    stop = pw.apply_control(D(), {"cmd": "unlock"})
    check(D.unlocked == 1 and stop is False, "the worker applies unlock to the daemon and keeps running")

    eng = open(os.path.join(here, "action_engine.py"), encoding="utf-8", errors="replace").read()
    fp = open(os.path.join(here, "modules", "fast_path.py"), encoding="utf-8").read()
    check("from gesture_daemon import gesture_daemon" not in eng,
          "action_engine's soft-lock exit goes through active_daemon()")
    check("from gesture_daemon import gesture_daemon" not in fp and fp.count("active_daemon()") == 2,
          "both voice toggles go through active_daemon()")


def test_three_crashes_fall_back_to_the_thread_daemon():
    """§2.8: a child that keeps dying is not respawned forever. After three crashes
    the proxy runs the in-thread daemon instead and says so with one SYS_ALERT."""
    import gesture_daemon as gd
    import modules.event_bus as eb
    from modules.contracts import Ev

    class DeadProc:
        def is_alive(self):
            return False

    class FakeThread:
        def __init__(self, alive):
            self.alive = alive

        def is_alive(self):
            return self.alive

    class FakeDaemon:
        def __init__(self):
            self.loop = None
            self.running = True          # a thread that died leaves this True
            self.thread = FakeThread(False)
            self.starts = self.stops = self.unlocks = 0
            self.switches = []
            self._locked = True

        def start(self):
            self.starts += 1
            self.started_with_running = self.running
            self.thread = FakeThread(True)

        def stop(self):
            self.stops += 1

        def set_gestures_enabled(self, on):
            self.switches.append(("g", on))

        def set_auto_lock(self, on):
            self.switches.append(("a", on))

        def _unlock(self):
            self.unlocks += 1

    class FakeBus:
        def __init__(self):
            self.events = []

        def publish_threadsafe(self, evt):
            self.events.append(evt)

    saved_state = dict(gd.gesture_state)
    real_get_bus = eb.get_bus
    bus = FakeBus()
    eb.get_bus = lambda: bus
    try:
        fake = FakeDaemon()
        proxy = gd.PerceptionProxy(loop="LOOP")
        proxy._thread_daemon_factory = lambda: fake
        proxy._teardown = lambda graceful: setattr(proxy, "process", None)
        proxy.gestures_enabled, proxy.auto_lock = False, True

        results = []
        for _ in range(2):
            proxy.process = DeadProc()
            proxy._started_t = time.monotonic()
            results.append(proxy._count_crash())
        check(results == [False, False] and proxy.crashes == 2 and not proxy.fell_back,
              "two crashes: still process mode, respawn allowed")
        check(fake.starts == 0 and bus.events == [], "no fallback and no alert before the third crash")

        proxy.process = DeadProc()
        proxy._started_t = time.monotonic()
        check(proxy._count_crash() is True and proxy.fell_back, "third crash: falls back")
        check(fake.starts == 1 and fake.started_with_running is False,
              "the in-thread daemon is started, with its stale running flag cleared")
        check(fake.loop == "LOOP" and fake.switches == [("g", False), ("a", True)],
              "the fallback inherits the loop and the owner's switches")
        check(len(bus.events) == 1 and bus.events[0].type == Ev.SYS_ALERT
              and bus.events[0].payload.get("level") == "warn",
              "exactly one SYS_ALERT (warn) is published")
        check(proxy.thread is fake.thread and proxy.is_alive(),
              "the supervisor now watches the in-thread daemon's thread")

        proxy.start()
        check(fake.starts == 2 and proxy.process is None, "start() after fallback never spawns a child again")
        proxy.set_auto_lock(False)
        proxy.set_gestures_enabled(True)
        check(fake.switches[-2:] == [("a", False), ("g", True)], "switches are delegated after fallback")
        check(proxy._locked is True, "_locked reads the in-thread daemon after fallback")
        proxy._unlock()
        check(fake.unlocks == 1, "_unlock is delegated after fallback")
        proxy.stop()
        check(fake.stops == 1, "stop() stops the in-thread daemon")
        check(len(bus.events) == 1, "no second alert on later starts")

        # a long healthy run starts the count afresh
        p2 = gd.PerceptionProxy()
        p2._thread_daemon_factory = lambda: FakeDaemon()
        p2._teardown = lambda graceful: setattr(p2, "process", None)
        p2.crashes = 2
        p2.process = DeadProc()
        p2._started_t = time.monotonic() - (gd.PerceptionProxy.CRASH_RESET_AFTER_S + 1)
        check(p2._count_crash() is False and p2.crashes == 1 and not p2.fell_back,
              "a crash after a long healthy run restarts the count")

        # the alert failing (no bus) must not undo the fallback
        def boom():
            raise RuntimeError("no bus")
        eb.get_bus = boom
        p3 = gd.PerceptionProxy()
        f3 = FakeDaemon()
        p3._thread_daemon_factory = lambda: f3
        p3._teardown = lambda graceful: setattr(p3, "process", None)
        p3.crashes = 2
        p3.process = DeadProc()
        p3._started_t = time.monotonic()
        check(p3._count_crash() is True and p3.fell_back and f3.starts == 1,
              "fallback still happens when the alert cannot be published")
    finally:
        eb.get_bus = real_get_bus
        gd.gesture_state.clear()
        gd.gesture_state.update(saved_state)


if __name__ == "__main__":
    for fn in (test_flag_default_false, test_thread_mode_default_emit_side_effects,
               test_arbiter_backends, test_worker_helpers, test_process_end_to_end,
               test_main_wiring_pins, test_soft_lock_exit_reaches_the_child,
               test_three_crashes_fall_back_to_the_thread_daemon):
        print(fn.__name__)
        guarded(fn)
    print(f"{_passed}/{_total} passed.")
    sys.exit(0 if _passed == _total else 1)
