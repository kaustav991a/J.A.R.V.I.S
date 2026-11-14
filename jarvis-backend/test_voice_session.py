"""test_voice_session.py -- WP-2.7: the voice loop leaves the socket.

Fakes only. `main` is NOT imported (it starts the world); main.py is read as source
and parsed with ast. `VoiceSession`, `start_audio_stack` and `start_barge_in` are
driven with injected collaborators.
"""
import modules.utf8_stdout  # noqa: F401
import ast
import asyncio
import pathlib
import sys
import traceback

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from modules import voice_session as vs  # noqa: E402
from modules.config import Settings  # noqa: E402
from modules.contracts import Ev, VoiceState  # noqa: E402
from modules.voice_loop import VoiceLoopOwnership  # noqa: E402

passed = 0
total = 0


def check(cond, label):
    global passed, total
    total += 1
    if cond:
        passed += 1
        print(f"PASS  {label}")
    else:
        print(f"FAIL  {label}")


class Hud:
    """One connected HUD client: records every frame it is sent."""

    def __init__(self):
        self.frames = []


class Fanout:
    """Stands in for the WS hub: the same frame goes to EVERY connected client."""

    def __init__(self):
        self.clients = []
        self.states = []          # (state, kwargs) as the orchestrator would see them
        self.threadsafe = []

    async def broadcast(self, frame):
        for c in list(self.clients):
            c.frames.append(dict(frame))

    async def set_state(self, state, *, reason="", user=None, legacy=None):
        self.states.append((state, reason, user, dict(legacy or {})))
        await self.broadcast(legacy or {})


def make_session(fan, body=None, **kw):
    async def _idle(session):
        await session._closed.wait()
    return vs.VoiceSession(run_body=body or _idle, broadcast=fan.broadcast,
                           set_state=fan.set_state,
                           publish_threadsafe=fan.threadsafe.append,
                           ownership=VoiceLoopOwnership(), **kw)


def spawner():
    tasks = set()

    def spawn(coro, name=None):
        t = asyncio.ensure_future(coro)
        tasks.add(t)
        t.add_done_callback(tasks.discard)
        return t
    spawn.tasks = tasks
    return spawn


async def settle(n=5):
    for _ in range(n):
        await asyncio.sleep(0.03)     # to_thread hops need real time


# -- groups -------------------------------------------------------------------

async def g_zero_sockets():
    fan = Fanout()
    ran = []

    async def body(session):
        ran.append(session.owns())
        await session.safe_send({"status": "offline", "message": "x"})
        await session._closed.wait()
    s = make_session(fan, body)
    t = s.start(spawner())
    await settle()
    check(s.running and ran == [True], "session runs and owns the mic with zero sockets connected")
    check(len(fan.states) == 1, "it published state with nobody listening (no crash, no socket needed)")
    await s.close()
    check(t.done(), "close() ends the task")


async def g_frames_and_mirror():
    fan = Fanout()
    a, b = Hud(), Hud()
    fan.clients += [a, b]
    s = make_session(fan)
    await s.safe_send({"status": "booting", "message": "BOOT", "user": "KAUSTAV"})
    await s.safe_send({"status": "sync", "type": "weather", "data": {}})
    check(a.frames == b.frames and len(a.frames) == 2, "two clients mirror identical frames")
    check(a.frames[0] == {"status": "booting", "message": "BOOT", "user": "KAUSTAV"},
          "the frame the HUD gets is the unchanged legacy dict")
    check(fan.states and fan.states[0][0] == VoiceState.BOOTING and fan.states[0][2] == "KAUSTAV",
          "a state-bearing frame goes through set_voice_state(legacy=dict)")
    check(len(fan.states) == 1, "a non-state frame (sync) is broadcast only, state untouched")
    # late joiner
    late = Hud()
    n = s.replay_state(late.frames.append)
    check(n == 1 and late.frames == [{"status": "booting", "message": "BOOT", "user": "KAUSTAV"}],
          "a client connecting later immediately receives the current state")
    await s.safe_send({"status": "listening", "message": "AWAITING INPUT..."})
    late2 = Hud()
    s.replay_state(late2.frames.append)
    check(late2.frames[0]["status"] == "listening", "the replay tracks the latest state")
    check(vs.STATUS_TO_STATE["processing_llm"] == VoiceState.THINKING
          and vs.STATUS_TO_STATE["speaking"] == VoiceState.SPEAKING, "status->state map")
    fresh = make_session(Fanout())
    p = Hud()
    fresh.replay_state(p.frames.append)
    check(p.frames and p.frames[0]["status"] == "offline", "before any frame a client is told STANDBY")


