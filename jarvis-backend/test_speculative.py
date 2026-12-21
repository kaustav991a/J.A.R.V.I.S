import modules.utf8_stdout  # noqa: F401
"""
test_speculative.py - WP-2.8 speculative pre-think.

Fakes only: bus, stream function, memory, speaker. `brain.process_command_stream` is
executed for real (stubbed LLM) for the persist=False pins, and main.py's
`_stream_voice_turn` is lifted out of main.py's SOURCE by AST (importing main would start
the world) to prove the replay path.
"""
import ast
import asyncio
import inspect
import pathlib
import sys
import threading
import traceback

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

_results = []


def check(label, cond):
    _results.append(bool(cond))
    print(("PASS  " if cond else "FAIL  ") + label)


def group(fn):
    try:
        fn()
    except Exception:  # noqa: BLE001
        _results.append(False)
        print(f"FAIL  {fn.__name__} raised")
        traceback.print_exc(file=sys.stdout)


import brain  # noqa: E402
from modules import fast_path as _fast_path  # noqa: E402
from modules import speculative  # noqa: E402
from modules.contracts import Ev, Source, TranscriptPayload, make_event  # noqa: E402
from modules.speculative import Speculator, normalise  # noqa: E402

WAIT = 5.0


class FakeBus:
    def __init__(self):
        self.subs = []
        self.unsubbed = 0

    def subscribe(self, pattern, handler, *, name, **kw):
        self.subs.append((pattern, handler, name))

        def un():
            self.unsubbed += 1
        return un


def partial(text, provisional):
    return make_event(Ev.VOICE_PARTIAL, Source.VOICE,
                      TranscriptPayload(text=text, final=False, engine="vosk",
                                        provisional=provisional))


class Rig:
    """A Speculator over a scripted stream_fn that records every call."""

    def __init__(self, script=None, *, pressure=False, enabled=True, gate=None, now=None):
        self.calls = []
        self.cancels = []
        self.bus = FakeBus()
        self.gate = gate
        self.script = script if script is not None else [("sentence", "Hello, Sir."),
                                                         ("final", "Hello, Sir.")]
        self.persist_seen = []
        self.clock_now = now or [100.0]

        def stream_fn(text, user, *, cancel, persist=True):
            self.calls.append((text, user))
            self.cancels.append(cancel)
            self.persist_seen.append(persist)
            for ev in self.script:
                if ev == "WAIT":
                    # block until released OR cancelled (a real stream checks cancel per chunk)
                    while not cancel.is_set() and not self.gate.is_set():
                        threading.Event().wait(0.005)
                    if cancel.is_set():
                        return
                    continue
                yield ev
        self.sp = Speculator(bus=self.bus, stream_fn=stream_fn, pressure_fn=lambda: pressure,
                             clock=lambda: self.clock_now[0], user_fn=lambda: "KAUSTAV",
                             enabled=enabled)
        self.sp.start()

    @property
    def handler(self):
        return self.bus.subs[0][1]

    def wait_finished(self):
        spec = self.sp._current
        if spec is not None and spec.thread is not None:
            spec.thread.join(WAIT)
        return spec


# --------------------------------------------------------------------------
def t_start_once():
    r = Rig()
    check("subscribes to VOICE_PARTIAL once", [(s[0], s[2]) for s in r.bus.subs]
          == [(Ev.VOICE_PARTIAL, "speculator")])
    r.handler(partial("what is the time", False))
    check("a non-provisional partial starts nothing", r.sp.started == 0 and not r.calls)
    r.handler(partial("what is the time", True))
    r.wait_finished()
    check("a provisional partial starts exactly one speculation", r.sp.started == 1 and len(r.calls) == 1)
    check("it is run with persist=False and the active user", r.persist_seen == [False]
          and r.calls == [("what is the time", "KAUSTAV")])
    r.handler(partial("what is the time", True))
    r.handler(partial("what is the time please", True))
    check("a second provisional in the same utterance does not start another",
          r.sp.started == 1 and len(r.calls) == 1)
    r.sp.stop()


