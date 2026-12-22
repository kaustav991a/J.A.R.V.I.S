import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_turn_latency_stages.py - every voice turn reports all five latency stages.

WHY THIS EXISTS
---------------
Desk run 2026-12-22 (221437): `tools/measure_latency.py` had data for
first_sentence_ms and first_audio_ms only. wake_ms, stt_ms and first_token_ms
were defined in contracts.LatencyPayload and targeted by Blueprint section 2.5,
but nothing anywhere stamped them. And `endpoint_t` was taken AFTER
listen_to_mic returned, so transcription time was missing from every number,
while first_sentence_ms was measured from the top of _stream_voice_turn rather
than from the endpoint the contract names.

Covered here, with fakes only (no network, no audio device, no model):
  * modules.turn_timing - once-only hand-offs and a thread-local token hook
  * recorder._listen_hub stamps the endpoint and the transcript
  * wake_kws stamps WAKE hits, never stop hits
  * brain.process_command_stream fires the hook at the first NON-EMPTY chunk
  * main._stream_voice_turn (lifted by AST) publishes all five stages, all
    measured from the endpoint, and the voice loop wires them in
  * measure_latency parses all five from both log formats
"""
import ast
import asyncio
import json
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path
from types import SimpleNamespace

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


# ── turn_timing itself ──────────────────────────────────────────────────────
def test_turn_timing_hands_each_stamp_over_once():
    tt.begin_capture()
    t = time.monotonic()
    tt.note_endpoint(t - 1.0)
    tt.note_transcript(t - 0.6)
    ep, stt = tt.take_capture(now=t)
    check(ep == t - 1.0, "take_capture returns the stamped endpoint")
    check(stt == 400.0, f"stt_ms = transcript - endpoint ({stt})")
    ep2, stt2 = tt.take_capture(now=t)
    check(ep2 == t and stt2 is None, "a second take is the old behaviour: now, unknown")
    tt.note_transcript(t)          # no endpoint stamped: ignored
    check(tt.take_capture(now=t) == (t, None), "a transcript without an endpoint is ignored")
    tt.note_wake(42.4)
    check(tt.take_wake_ms() == 42.4, "take_wake_ms returns the WAKE hit's ms")
    check(tt.take_wake_ms() is None, "and only once: the follow-up turn has no wake")


def test_first_token_hook_is_per_thread_and_fires_once():
    fired = []
    tt.set_first_token_hook(lambda: fired.append(threading.get_ident()))
    other = threading.Thread(target=tt.mark_first_token)
    other.start()
    other.join()
    check(fired == [], "another thread's stream (speculation) cannot fire this turn's hook")
    tt.mark_first_token()
    tt.mark_first_token()
    check(fired == [threading.get_ident()], f"the hook fires once, on its own thread ({fired})")
    tt.set_first_token_hook(lambda: 1 / 0)
    tt.mark_first_token()
    check(True, "a raising hook never breaks the stream")
    tt.set_first_token_hook(None)


# ── recorder ────────────────────────────────────────────────────────────────
def test_recorder_stamps_endpoint_and_transcript():
    import recorder
    from modules import sfx_manager, stt_route, streaming_stt
    saved = (recorder.capture_utterance, stt_route.transcribe, sfx_manager.play_sfx,
             streaming_stt.get_streaming_stt)
    marks = {}

    def fake_capture(hub, **kw):
        time.sleep(0.03)                  # he is still talking
        marks["captured"] = time.monotonic()
        return object(), "endpoint"

    def fake_transcribe(rec, audio, **kw):
        time.sleep(0.12)                  # the cloud STT round trip
        return "open the door", "cloud"

    def no_stt():
        raise RuntimeError("no streaming stt in this harness")

    recorder.capture_utterance = fake_capture
    stt_route.transcribe = fake_transcribe
    sfx_manager.play_sfx = lambda *a, **k: None
    streaming_stt.get_streaming_stt = no_stt
    tt.take_capture()
    try:
        text = recorder._listen_hub(SimpleNamespace(state="running"))
        returned = time.monotonic()
        ep, stt = tt.take_capture(now=returned)
    finally:
        (recorder.capture_utterance, stt_route.transcribe, sfx_manager.play_sfx,
         streaming_stt.get_streaming_stt) = saved
    check(text == "open the door", "the hub path still returns the transcript")
    check(ep < returned - 0.1,
          f"endpoint_t is the endpoint decision, not when listen_to_mic returned "
          f"({(returned - ep) * 1000:.0f} ms before return)")
    check(abs(ep - marks.get("captured", 0)) < 0.05, "endpoint_t is stamped right after capture")
    check(isinstance(stt, float) and 110.0 <= stt < 1000.0,
          f"stt_ms covers the transcription ({stt})")


def test_recorder_timeout_leaves_no_stale_capture():
    import recorder
    from modules import sfx_manager, streaming_stt
    saved = (recorder.capture_utterance, sfx_manager.play_sfx, streaming_stt.get_streaming_stt)
    recorder.capture_utterance = lambda hub, **kw: (None, "timeout")
    sfx_manager.play_sfx = lambda *a, **k: None
    streaming_stt.get_streaming_stt = lambda: (_ for _ in ()).throw(RuntimeError("x"))
    tt.note_endpoint(time.monotonic() - 9.0)       # a stale capture from an earlier turn
    try:
        out = recorder._listen_hub(SimpleNamespace(state="running"))
    finally:
        recorder.capture_utterance, sfx_manager.play_sfx, streaming_stt.get_streaming_stt = saved
    now = time.monotonic()
    check(out == "TIMEOUT" and tt.take_capture(now=now) == (now, None),
          "a timed-out listen clears the previous capture")


# ── wake_kws ────────────────────────────────────────────────────────────────
def test_kws_stamps_wake_hits_only():
    from modules import wake_kws
    fake = SimpleNamespace(hits=0, _lock=threading.Lock(), _listeners=[],
                           _publish=lambda evt: None)
    tt.take_wake_ms()
    wake_kws.KeywordSpotter._fire(fake, "jarvis", "stop", 3.0)
    check(tt.take_wake_ms() is None, "a stop hit is not a wake")
    wake_kws.KeywordSpotter._fire(fake, "hey jarvis", "wake", 87.0)
    check(tt.take_wake_ms() == 87.0, "a wake hit's ms is handed to the next turn")


# ── brain stream ────────────────────────────────────────────────────────────
def test_brain_fires_the_hook_at_the_first_non_empty_chunk():
    import brain
    from modules import fast_path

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

    consumed = {"n": 0}
    at_fire = []

    def fake_llm(**kw):
        def gen():
            for c in ["", "", "Hello there. ", "All good."]:
                consumed["n"] += 1
                yield c
        return gen()

    names = ("memory", "episodic_memory", "memory_manager", "classify_intent",
             "get_persona_instructions", "build_dynamic_prompt",
             "_should_force_action_json", "_action_likely", "universal_llm_call")
    saved = {n: getattr(brain, n) for n in names}
    saved_fp = fast_path.match
    brain.memory = _Mem()
    brain.episodic_memory = SimpleNamespace(recall_past_sessions=lambda *a, **k: "")
    brain.memory_manager = SimpleNamespace(get_balanced_memories_for_prompt=lambda *a, **k: [],
                                           format_memory_block=lambda *a, **k: "")
    brain.classify_intent = lambda t: {"intent": "CHAT", "brevity_mode": False, "classified": True}
    brain.get_persona_instructions = lambda u: "PERSONA"
    brain.build_dynamic_prompt = lambda *a, **k: a[2]
    brain._should_force_action_json = lambda t: False
    brain._action_likely = lambda t: False
    brain.universal_llm_call = fake_llm
    fast_path.match = lambda t: None
    tt.set_first_token_hook(lambda: at_fire.append(consumed["n"]))
    try:
        evs = list(brain.process_command_stream("hello", "KAUSTAV", cancel=threading.Event()))
    finally:
        tt.set_first_token_hook(None)
        for n, v in saved.items():
            setattr(brain, n, v)
        fast_path.match = saved_fp
    check(any(k == "sentence" for k, _ in evs), "the stream still speaks")
    check(at_fire == [3], f"the hook fired once, at the first non-empty chunk ({at_fire})")


# ── main._stream_voice_turn ─────────────────────────────────────────────────
def _load_bridge(events_factory):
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
                if len(out) == 1 and on_first_audio:
                    time.sleep(0.02)          # synth + device latency
                    on_first_audio()
            return " ".join(out)

    ns = {"asyncio": asyncio, "threading": threading, "speaker": FakeSpeaker,
          "interrupt_flag": asyncio.Event(), "_STREAM_TURN_TASKS": set(),
          "process_command_stream": events_factory}
    exec(compile(ast.fix_missing_locations(ast.Module(body=[fn], type_ignores=[])),
                 "main.py", "exec"), ns)
    return ns


def _with_bus(run):
    published = []

    class _Bus:
        def publish_threadsafe(self, ev):
            published.append(ev.payload)

    import modules.event_bus as eb
    saved = eb.get_bus
    eb.get_bus = lambda: _Bus()
    try:
        run()
    finally:
        eb.get_bus = saved
    return published


def test_stream_turn_publishes_all_five_stages_from_the_endpoint():
    def events(text, user, *, cancel):
        time.sleep(0.03)                  # the model reasons first
        tt.mark_first_token()             # brain does this at its first chunk
        time.sleep(0.03)
        yield ("sentence", "Hello there.")
        yield ("final", "Hello there.")

    async def send(d):
        pass

    result = {}

    def run():
        ns = _load_bridge(events)
        endpoint = time.monotonic() - 0.5
        result["r"] = asyncio.run(ns["_stream_voice_turn"](
            "hello", "KAUSTAV", send, endpoint_t=endpoint, wake_ms=87.0, stt_ms=412.5))

    pub = _with_bus(run)
    p = pub[-1] if pub else {}
    check(result.get("r", {}).get("mode") == "spoken", "the turn still speaks")
    check(p.get("wake_ms") == 87.0, f"wake_ms is published ({p})")
    check(p.get("stt_ms") == 412.5, f"stt_ms is published ({p})")
    ft, fs, fa = p.get("first_token_ms"), p.get("first_sentence_ms"), p.get("first_audio_ms")
    check(isinstance(ft, float) and ft >= 500.0,
          f"first_token_ms is measured from the endpoint ({ft})")
    check(isinstance(fs, float) and fs >= 500.0 and fs >= (ft or 0),
          f"first_sentence_ms is measured from the endpoint, not the turn start ({fs})")
    check(isinstance(fa, float) and fa >= (fs or 0), f"first_audio_ms follows ({fa})")
    check(all(k in p for k in ("wake_ms", "stt_ms", "first_token_ms",
                               "first_sentence_ms", "first_audio_ms")),
          f"all five stages in one payload ({sorted(p)})")


def test_stream_turn_without_stamps_is_unchanged():
    def events(text, user, *, cancel):
        yield ("sentence", "Hi.")
        yield ("final", "Hi.")

    async def send(d):
        pass

    def run():
        ns = _load_bridge(events)
        asyncio.run(ns["_stream_voice_turn"]("hi", "KAUSTAV", send))

    pub = _with_bus(run)
    p = pub[-1] if pub else {}
    check(not any(k in p for k in ("wake_ms", "stt_ms", "first_token_ms")),
          f"unknown stages stay absent, never 0 ({p})")
    check("first_sentence_ms" in p, "the text door still gets first_sentence_ms")


def test_the_voice_loop_wires_the_stamps():
    src = (HERE / "main.py").read_text(encoding="utf-8", errors="replace")
    check("_tt.take_capture(" in src, "main takes the recorder's endpoint after listen_to_mic")
    check("_tt.take_wake_ms(" in src, "main takes the wake ms for the turn")
    check(src.count("wake_ms=_wake_ms, stt_ms=_stt_ms") >= 2,
          "both stream calls (fresh and speculative) pass wake_ms and stt_ms")
    check("set_first_token_hook(" in src, "the stream producer registers the first-token hook")
    rec = (HERE / "recorder.py").read_text(encoding="utf-8", errors="replace")
    check(rec.count("note_endpoint(") >= 2 and rec.count("note_transcript(") >= 2,
          "both capture doors (hub and legacy) stamp endpoint and transcript")


# ── measure_latency ─────────────────────────────────────────────────────────
def test_measure_latency_parses_all_five_stages():
    import measure_latency as ml
    payload = {"wake_ms": 87.0, "stt_ms": 412.5, "first_token_ms": 650.1,
               "first_sentence_ms": 820.4, "first_audio_ms": 1100.2, "speculative_hit": False}
    with tempfile.TemporaryDirectory() as d:
        # Exactly what main prints and what the lifespan subscriber records.
        log = Path(d) / "desk-20991231-000000.log"
        log.write_text(f"[VOICE_LATENCY] {payload}\n", encoding="utf-8")
        jl = Path(d) / "jarvis-20991231.jsonl"
        jl.write_text(json.dumps({"t": time.time(), "lvl": "info", "tag": "VOICE.LATENCY",
                                  "msg": "turn", **payload}) + "\n", encoding="utf-8")
        for label, f in (("desk log", log), ("jsonl", jl)):
            agg = ml.aggregate(ml.collect([f])["latency"])
            rows = {r["stage"]: r for r in agg["stages"]}
            for st in ml.STAGES:
                check(rows[st]["count"] == 1,
                      f"measure_latency reads {st} from the {label} ({rows[st]['count']})")
            check(ml.verdict(agg) == 1, f"{label}: stt_ms 412.5 > 400 is judged a MISS")
        ok = dict(payload, stt_ms=300.0)
        log.write_text(f"[VOICE_LATENCY] {ok}\n", encoding="utf-8")
        check(ml.verdict(ml.aggregate(ml.collect([log])["latency"])) == 0,
              "all five inside their targets is a pass")


if __name__ == "__main__":
    tests = sorted(((n, f) for n, f in globals().items()
                    if n.startswith("test_") and callable(f)),
                   key=lambda nf: nf[1].__code__.co_firstlineno)
    for name, fn in tests:
        try:
            fn()
        except Exception:
            _fails.append(name)
            print(f"FAIL  {name} raised")
            traceback.print_exc()
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    sys.exit(1 if _fails else 0)