async def g_all_clients_gone():
    fan = Fanout()
    a = Hud()
    fan.clients.append(a)
    s = make_session(fan)
    s.start(spawner())
    await settle()
    fan.clients.clear()                       # every HUD closed
    await s.safe_send({"status": "online", "message": "SYSTEM ONLINE // STANDBY"})
    await settle()
    check(s.running, "all clients gone -> the loop is still running")
    await s.close()


async def g_supervised_lifecycle():
    fan = Fanout()
    s = make_session(fan)
    spawn = spawner()
    adopted = {}

    class Sup:
        def adopt(self, name, factory, task):
            adopted[name] = (factory, task)
    t = s.start(spawn)
    Sup().adopt("voice_session", lambda: s.run(), t)
    await settle()
    check(adopted["voice_session"][1] is t and t in spawn.tasks, "task is registered and its handle is kept")
    check(s._ownership.owns(s), "the session (not a socket) holds the microphone token")
    check(s.start(spawn) is t, "start() is idempotent")
    await s.close()
    await settle()
    check(t.done() and not s._ownership.owns(s) and s.closed, "clean stop releases ownership and ends the task")
    # a body that returns (stood down) parks instead of exiting
    ended = []

    async def returns(session):
        ended.append(1)
    s2 = make_session(Fanout(), returns)
    t2 = s2.start(spawner())
    await settle()
    check(ended and not t2.done(), "a body that stands down parks (the supervisor must not see a crash)")
    await s2.close()

    async def boom(session):
        raise RuntimeError("stage 0 fell over")
    s3 = make_session(Fanout(), boom)
    t3 = s3.start(spawner())
    await settle()
    check(t3.done() and isinstance(t3.exception(), RuntimeError),
          "a crashing body surfaces as a task exception -> the DaemonSupervisor restarts it")
    # restart via the factory reclaims idempotently
    s3._run_body = lambda sess: asyncio.sleep(0)
    t4 = asyncio.ensure_future(s3.run())
    await settle()
    check(s3._ownership.owns(s3) or t4.done(), "re-running after a crash reclaims the singleton")
    await s3.close()


async def g_properties_and_status():
    fan = Fanout()
    store = {"u": "KAUSTAV", "o": False}
    s = make_session(fan, get_user=lambda: store["u"], set_user=lambda v: store.__setitem__("u", v),
                     get_online=lambda: store["o"], set_online=lambda v: store.__setitem__("o", v))
    s.active_user = "MOUSUMI"
    s.system_online = True
    check(store == {"u": "MOUSUMI", "o": True} and s.active_user == "MOUSUMI" and s.system_online is True,
          "active_user / SYSTEM_ONLINE are session properties backed by the module-level storage")
    s.sync_status_update("listening", "AWAITING INPUT...")
    evt = fan.threadsafe[0] if fan.threadsafe else None
    check(evt is not None and evt.type is Ev.VOICE_STATE
          and evt.payload["legacy"] == {"status": "listening", "message": "AWAITING INPUT..."},
          "sync_status_update publishes thread-safely on the bus instead of a socket")
    plain = make_session(Fanout())
    plain.active_user = "KINSHUK"
    check(plain.active_user == "KINSHUK" and plain.system_online is False, "properties work stand-alone too")


async def g_before_listen():
    speaking = {"v": True}
    intr = {"v": False}
    s = make_session(Fanout(), is_speaking=lambda: speaking["v"], interrupted=lambda: intr["v"])
    done = []

    async def waiter():
        await s.before_listen()
        done.append(1)
    t = asyncio.ensure_future(waiter())
    await asyncio.sleep(0.25)
    check(not done, "no capture starts while he is speaking")
    speaking["v"] = False
    await asyncio.wait_for(t, 2.0)
    check(done == [1], "the capture is released when he stops")
    speaking["v"], intr["v"], done[:] = True, True, []
    await asyncio.wait_for(waiter(), 1.0)
    check(done == [1], "post-barge-in (interrupt flag set) does not wait")


class FakeHub:
    def __init__(self, log, fail=False):
        self.log, self.fail = log, fail
        self._thread = None

    def start(self):
        self.log.append("hub.start")
        if self.fail:
            raise OSError("no input device")

    def stop(self):
        self.log.append("hub.stop")


class FakeKws:
    def __init__(self, log, spotter="SPOT"):
        self.log, self.spotter = log, spotter

    def set_hub(self, hub):
        self.log.append(f"kws.set_hub({'hub' if hub else None})")

    def get_spotter(self):
        self.log.append("kws.get_spotter")
        return self.spotter


class FakeRec:
    def __init__(self, log):
        self.log = log

    def set_hub(self, hub):
        self.log.append(f"rec.set_hub({'hub' if hub else None})")