def t_resume_discards():
    gate = threading.Event()
    r = Rig([("sentence", "One."), "WAIT", ("sentence", "Two."), ("final", "One. Two.")], gate=gate)
    r.handler(partial("tell me a story", True))
    spec = r.sp._current
    deadline = threading.Event()
    for _ in range(400):
        if spec.events():
            break
        deadline.wait(0.005)
    check("worker buffered the first sentence", ("sentence", "One.") in spec.events())
    r.handler(partial("tell me a story about dragons", False))
    check("resumed speech sets the cancel event", r.cancels[0].is_set())
    check("resumed speech drops the buffer and the current speculation",
          spec.events() == [] and r.sp._current is None)
    spec.thread.join(WAIT)
    check("worker thread ended after cancel", not spec.thread.is_alive())
    check("resumed speech consumed the utterance's one speculation",
          (r.handler(partial("tell me a story about dragons", True)) or True) and r.sp.started == 1)
    check("take after a discard returns None", r.sp.take("tell me a story about dragons") is None)
    # an identical (non-differing) non-provisional partial is NOT a resume
    r2 = Rig([("sentence", "Hi."), ("final", "Hi.")])
    r2.handler(partial("hello there", True))
    r2.handler(partial("Hello there!", False))
    check("a non-provisional partial with the same text does not cancel",
          not r2.cancels[0].is_set() and r2.sp._current is not None)
    r.sp.stop()
    r2.sp.stop()


def t_mismatch_zero_side_effects():
    mem = FakeMem()
    spoken = []
    dispatched = []
    brain_state = _prep_brain(mem, ["The time is nine, Sir."])
    sp_bus = FakeBus()
    sp = Speculator(bus=sp_bus, stream_fn=brain.process_command_stream,
                    pressure_fn=lambda: False, user_fn=lambda: "KAUSTAV")
    sp.start()
    sp_bus.subs[0][1](partial("what time is it", True))
    spec = sp._current
    spec.thread.join(WAIT)
    check("speculation finished with its sentence buffered",
          [e for e in spec.events() if e[0] == "sentence"] == [("sentence", "The time is nine, Sir.")])
    got = sp.take("what is the weather")
    check("mismatch: take returns None", got is None)
    check("mismatch: buffer dropped and cancel set", spec.events() == [] and spec.cancel.is_set())
    check("mismatch: fake memory untouched", mem.buf == [])
    check("mismatch: nothing spoken, no action dispatched", spoken == [] and dispatched == []
          and not hasattr(sp, "dispatch") and not hasattr(sp, "speak"))
    check("mismatch: process_command never called", brain_state["pc_calls"] == [])
    sp.stop()


def t_match_replay_then_live():
    gate = threading.Event()
    r = Rig([("sentence", "One."), ("sentence", "Two."), "WAIT", ("sentence", "Three."),
             ("final", "One. Two. Three.")], gate=gate)
    r.handler(partial("count to three", True))
    spec = r.sp._current
    for _ in range(400):
        if len(spec.events()) >= 2:
            break
        threading.Event().wait(0.005)
    got = r.sp.take("Count to three.")      # normalised equal: case + punctuation ignored
    check("match: take hands the same in-flight speculation over", got is spec and r.sp._current is None)
    live = []
    done = threading.Event()

    def sink(ev):
        if ev is None:
            done.set()
        else:
            live.append(ev)

    buffered, finished = got.attach(sink)
    check("match: buffered sentences come first, in order",
          buffered == [("sentence", "One."), ("sentence", "Two.")] and finished is False)
    gate.set()
    check("match: live stream continues into the sink and ends", done.wait(WAIT)
          and live == [("sentence", "Three."), ("final", "One. Two. Three.")])
    check("match: counted as a hit", r.sp.hits == 1)
    spec.thread.join(WAIT)
    r.sp.stop()
    # already-finished speculation: everything is in the buffer, sink never called
    r3 = Rig()
    r3.handler(partial("say hello", True))
    s3 = r3.wait_finished()
    hit = r3.sp.take("say hello")
    b3, f3 = hit.attach(lambda ev: live.append(("late", ev)))
    check("match on a finished speculation returns everything buffered", f3 is True and len(b3) == 2
          and ("late", None) not in live)
    r3.sp.stop()
    check("normaliser ignores case, punctuation, spacing", normalise("  Hello,   World! ") == "hello world")


def t_action_held_never_dispatched():
    raw = '{"actions": [{"action_type": "os_control", "target": "mute"}]}'
    r = Rig([("action", raw), ("final", "")])
    dispatched = []
    r.handler(partial("mute the volume", True))
    spec = r.wait_finished()
    check("the action is held in the buffer, unexecuted",
          ("action", raw) in spec.events() and dispatched == [])
    check("the speculator has no dispatch collaborator at all",
          not any(k in inspect.signature(Speculator.__init__).parameters
                  for k in ("dispatch", "execute", "speak", "act_fn")))
    got = r.sp.take("mute the volume")
    check("only after confirmation is the action returned (to the caller, not run)",
          got is not None and ("action", raw) in got.events() and dispatched == [])
    r2 = Rig([("action", raw), ("final", "")])
    r2.handler(partial("mute the volume", True))
    r2.wait_finished()
    check("unconfirmed action is discarded", r2.sp.take("unmute the volume") is None
          and dispatched == [])
    r.sp.stop()
    r2.sp.stop()


