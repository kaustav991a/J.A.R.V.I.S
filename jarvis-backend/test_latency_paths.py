import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_latency_paths.py - every voice turn publishes a latency record, with its
lane and where the time went.

WHY THIS EXISTS
---------------
WP-4.8 run 214046: `tools/measure_latency.py` saw first_token_ms p50 4.05 s and
first_sentence-to-audio 1.81 s, and could say nothing about either.

  * `main._stream_voice_turn` published VOICE_LATENCY only at the end of a
    SPOKEN turn. Its two early returns, an action reply and a stream failure
    before the first sentence, published nothing. So every "open X" or "mute"
    turn, and every turn the brain delegated to process_command and that came
    back as an action, was missing from the numbers.
  * Nothing timed the steps inside the endpoint-to-first-token window
    (classify_intent, the Ollama probe, the main model's time to first token)
    or the first clip's synthesis. 4.05 s was one number with no parts.

Now every exit publishes one record tagged with `path` (stream / action /
delegated / fast_path / fallback). Each record carries the per-step durations
that `modules.turn_timing` collected for that turn and no other. The steps
reach the brain thread and the speaker's synth tasks, but not the speculative
stream. measure_latency reports paths and steps without changing the judged
stages.

Fakes only: no network (requests.get is stubbed), no audio device, no model.
"""
import ast
import asyncio
import contextlib
import io
import json
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path
from types import SimpleNamespace

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "tools"))

from modules import turn_timing as tt  # noqa: E402

_checks = 0
_fails: list[str] = []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")


def _has(name):
    ok = hasattr(tt, name)
    check(ok, f"turn_timing.{name} exists")
    return ok


# ── turn_timing: one record per turn, reaching what the turn runs ───────────
def test_step_record_reaches_the_turn_and_nothing_else():
    if not (_has("begin_turn") and _has("note_step") and _has("note_path")):
        return
    rec = tt.begin_turn()
    tt.note_step("classify_intent_ms", 10.0)
    tt.note_step("classify_intent_ms", 5.5)              # it ran twice: summed
    tt.note_step("main_llm_ttft_ms", 300.0, first_only=True)
    tt.note_step("main_llm_ttft_ms", 900.0, first_only=True)
    tt.note_path("delegated")
    tt.note_path("stream")                               # first note wins
    check(rec["steps"].get("classify_intent_ms") == 15.5, f"repeat steps sum ({rec['steps']})")
    check(rec["steps"].get("main_llm_ttft_ms") == 300.0, "first_only keeps the first")
    check(rec["path"] == "delegated", "the brain's first lane note wins")

    async def inside():
        await asyncio.to_thread(tt.note_step, "ollama_probe_ms", 7.0)   # the brain thread
        await asyncio.ensure_future(tt.timed(asyncio.sleep(0.02), "tts_synth_ms"))

        def speculation():                               # its own thread, started apart
            tt.note_step("classify_intent_ms", 999.0)
        th = threading.Thread(target=speculation)
        th.start()
        th.join()
    asyncio.run(inside_wrapper(rec, inside))
    check(rec["steps"].get("ollama_probe_ms") == 7.0, "a to_thread worker writes this turn's record")
    check((rec["steps"].get("tts_synth_ms") or 0) >= 15.0,
          f"a task spawned in the turn writes it too ({rec['steps'].get('tts_synth_ms')})")
    check(rec["steps"].get("classify_intent_ms") == 15.5,
          "a plain thread (the speculative stream) does not")
    tt.end_turn()
    tt.note_step("tts_synth_ms", 1.0)
    check(not tt.turn_open() and rec["steps"]["tts_synth_ms"] < 1000,
          "after end_turn nothing more is written")


async def inside_wrapper(rec, fn):
    # asyncio.run gives a fresh context copy of the caller's: re-open the same
    # record inside it, as _stream_voice_turn does inside the voice-loop task.
    tt._turn.set(rec)
    await fn()


# ── main._stream_voice_turn: every exit publishes, tagged ───────────────────
def _load_bridge(events_factory, speak=None):
    src = (HERE / "main.py").read_text(encoding="utf-8", errors="replace")
    tree = ast.parse(src)
    fn = next(n for n in tree.body
              if isinstance(n, ast.AsyncFunctionDef) and n.name == "_stream_voice_turn")

    class FakeSpeaker:
        @staticmethod
        async def speak_stream(it, on_first_audio=None):
            out = []
            async for s in it:
                out.append(s)
                if len(out) == 1:
                    if speak:
                        await speak()
                    if on_first_audio:
                        on_first_audio()
            return " ".join(out)

    ns = {"asyncio": asyncio, "threading": threading, "speaker": FakeSpeaker,
          "interrupt_flag": asyncio.Event(), "_STREAM_TURN_TASKS": set(),
          "process_command_stream": events_factory,
          "commit_stream_turn": lambda *a, **k: None}
    exec(compile(ast.fix_missing_locations(ast.Module(body=[fn], type_ignores=[])),
                 "main.py", "exec"), ns)
    return ns


def _run_turn(events_factory, speak=None, **kw):
    published = []

    class _Bus:
        def publish_threadsafe(self, ev):
            published.append(ev.payload)

    import modules.event_bus as eb
    saved = eb.get_bus
    eb.get_bus = lambda: _Bus()

    async def send(d):
        pass

    try:
        ns = _load_bridge(events_factory, speak)
        with contextlib.redirect_stdout(io.StringIO()):
            res = asyncio.run(ns["_stream_voice_turn"](
                "x", "KAUSTAV", send, endpoint_t=time.monotonic() - 0.4,
                wake_ms=50.0, stt_ms=300.0, **kw))
    finally:
        eb.get_bus = saved
    return res, published


def _note(name, ms, **kw):
    fn = getattr(tt, "note_step", None)
    if fn:
        fn(name, ms, **kw)


def _lane(p):
    fn = getattr(tt, "note_path", None)
    if fn:
        fn(p)


def test_an_action_turn_publishes_its_record():
    def events(text, user, *, cancel):
        _note("classify_intent_ms", 120.0)
        time.sleep(0.02)
        tt.mark_first_token()
        _note("main_llm_ttft_ms", 900.0, first_only=True)
        yield ("action", '{"actions": [{"action_type": "mute"}]}')
        yield ("final", "")

    res, pub = _run_turn(events)
    p = pub[-1] if pub else {}
    check(res.get("mode") == "action", "the action still returns raw for the governed dispatch")
    check(len(pub) == 1, f"an action turn publishes exactly one record ({len(pub)})")
    check(p.get("path") == "action", f"tagged path=action ({p.get('path')})")
    check(isinstance(p.get("action_ms"), float) and p["action_ms"] >= 400.0,
          f"action_ms is measured from the endpoint ({p.get('action_ms')})")
    check(p.get("stt_ms") == 300.0 and p.get("wake_ms") == 50.0, "the stamps ride along")
    check(isinstance(p.get("first_token_ms"), float), "first_token_ms too")
    check(p.get("classify_intent_ms") == 120.0 and p.get("main_llm_ttft_ms") == 900.0,
          f"the brain thread's steps are in it ({p})")
    check("first_audio_ms" not in p, "no first_audio_ms: the dispatch speaks later")


def test_a_delegated_turn_is_tagged_delegated():
    def events(text, user, *, cancel):
        _lane("delegated")
        with (tt.step("process_command_ms") if hasattr(tt, "step")
              else contextlib.nullcontext()):
            time.sleep(0.03)
        yield ("action", '{"actions": [{"action_type": "open_app"}]}')
        yield ("final", "")

    _res, pub = _run_turn(events)
    p = pub[-1] if pub else {}
    check(p.get("path") == "delegated", f"a delegated action is tagged delegated ({p.get('path')})")
    check((p.get("process_command_ms") or 0) >= 25.0,
          f"with process_command's time ({p.get('process_command_ms')})")

    def spoken(text, user, *, cancel):
        _lane("delegated")
        yield ("sentence", "Done, sir.")
        yield ("final", "Done, sir.")

    res, pub = _run_turn(spoken)
    p = pub[-1] if pub else {}
    check(res.get("mode") == "spoken" and p.get("path") == "delegated",
          f"a delegated SPOKEN reply is tagged delegated too ({p.get('path')})")


def test_a_streamed_turn_carries_its_steps_and_the_first_synth():
    async def synth():
        if hasattr(tt, "timed"):
            await tt.timed(asyncio.sleep(0.03), "tts_synth_ms")

    def events(text, user, *, cancel):
        _note("classify_intent_ms", 80.0)
        _note("ollama_probe_ms", 600.0)
        tt.mark_first_token()
        _note("main_llm_ttft_ms", 1500.0, first_only=True)
        yield ("sentence", "Hello there.")
        yield ("final", "Hello there.")

    res, pub = _run_turn(events, speak=synth)
    p = pub[-1] if pub else {}
    check(res.get("mode") == "spoken" and len(pub) == 1, "one record for a spoken turn")
    check(p.get("path") == "stream", f"tagged path=stream ({p.get('path')})")
    for k, v in (("classify_intent_ms", 80.0), ("ollama_probe_ms", 600.0),
                 ("main_llm_ttft_ms", 1500.0)):
        check(p.get(k) == v, f"{k} published ({p.get(k)})")
    check((p.get("tts_synth_ms") or 0) >= 25.0,
          f"tts_synth_ms from the speaker's task ({p.get('tts_synth_ms')})")
    check("first_sentence_ms" in p and "first_audio_ms" in p, "the judged stages are unchanged")


def test_a_failed_stream_publishes_a_fallback_record():
    def failing(text, user, *, cancel):
        _note("classify_intent_ms", 90.0)
        raise RuntimeError("provider down")
        yield  # pragma: no cover

    res, pub = _run_turn(failing)
    p = pub[-1] if pub else {}
    check(res.get("mode") == "fallback", "the turn still falls back to process_command")
    check(len(pub) == 1 and p.get("path") == "fallback",
          f"and the attempt is on record as path=fallback ({pub})")
    check(p.get("classify_intent_ms") == 90.0, "with the steps it got through")


def test_turns_do_not_share_steps():
    def first(text, user, *, cancel):
        _note("ollama_probe_ms", 600.0)
        yield ("sentence", "A.")
        yield ("final", "A.")

    def second(text, user, *, cancel):
        yield ("sentence", "B.")
        yield ("final", "B.")

    _r, a = _run_turn(first)
    _r, b = _run_turn(second)
    check(a and a[-1].get("ollama_probe_ms") == 600.0, "turn 1 has its probe")
    check(b and "ollama_probe_ms" not in b[-1], f"turn 2 does not inherit it ({b[-1] if b else b})")


def test_main_publishes_on_every_exit():
    src = (HERE / "main.py").read_text(encoding="utf-8", errors="replace")
    body = src[src.index("async def _stream_voice_turn("):src.index("# LATENCY OPTIMISATION")]
    for tag in ('_publish_latency("action")', '_publish_latency("fallback")',
                '_publish_latency("stream")'):
        check(tag in body, f"_stream_voice_turn calls {tag}")
    check(body.index('_publish_latency("action")') < body.index('return {"mode": "action"'),
          "the action exit publishes before it returns")


# ── the real producers note their steps ─────────────────────────────────────
class _Mem:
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


def _brain_turn(*, fp=None, delegated=False):
    import brain
    from modules import fast_path

    def fake_llm(**kw):
        def gen():
            time.sleep(0.03)                      # the model's time to first token
            yield "Hello there. "
            yield "All good."
        return gen()

    def slow_classify(t):
        time.sleep(0.02)
        return {"intent": "CHAT", "brevity_mode": False, "classified": True}

    names = ("memory", "episodic_memory", "memory_manager", "classify_intent",
             "get_persona_instructions", "build_dynamic_prompt",
             "_should_force_action_json", "_action_likely", "universal_llm_call",
             "process_command")
    saved = {n: getattr(brain, n) for n in names}
    saved_fp = fast_path.match
    brain.memory = _Mem()
    brain.episodic_memory = SimpleNamespace(recall_past_sessions=lambda *a, **k: "")
    brain.memory_manager = SimpleNamespace(get_balanced_memories_for_prompt=lambda *a, **k: [],
                                           format_memory_block=lambda *a, **k: "")
    brain.classify_intent = slow_classify
    brain.get_persona_instructions = lambda u: "PERSONA"
    brain.build_dynamic_prompt = lambda *a, **k: a[2]
    brain._should_force_action_json = lambda t: False
    brain._action_likely = lambda t: delegated

    def fake_process_command(text, user):
        time.sleep(0.03)
        return '{"actions": [{"action_type": "open_app", "target": "notepad"}]}'
    brain.process_command = fake_process_command
    brain.universal_llm_call = fake_llm
    fast_path.match = lambda t: fp
    rec = tt.begin_turn() if hasattr(tt, "begin_turn") else {"steps": {}, "path": None}
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            evs = list(brain.process_command_stream("hello", "KAUSTAV",
                                                    cancel=threading.Event()))
    finally:
        if hasattr(tt, "end_turn"):
            tt.end_turn()
        for n, v in saved.items():
            setattr(brain, n, v)
        fast_path.match = saved_fp
    return evs, rec


def test_the_brain_stream_notes_classify_ttft_and_its_lane():
    evs, rec = _brain_turn()
    s = rec["steps"]
    check(any(k == "sentence" for k, _ in evs), "the stream still speaks")
    check((s.get("classify_intent_ms") or 0) >= 15.0,
          f"classify_intent_ms is timed in the stream ({s.get('classify_intent_ms')})")
    check((s.get("main_llm_ttft_ms") or 0) >= 25.0,
          f"main_llm_ttft_ms = model call to first chunk ({s.get('main_llm_ttft_ms')})")
    check(rec["path"] is None, "a streamed turn names no special lane")

    evs, rec = _brain_turn(delegated=True)
    check(any(k == "action" for k, _ in evs), "a delegated turn still returns its action")
    check(rec["path"] == "delegated", f"the brain tags a delegated turn ({rec['path']})")
    check((rec["steps"].get("process_command_ms") or 0) >= 25.0,
          f"with process_command's time ({rec['steps'].get('process_command_ms')})")

    evs, rec = _brain_turn(fp={"say": "Done, sir."})
    check(rec["path"] == "fast_path", f"a fast_path hit is tagged fast_path ({rec['path']})")


def test_the_ollama_probe_is_timed():
    from modules import llm_router as lr
    saved = (lr.requests.get, lr._ollama_breaker_open, dict(lr._local_probe))

    def slow_refused(*a, **k):
        time.sleep(0.03)
        raise ConnectionError("refused")       # no network: the stub never dials

    lr.requests.get = slow_refused
    lr._ollama_breaker_open = lambda: False
    lr._local_probe.update(at=0.0, state="unknown", model=None)
    rec = tt.begin_turn() if hasattr(tt, "begin_turn") else {"steps": {}}
    try:
        state = lr._local_state("llama3.2:3b")
        cached = lr._local_state("llama3.2:3b")   # inside the TTL: no second probe
    finally:
        if hasattr(tt, "end_turn"):
            tt.end_turn()
        lr.requests.get, lr._ollama_breaker_open = saved[0], saved[1]
        lr._local_probe.clear()
        lr._local_probe.update(saved[2])
    ms = rec["steps"].get("ollama_probe_ms")
    check(state == "down" and cached == "down", "the probe still reports down")
    check(ms is not None and 25.0 <= ms < 1000.0,
          f"ollama_probe_ms is the one real probe, not the cache hit ({ms})")


class FakeOut:
    def __init__(self):
        self._end = 0.0

    def start(self, clip):
        self._end = time.monotonic() + clip.duration

    def busy(self):
        return time.monotonic() < self._end

    def stop(self):
        self._end = 0.0

    def play_effect(self, s):
        pass


def test_the_speaker_times_the_first_clip():
    import speaker

    async def synth(text, pitch, rate):
        await asyncio.sleep(0.04)                  # the cloud voice
        return b"mp3|" + text.encode()

    saved = (speaker._synth_mp3, speaker._decode_pcm16k, speaker.push_reference_pcm,
             speaker.USE_LOCAL_TTS, speaker.USE_LEGACY_PIPELINE)
    speaker._synth_mp3 = synth
    speaker._decode_pcm16k = lambda mp3: np.zeros(int(16000 * 0.05), dtype=np.int16)
    speaker.push_reference_pcm = lambda s: None
    speaker.USE_LOCAL_TTS = False
    speaker.USE_LEGACY_PIPELINE = False
    speaker._set_output(FakeOut())
    speaker.is_system_speaking = False

    async def sentences():
        for s in ("First one here.", "Second one here."):
            yield s

    out = {}

    async def run():
        out["rec"] = tt.begin_turn() if hasattr(tt, "begin_turn") else {"steps": {}}
        with contextlib.redirect_stdout(io.StringIO()):
            await speaker.speak_stream(sentences())
        if hasattr(tt, "end_turn"):
            tt.end_turn()
        with contextlib.redirect_stdout(io.StringIO()):
            await speaker.speak_text("Outside any turn.")

    try:
        asyncio.run(run())
    finally:
        (speaker._synth_mp3, speaker._decode_pcm16k, speaker.push_reference_pcm,
         speaker.USE_LOCAL_TTS, speaker.USE_LEGACY_PIPELINE) = saved
        speaker._set_output(None)
    ms = out.get("rec", {}).get("steps", {}).get("tts_synth_ms")
    check(ms is not None and 35.0 <= ms < 1000.0,
          f"tts_synth_ms = the FIRST clip's synthesis, once ({ms})")


# ── measure_latency reads the new records and judges the same stages ────────
def test_measure_latency_reads_paths_and_steps():
    import measure_latency as ml
    old = {"first_sentence_ms": 820.0, "first_audio_ms": 1100.0, "speculative_hit": False}
    new_stream = {"wake_ms": 80.0, "stt_ms": 350.0, "first_token_ms": 4050.0,
                  "first_sentence_ms": 4300.0, "first_audio_ms": 6100.0,
                  "speculative_hit": False, "path": "stream", "classify_intent_ms": 410.0,
                  "ollama_probe_ms": 600.0, "main_llm_ttft_ms": 2900.0, "tts_synth_ms": 1700.0}
    new_action = {"stt_ms": 330.0, "first_token_ms": 1200.0, "speculative_hit": False,
                  "path": "action", "action_ms": 1500.0, "classify_intent_ms": 300.0}
    new_deleg = {"stt_ms": 310.0, "speculative_hit": False, "path": "delegated",
                 "action_ms": 2600.0, "process_command_ms": 2400.0}
    with tempfile.TemporaryDirectory() as d:
        log = Path(d) / "desk-20991231-000000.log"
        log.write_text("".join(f"[VOICE_LATENCY] {p}\n"
                               for p in (old, new_stream, new_action, new_deleg)),
                       encoding="utf-8")
        jl = Path(d) / "jarvis-20991231.jsonl"
        jl.write_text("".join(json.dumps({"t": time.time(), "lvl": "info",
                                          "tag": "VOICE.LATENCY", "msg": "turn", **p}) + "\n"
                              for p in (old, new_stream, new_action, new_deleg)),
                      encoding="utf-8")
        for label, f in (("desk log", log), ("jsonl", jl)):
            got = ml.collect([f])
            check(got["malformed"] == 0 and len(got["latency"]) == 4,
                  f"{label}: all four records parse cleanly ({got['malformed']} malformed)")
            agg = ml.aggregate(got["latency"])
            rows = {r["stage"]: r for r in agg["stages"]}
            check(rows["first_token_ms"]["count"] == 2 and rows["stt_ms"]["count"] == 3,
                  f"{label}: the judged stages count every turn that has them")
            check(agg.get("paths") == {"untagged": 1, "stream": 1, "action": 1, "delegated": 1},
                  f"{label}: turns by path ({agg.get('paths')})")
            steps = {r["step"]: r for r in agg.get("steps", [])}
            check(steps.get("classify_intent_ms", {}).get("count") == 2
                  and steps.get("process_command_ms", {}).get("p50") == 2400.0
                  and steps.get("action_ms", {}).get("count") == 2,
                  f"{label}: the steps are aggregated")
            text = ml.render(agg)
            check("paths=" in text and "main_llm_ttft_ms" in text and "tts_synth_ms" in text,
                  f"{label}: the report shows paths and steps")
    # the steps are not judged: a huge synth time does not turn a pass into a MISS
    ok = {"first_sentence_ms": 500.0, "first_audio_ms": 900.0, "path": "stream",
          "tts_synth_ms": 9000.0, "process_command_ms": 9000.0}
    check(ml.verdict(ml.aggregate([ok])) == 0, "steps carry no target: verdict unchanged")
    base = ml.aggregate([old])
    check([r["count"] for r in base["stages"]] == [0, 0, 0, 1, 1]
          and base["turns"] == 1, "an old record aggregates as before")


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