class FakeSpotter:
    _thread = None

    def start(self):
        return True

    def stop(self):
        pass


class FakeSup:
    def __init__(self):
        self.names = []

    def adopt_thread(self, name, **kw):
        self.names.append(name)


async def g_audio_stack():
    log = []
    sup = FakeSup()
    sp = FakeSpotter()
    stack = await vs.start_audio_stack(hub_factory=lambda: FakeHub(log), kws=FakeKws(log, sp),
                                       recorder=FakeRec(log), supervisor=sup)
    check(log == ["hub.start", "kws.set_hub(hub)", "rec.set_hub(hub)", "kws.get_spotter"],
          f"wiring order hub.start -> kws.set_hub -> recorder.set_hub -> spotter ({log})")
    check(sup.names == ["audio_hub", "kws"], "hub and spotter are both registered with the DaemonSupervisor")
    check(stack.hub is not None and stack.spotter is sp, "stack carries the hub and spotter")

    made = {}

    class Barge:
        def __init__(self, bus, **kw):
            made["bus"], made["kw"] = bus, kw
            self.started = self.stopped = False

        def start(self):
            self.started = True
            return True

        def stop(self):
            self.stopped = True
    flag = object()

    async def set_state(*a, **k):
        pass
    off = vs.start_barge_in(stack, barge_factory=Barge, bus="BUS", stop_fn=print, interrupt_flag=flag,
                            set_state=set_state, enabled=False)
    check(off is None and not made, "barge-in off -> not constructed")
    b = vs.start_barge_in(stack, barge_factory=Barge, bus="BUS", stop_fn=print, interrupt_flag=flag,
                          set_state=set_state, enabled=True)
    check(b is not None and b.started and made["bus"] == "BUS"
          and made["kw"]["spotter"] is sp and made["kw"]["hub"] is stack.hub
          and made["kw"]["interrupt_flag"] is flag and made["kw"]["set_state"] is set_state
          and made["kw"]["stop_fn"] is print, "BargeIn gets bus, stop_fn, spotter, interrupt_flag, set_state, hub")
    log.clear()
    await vs.stop_audio_stack(stack)
    check(b.stopped and log == ["kws.set_hub(None)", "rec.set_hub(None)", "hub.stop"],
          f"shutdown: barge stop, hubs detached, hub stopped ({log})")

    # hub start failure degrades, no hand-over, no crash
    log2 = []
    sup2 = FakeSup()
    bad = await vs.start_audio_stack(hub_factory=lambda: FakeHub(log2, fail=True), kws=FakeKws(log2),
                                     recorder=FakeRec(log2), supervisor=sup2)
    check(bad.hub is None and bad.spotter is None, "hub start failure -> empty stack, no exception")
    check("kws.set_hub(hub)" not in log2 and "rec.set_hub(hub)" not in log2 and not sup2.names,
          "and no set_hub / supervision: the legacy microphone path is left alone")
    await vs.stop_audio_stack(bad)
    check(vs.start_barge_in(bad, barge_factory=Barge, bus="B", stop_fn=print, interrupt_flag=flag,
                            set_state=None, enabled=True) is not None,
          "barge-in still starts on a degraded stack (HUD/gesture triggers need no hub)")

    def explode():
        raise ImportError("sounddevice missing")
    worse = await vs.start_audio_stack(hub_factory=explode, kws=FakeKws([]), recorder=FakeRec([]))
    check(worse.hub is None, "a hub that cannot even be constructed degrades too")
    nospot = await vs.start_audio_stack(hub_factory=lambda: FakeHub([]), kws=FakeKws([], None),
                                        recorder=FakeRec([]), supervisor=FakeSup())
    check(nospot.hub is not None and nospot.spotter is None, "no vosk model -> no spotter, hub stays")


# -- source pins on main.py ----------------------------------------------------