def t_not_speculable():
    r = Rig([("final", "")])
    r.handler(partial("what time is it", True))
    r.wait_finished()
    check("a delegated/fast-path turn (single empty final) is not speculable -> take None",
          r.sp.take("what time is it") is None)
    r.sp.stop()


def t_pressure_and_flag():
    r = Rig(pressure=True)
    r.handler(partial("anything", True))
    check("pressure: no speculation started", r.sp.started == 0 and not r.calls and r.sp._current is None)
    r.sp.stop()
    r = Rig(enabled=False)
    check("flag off: no subscription", r.bus.subs == [] and r.sp.start() is False)
    check("flag off: take is a no-op", r.sp.take("x") is None)
    r.sp.stop()
    from modules.config import Settings
    check("jarvis_speculative defaults to False", Settings.model_fields["jarvis_speculative"].default is False)
    main_src = (HERE / "main.py").read_text(encoding="utf-8", errors="replace")
    check("main builds the Speculator only behind the flag",
          "_st.jarvis_speculative and _st.jarvis_stream_turn" in main_src)
    # default pressure reader follows llm_router's real breaker state
    from modules import llm_router
    saved = dict(llm_router._cloud_down_until)
    try:
        llm_router._cloud_down_until.clear()
        calm = speculative.llm_pressure()
        llm_router._cloud_down_until["gemini"] = speculative.time.monotonic() + 60
        hot = speculative.llm_pressure()
    finally:
        llm_router._cloud_down_until.clear()
        llm_router._cloud_down_until.update(saved)
    check("default pressure_fn reads the router's open circuit breakers", calm is False and hot is True)


def t_stale_and_reset():
    now = [100.0]
    r = Rig(now=now)
    r.handler(partial("hello", True))
    r.wait_finished()
    now[0] += 500
    check("a stale speculation is discarded on take", r.sp.take("hello") is None)
    r.handler(partial("hello", True))
    r.wait_finished()
    r.sp.reset()
    check("reset drops the speculation and re-arms the utterance", r.sp._current is None)
    r.handler(partial("hello again", True))
    check("after reset a new utterance may speculate", r.sp.started == 3 or r.sp.started == 2)
    r.sp.stop()


def t_stop_joins():
    gate = threading.Event()
    r = Rig([("sentence", "x."), "WAIT"], gate=gate)
    r.handler(partial("long running", True))
    spec = r.sp._current
    check("worker is alive while the stream blocks", spec.thread.is_alive())
    r.sp.stop()
    check("stop cancels and joins the worker (no leak)", not spec.thread.is_alive()
          and r.bus.unsubbed == 1 and r.sp._threads == [])


# ------------------------- brain: persist=False ---------------------------
class FakeMem:
    def __init__(self):
        self.buf = []

    def get_working_memory(self, user=None):
        return list(self.buf)

    def add_to_working_memory(self, role, content, user=None):
        self.buf.append({"role": role, "content": content})

    def get_context_window(self, limit=None, user=None):
        return list(self.buf)

    def recall_semantic_context(self, *a, **k):
        return ""


class FakeEpi:
    def recall_past_sessions(self, *a, **k):
        return ""


class FakeMM:
    def get_balanced_memories_for_prompt(self, *a, **k):
        return []

    def format_memory_block(self, *a, **k):
        return ""


def _prep_brain(mem, chunks, *, force_json=False, likely=False, fp=None):
    state = {"pc_calls": []}

    def fake_llm(**kw):
        def gen():
            for c in chunks:
                yield c
        return gen()

    def fake_pc(*a, **k):
        state["pc_calls"].append(a)
        return "delegated reply."

    brain.memory = mem
    brain.episodic_memory = FakeEpi()
    brain.memory_manager = FakeMM()
    brain.classify_intent = lambda t: {"intent": "CHAT", "brevity_mode": False, "classified": True}
    brain.get_persona_instructions = lambda u: f"PERSONA[{u}]"
    brain.build_dynamic_prompt = lambda *a, **k: a[2]
    brain._should_force_action_json = lambda t: force_json
    brain._action_likely = lambda t: likely
    brain.universal_llm_call = fake_llm
    brain.process_command = fake_pc
    _fast_path.match = lambda t: fp
    return state


def _run_stream(text, **kw):
    return list(brain.process_command_stream(text, "KAUSTAV", cancel=threading.Event(), **kw))