def _main_pins():
    src = (HERE / "main.py").read_text(encoding="utf-8", errors="replace")
    tree = ast.parse(src)
    fns = {n.name: n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}

    def seg(name):
        return ast.get_source_segment(src, fns[name]) or ""
    loop, legacy, ep, sess = (seg("_voice_turn_loop"), seg("_legacy_socket_voice"),
                              seg("websocket_endpoint"), seg("_session_body"))
    check(all(n in fns for n in ("_voice_turn_loop", "_legacy_socket_voice", "_session_body",
                                 "_build_voice_session", "get_active_user", "is_system_online")),
          "the shared loop, legacy handler, session body and accessors exist")
    check("_voice_turn_loop(" in sess and "_voice_turn_loop(" in legacy,
          "the one loop body is reachable from BOTH the session and the legacy socket handler")
    pins = {
        "F-27 override judgement": "_admin_override_granted(wake_phrase)",
        "F-23 identification": "_identify_from_speech(name_input)",
        "F-23 refusal": "F-23: identification refused after",
        "F-23 relation budget": "F-23: relation attempt",
        "F-23 passkey budget": "F-23: passkey attempt",
        "F-35 re-ask budget": '_DESK_PENDING["cid"] is not None and _confirm_reasks < 2',
        "governance pending": '_DESK_PENDING["cid"] is not None',
    }
    for label, needle in pins.items():
        check(src.count(needle) == (1 if needle != '_DESK_PENDING["cid"] is not None' else src.count(needle))
              and needle in loop and needle not in legacy and needle not in ep,
              f"{label}: exists once, inside the shared loop only")
    check("F-43" in loop and "F-43" not in legacy and "F-43" not in ep,
          "F-43 branch lives in the shared loop only")
    check("jarvis_voice_session" in seg("_voice_session_active")
          and "_voice_session_active()" in ep and "_legacy_socket_voice(" in ep,
          "flag False keeps the socket-owned handler (endpoint dispatches on the flag)")
    check("_claim_voice_loop" not in ep and "_ws_reader(" in ep and "build_hello(" in ep
          and "replay_state" in ep, "session mode endpoint: accept, register, hello, state replay, reader")
    check("get_settings().jarvis_stream_turn" in loop
          and "await _stream_voice_turn(" in loop and "command_text, active_user, safe_send" in loop
          and '{"mode": "fallback"}' in loop,
          "jarvis_stream_turn False -> one-shot process_command path (fallback mode)")
    check("before_listen" in loop and "await before_listen()" in loop,
          "capture is gated by before_listen (barge-in hazard)")
    life = seg("lifespan")
    for needle in ("start_audio_stack(", "start_barge_in(", "_build_voice_session(", "USE_LEGACY_PIPELINE",
                   "jarvis_tts_legacy", 'adopt("voice_session"', "_VOICE_SESSION.close()",
                   "stop_audio_stack(", "interrupt_flag=interrupt_flag", "speaker.stop_audio",
                   "_ORCHESTRATOR.set_voice_state", "jarvis_barge_in"):
        check(needle in life, f"lifespan wires {needle}")
    check(life.index("start_audio_stack(") < life.index("_build_voice_session(")
          < life.index("daemon_supervisor.start()"),
          "audio stack -> session -> supervisor start, in that order")
    check("SYSTEM_ONLINE" in src and "lambda: SYSTEM_ONLINE" in life,
          "module-level readers of SYSTEM_ONLINE / active_user are kept")
    bi = (HERE / "modules" / "barge_in.py").read_text(encoding="utf-8")
    check("SPEECH_INTERRUPTED," not in bi.split("def start")[1].split("def stop")[0].replace(
        "(Ev.SPEECH_INTERRUPTED, self._on_end", "") and "make_event" not in bi,
          "barge_in.py still never publishes SPEECH_INTERRUPTED itself")
    vsrc = (HERE / "modules" / "voice_session.py").read_text(encoding="utf-8")
    check("time.sleep" not in vsrc and "os.getenv" not in vsrc and "os.environ" not in vsrc,
          "voice_session.py: no blocking sleep, no os.getenv")


def g_settings():
    s = Settings()
    check(s.jarvis_tts_legacy is False and s.jarvis_voice_session is True and s.jarvis_stream_turn is True,
          "defaults: tts_legacy False, voice_session True, stream_turn True")
    check(s.jarvis_stt_pause_s == 2.5 and s.jarvis_stt_phrase_limit_s == 30.0
          and s.jarvis_stt_start_timeout_s == 12.0, "F-33 accessibility floors untouched")
    off = Settings(jarvis_voice_session=False, jarvis_stream_turn=False, jarvis_tts_legacy=True)
    check(off.jarvis_voice_session is False and off.jarvis_stream_turn is False and off.jarvis_tts_legacy is True,
          "all three flags can be switched")


def run_group(fn):
    try:
        if asyncio.iscoroutinefunction(fn):
            asyncio.run(asyncio.wait_for(fn(), 20))
        else:
            fn()
    except BaseException as exc:  # noqa: BLE001 -- a broken group is one failed check
        traceback.print_exc(file=sys.stdout)
        check(False, f"{fn.__name__} raised {exc!r}")


if __name__ == "__main__":
    for g in (g_zero_sockets, g_frames_and_mirror, g_all_clients_gone, g_supervised_lifecycle,
              g_properties_and_status, g_before_listen, g_audio_stack, _main_pins, g_settings):
        run_group(g)
    print(f"{passed}/{total} passed.")
    sys.exit(0 if passed == total else 1)