def t_brain_persist_false():
    mem = FakeMem()
    st = _prep_brain(mem, ["It is a fine ", "evening, Sir. ", "The sky is clear."])
    evs = _run_stream("how is the evening", persist=False)
    check("persist=False: sentences still streamed", [t for k, t in evs if k == "sentence"]
          == ["It is a fine evening, Sir.", "The sky is clear."])
    check("persist=False: ZERO working-memory writes", mem.buf == [])
    check("persist=False: process_command never called", st["pc_calls"] == [])

    mem = FakeMem()
    raw = '{"actions": [{"action_type": "os_control", "target": "mute"}]}'
    st = _prep_brain(mem, [raw])
    evs = _run_stream("do the thing", persist=False)
    check("persist=False: streamed action emitted, no stub written",
          [k for k, _ in evs] == ["action", "final"] and mem.buf == [])

    mem = FakeMem()
    st = _prep_brain(mem, ["x."], likely=True)
    evs = _run_stream("open notepad", persist=False)
    check("persist=False: a would-be-delegated turn ends with a single empty final",
          evs == [("final", "")] and st["pc_calls"] == [] and mem.buf == [])

    mem = FakeMem()
    st = _prep_brain(mem, ["x."], fp={"say": "It's 5:00 PM, Sir."})
    evs = _run_stream("what time is it", persist=False)
    check("persist=False: a fast_path hit ends with a single empty final, no write",
          evs == [("final", "")] and mem.buf == [])

    mem = FakeMem()
    st = _prep_brain(mem, ["x."], likely=True)
    evs = _run_stream("open notepad")
    check("default persist=True still delegates to process_command",
          st["pc_calls"] and evs and evs[-1][0] == "final")
    mem = FakeMem()
    _prep_brain(mem, ["Fine, Sir."])
    evs = _run_stream("how are you")
    check("default persist=True still writes user then assistant",
          [m["role"] for m in mem.buf] == ["user", "assistant"] and mem.buf[1]["content"] == "Fine, Sir.")
    sig = inspect.signature(brain.process_command_stream)
    check("persist defaults to True (keyword-only)", sig.parameters["persist"].default is True
          and sig.parameters["persist"].kind is inspect.Parameter.KEYWORD_ONLY)
    body = inspect.getsource(brain.process_command_stream)
    check("source pin: the stream's memory writes sit behind persist",
          "if text and persist:" in body and body.count("if persist:") >= 2
          and "if _fp is not None and not persist:" in body and "if not persist:" in body)

    # commit helper mirrors the persisted shape
    mem = FakeMem()
    _prep_brain(mem, ["It is a fine ", "evening, Sir."])
    spec_evs = _run_stream("how is the evening", persist=False)
    brain.commit_stream_turn("how is the evening", spec_evs)
    mem2 = FakeMem()
    _prep_brain(mem2, ["It is a fine ", "evening, Sir."])
    _run_stream("how is the evening")
    check("commit_stream_turn writes exactly what a persisted run writes", mem.buf == mem2.buf and mem.buf)
    mem = FakeMem()
    _prep_brain(mem, ["x."])
    check("commit of an empty stream writes nothing",
          brain.commit_stream_turn("x", [("final", "")]) is False and mem.buf == [])
    mem = FakeMem()
    _prep_brain(mem, ["x."])
    brain.commit_stream_turn("do it", [("action", raw), ("final", "")])
    check("commit of an action writes the executed stub",
          [m["content"] for m in mem.buf] == ["do it", "[Executed: os_control. Done.]"])


# ------------------------- main.py replay bridge --------------------------
def _load_bridge(commit_calls):
    src = (HERE / "main.py").read_text(encoding="utf-8", errors="replace")
    tree = ast.parse(src)
    fn = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "_stream_voice_turn")
    spoke = []

    class FakeSpeaker:
        @staticmethod
        async def speak_stream(it, **_kw):
            out = []
            async for s in it:
                spoke.append(s)
                out.append(s)
            return " ".join(out)

    fresh = []

    def fresh_stream(text, user, *, cancel):
        fresh.append(text)
        yield ("sentence", "Fresh.")
        yield ("final", "Fresh.")

    def commit(text, events, user="KAUSTAV"):
        commit_calls.append((text, list(events)))

    ns = {"asyncio": asyncio, "threading": threading, "speaker": FakeSpeaker,
          "interrupt_flag": asyncio.Event(), "_STREAM_TURN_TASKS": set(),
          "process_command_stream": fresh_stream, "commit_stream_turn": commit}
    exec(compile(ast.fix_missing_locations(ast.Module(body=[fn], type_ignores=[])), "main.py", "exec"), ns)
    return ns, spoke, fresh


def t_replay_bridge():
    frames = []

    async def send(d):
        frames.append(d)

    # spoken replay: buffered + live, same speak_stream path, memory committed
    gate = threading.Event()
    r = Rig([("sentence", "One."), "WAIT", ("sentence", "Two."), ("final", "One. Two.")], gate=gate)
    r.handler(partial("count", True))
    spec = r.sp._current
    for _ in range(400):
        if spec.events():
            break
        threading.Event().wait(0.005)
    hit = r.sp.take("count")
    commits = []
    ns, spoke, fresh = _load_bridge(commits)
    threading.Timer(0.05, gate.set).start()
    res = asyncio.run(ns["_stream_voice_turn"]("count", "KAUSTAV", send, speculation=hit))
    check("replay: buffered then live sentences go through speak_stream in order",
          spoke == ["One.", "Two."] and res == {"mode": "spoken", "text": "One. Two."})
    check("replay: the skipped memory write is committed once, with what was consumed",
          len(commits) == 1 and commits[0][0] == "count"
          and [e for e in commits[0][1] if e[0] == "sentence"] == [("sentence", "One."), ("sentence", "Two.")])
    check("replay: nothing run afresh", fresh == [])
    r.sp.stop()

    # action replay: raw action returned for the unchanged governed dispatch
    raw = '{"actions": [{"action_type": "os_control", "target": "mute"}]}'
    r = Rig([("action", raw), ("final", "")])
    r.handler(partial("mute", True))
    r.wait_finished()
    hit = r.sp.take("mute")
    commits = []
    ns, spoke, fresh = _load_bridge(commits)
    res = asyncio.run(ns["_stream_voice_turn"]("mute", "KAUSTAV", send, speculation=hit))
    check("replay: an action comes back raw (mode=action), speaker never opened",
          res == {"mode": "action", "raw": raw} and spoke == [])
    check("replay: action commit happens at return, before the caller dispatches",
          len(commits) == 1 and commits[0][1] == [("action", raw)])
    r.sp.stop()

    # a finished-but-empty speculation falls back to a fresh stream
    spec = speculative.Speculation("hi", "hi", 0.0)
    spec._finish()
    commits = []
    ns, spoke, fresh = _load_bridge(commits)
    res = asyncio.run(ns["_stream_voice_turn"]("hi", "KAUSTAV", send, speculation=spec))
    check("replay: an empty speculation runs the turn normally", fresh == ["hi"] and spoke == ["Fresh."]
          and res["mode"] == "spoken" and commits == [])

    main_src = (HERE / "main.py").read_text(encoding="utf-8", errors="replace")
    check("latency payload carries speculative_hit", "speculative_hit=speculation is not None" in main_src)
    check("loop asks the speculator before starting a fresh stream",
          "speculator.take(command_text)" in main_src)


# ------------------------- VoiceSession wiring ----------------------------
def t_session_wiring():
    from modules.voice_session import VoiceSession

    class FakeSp:
        def __init__(self):
            self.log = []

        def start(self):
            self.log.append("start")

        def reset(self):
            self.log.append("reset")

        def stop(self):
            self.log.append("stop")

    class Own:
        def claim(self, who):
            return True

        def owns(self, who):
            return True

        def release(self, who):
            pass

        def wait_for_mic_release(self):
            return True

    async def body(s):
        return None

    async def bcast(d):
        return None

    async def go():
        sp = FakeSp()
        s = VoiceSession(run_body=body, broadcast=bcast, ownership=Own(), speculator=sp)
        t = s.start(lambda coro, name: asyncio.ensure_future(coro))
        await s.before_listen()
        await asyncio.sleep(0.05)
        await s.close()
        await asyncio.sleep(0)
        plain = VoiceSession(run_body=body, broadcast=bcast, ownership=Own())
        return sp.log, plain.speculator, t

    log, plain, _t = asyncio.run(go())
    check("session starts the speculator, resets it per listen, stops it on close",
          log == ["start", "reset", "stop"])
    check("session.speculator is None when off", plain is None)


if __name__ == "__main__":
    for g in (t_start_once, t_resume_discards, t_mismatch_zero_side_effects, t_match_replay_then_live,
              t_action_held_never_dispatched, t_not_speculable, t_pressure_and_flag, t_stale_and_reset,
              t_stop_joins, t_brain_persist_false, t_replay_bridge, t_session_wiring):
        group(g)
    passed = sum(_results)
    total = len(_results)
    print(f"{passed}/{total} passed.")
    sys.exit(0 if passed == total else 1)
