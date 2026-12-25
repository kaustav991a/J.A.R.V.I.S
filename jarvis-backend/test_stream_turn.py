import modules.utf8_stdout  # noqa: F401
"""
test_stream_turn.py - WP-2.6 streamed conversational turn.

Fakes only: the LLM token stream, memory, speaker and event loop collaborators
are stubbed. `brain.process_command_stream` is executed for real; the main.py
queue bridge `_stream_voice_turn` is lifted out of main.py's SOURCE by AST and
executed against a fake speaker (importing main would start the world).
"""
import ast
import asyncio
import pathlib
import sys
import threading
import time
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


_STATE = {}


def setup(chunks, *, force_json=False, likely=False, fp=None):
    mem = FakeMem()
    consumed = {"n": 0}
    captured = {}

    def fake_llm(**kw):
        captured["kw"] = kw

        def gen():
            for c in chunks:
                consumed["n"] += 1
                yield c
        return gen()

    brain.memory = mem
    brain.episodic_memory = FakeEpi()
    brain.memory_manager = FakeMM()
    brain.classify_intent = lambda t: {"intent": "CHAT", "brevity_mode": False, "classified": True}
    brain.get_persona_instructions = lambda u: f"PERSONA[{u}]"
    brain.build_dynamic_prompt = lambda *a, **k: a[2]
    brain._should_force_action_json = lambda t: force_json
    brain._action_likely = lambda t: likely
    brain.universal_llm_call = fake_llm
    _fast_path.match = lambda t: fp
    return mem, consumed, captured


def run(text, user="KAUSTAV", cancel=None, on_event=None):
    cancel = cancel or threading.Event()
    out = []
    for ev in brain.process_command_stream(text, user, cancel=cancel):
        out.append(ev)
        if on_event:
            on_event(ev, cancel)
    return out


def sentences(evs):
    return [t for k, t in evs if k == "sentence"]


# --------------------------------------------------------------------------
def t_fast_path():
    mem, consumed, cap = setup(["never used."], fp={"say": "It's 5:00 PM, Sir."})
    evs = run("what time is it")
    check("fast_path short-circuits (no LLM call)", "kw" not in cap and consumed["n"] == 0)
    check("fast_path sentence then final", evs == [("sentence", "It's 5:00 PM, Sir."),
                                                    ("final", "It's 5:00 PM, Sir.")])
    check("fast_path persists user+assistant once", [m["role"] for m in mem.buf] == ["user", "assistant"])
    mem, consumed, cap = setup(["x."], fp={"action": {"action_type": "os_control", "target": "mute"},
                                           "say": "Muting."})
    evs = run("mute")
    check("fast_path action emitted as one action", [k for k, _ in evs] == ["action", "final"]
          and "os_control" in evs[0][1])


def t_plain_reply():
    mem, consumed, cap = setup(["It is a fine ", "evening, Sir. ", "The sky is clear."])
    evs = run("how is the evening")
    check("plain reply: sentences in order then final",
          [k for k, _ in evs] == ["sentence", "sentence", "final"]
          and sentences(evs) == ["It is a fine evening, Sir.", "The sky is clear."])
    check("final is the text actually emitted", evs[-1][1] == "It is a fine evening, Sir. The sky is clear.")
    check("memory: one user + one assistant turn (once)",
          [m["role"] for m in mem.buf] == ["user", "assistant"]
          and mem.buf[1]["content"] == evs[-1][1])
    check("streaming call used stream=True", cap["kw"]["stream"] is True)


def t_filler_and_cap():
    setup(["Certainly, Sir. ", "It is five o'clock. ", "As an AI I cannot feel. ",
           "I'd be happy to help. ", "Of course, the weather is fine."])
    evs = run("status")
    check("filler openers dropped / stripped",
          sentences(evs) == ["It is five o'clock.", "The weather is fine."])
    chunks = [f"Point number {i} is here. " for i in range(1, 6)]
    setup(chunks)
    evs = run("tell me about the day")
    check("two-sentence cap applied (tell me about => detail lifts it)", len(sentences(evs)) == 5)
    setup(chunks)
    evs = run("how is it going")
    check("cap of two without a detail request", len(sentences(evs)) == 2)
    mem, consumed, _ = setup(chunks)
    run("how is it going")
    check("cap stops reading tokens early", consumed["n"] < 5)
    setup(chunks)
    evs = run("explain the situation step by step")
    check("detail request lifts the cap", len(sentences(evs)) == 5)
    for word in ("elaborate on it", "list the options", "walk me through it"):
        setup(chunks)
        check(f"'{word}' lifts the cap", len(sentences(run(word))) == 5)


def t_action():
    raw = '{"actions": [{"action_type": "open_app", "target": "notepad"}]}'
    parts = [raw[:7], raw[7:30], raw[30:]]
    mem, _, _ = setup(parts)
    evs = run("open notepad")
    check("action split across chunks -> exactly one action, no sentences",
          [k for k, _ in evs] == ["action", "final"] and evs[0][1] == raw)
    check("action memory stub written, raw JSON not stored",
          mem.buf[-1]["content"].startswith("[Executed:") and raw not in mem.buf[-1]["content"])
    setup(["Hmm, let me see. ", "No JSON here, Sir."])
    check("prose is not mistaken for an action", [k for k, _ in run("hello")] == ["sentence", "sentence", "final"])
    setup(parts, force_json=True)
    brain.process_command = lambda t, u="KAUSTAV": raw
    evs = run("open notepad")
    check("forced-JSON turn is delegated to process_command", evs[0] == ("action", raw))


def t_claims():
    claim = "I have sent the email to Mousumi."
    check("precondition: process_command's stripper drops the claim",
          claim not in brain._strip_unfounded_conversational_claims(
              claim + " The sky is clear.", actions_ran=False))
    setup([claim + " ", "The sky is clear."])
    evs = run("how are things")
    check("streamed claim stripped like process_command", all("sent the email" not in s for s in sentences(evs))
          and "The sky is clear." in sentences(evs))
    setup([claim])
    evs = run("how are things", user="MOUSUMI")
    check("all-claim reply falls back with the active user's honorific",
          sentences(evs) == ["I have no completed actions to report, Madam."])


def t_persona_prompt():
    _, _, cap = setup(["Hello."])
    run("hi", user="MOUSUMI")
    check("honorific rule: MOUSUMI persona is in the system prompt",
          "PERSONA[MOUSUMI]" in cap["kw"]["messages"][0]["content"])
    _, _, cap = setup(["Hello."])
    run("hi")
    check("honorific rule: KAUSTAV persona is in the system prompt",
          "PERSONA[KAUSTAV]" in cap["kw"]["messages"][0]["content"])


def t_bengali():
    _, _, cap = setup(["আমি ভালো, Sir. ", "Ami bhalo achi, Sir."])
    evs = run("কেমন আছো")
    check("Bengali-script sentence blocked, Latin one spoken", sentences(evs) == ["Ami bhalo achi, Sir."])
    check("romanise nudge placed before the user turn on Indic input",
          cap["kw"]["messages"][-2]["content"] == brain._ROMANISE_NUDGE
          and cap["kw"]["messages"][-1]["role"] == "user")
    _, _, cap = setup(["Fine."])
    run("how are you")
    check("no nudge for Latin input", all(m["content"] != brain._ROMANISE_NUDGE for m in cap["kw"]["messages"]))


def t_cancel():
    chunks = [f"Sentence number {i} is long. " for i in range(1, 9)]
    mem, consumed, _ = setup(chunks)

    def on_event(ev, cancel):
        if ev[0] == "sentence":
            cancel.set()
    evs = run("explain it in detail", on_event=on_event)
    check("cancel mid-stream emits no further sentences", len(sentences(evs)) == 1)
    check("cancel stops reading tokens promptly", consumed["n"] < len(chunks))
    check("cancel still ends with one final", evs[-1][0] == "final")
    pre = threading.Event()
    pre.set()
    setup(chunks)
    check("cancel set before the first token emits nothing", sentences(run("explain it", cancel=pre)) == [])


def t_reasoning_leak():
    setup(["<think>I should plan the ", "answer carefully.</think>", "All systems nominal, Sir."])
    evs = run("status")
    check("<think> block never emitted", sentences(evs) == ["All systems nominal, Sir."]
          and all("<think" not in t and "plan" not in t for _, t in evs))
    setup(["<think>ran out of budget and never closed. Still thinking. Done."])
    evs = run("status")
    check("unclosed <think> is not spoken", all("thinking" not in t for _, t in evs))
    setup(["Here's a thinking process: step one. Step two."])
    evs = run("status")
    check("monologue opener is not spoken", all("thinking process" not in t.lower() for _, t in evs))


def t_failure_before_output():
    mem, _, _ = setup([])

    def boom(**kw):
        raise RuntimeError("provider down")
    brain.universal_llm_call = boom
    raised = False
    try:
        run("how are you")
    except RuntimeError:
        raised = True
    check("stream failure before first token raises (caller falls back)", raised)
    check("and leaves no trace in working memory (fallback is not a duplicate)", mem.buf == [])


# ------------------------- main.py bridge ---------------------------------
def _load_bridge(events_factory, speak_impl):
    src = (HERE / "main.py").read_text(encoding="utf-8", errors="replace")
    tree = ast.parse(src)
    fn = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "_stream_voice_turn")

    class FakeSpeaker:
        calls = 0

        @staticmethod
        async def speak_stream(it, on_first_audio=None):
            FakeSpeaker.calls += 1
            FakeSpeaker.on_first_audio = on_first_audio
            return await speak_impl(it)

    ns = {"asyncio": asyncio, "threading": threading, "speaker": FakeSpeaker,
          "interrupt_flag": asyncio.Event(), "_STREAM_TURN_TASKS": set(),
          "process_command_stream": events_factory}
    exec(compile(ast.fix_missing_locations(ast.Module(body=[fn], type_ignores=[])), "main.py", "exec"), ns)
    return ns, FakeSpeaker


async def _plain_speak(it):
    out = []
    async for s in it:
        out.append(s)
    return " ".join(out)


def t_bridge():
    frames = []

    async def send(d):
        frames.append(d)

    def spoken_events(text, user, *, cancel):
        yield ("sentence", "One.")
        yield ("sentence", "Two.")
        yield ("final", "One. Two.")

    async def case_spoken():
        ns, sp = _load_bridge(spoken_events, _plain_speak)
        return await ns["_stream_voice_turn"]("hi", "KAUSTAV", send), sp, ns
    res, sp, ns = asyncio.run(case_spoken())
    check("bridge: spoken mode returns what the speaker said", res == {"mode": "spoken", "text": "One. Two."})
    check("bridge: HUD frames sent progressively", [f["message"] for f in frames] == ["One.", "One. Two."])
    check("bridge: producer task handle released", not ns["_STREAM_TURN_TASKS"])

    def action_events(text, user, *, cancel):
        yield ("action", '{"actions": []}')
        yield ("final", "")

    async def case_action():
        ns, sp = _load_bridge(action_events, _plain_speak)
        return await ns["_stream_voice_turn"]("x", "KAUSTAV", send), sp
    res, sp = asyncio.run(case_action())
    check("bridge: action returned raw, speaker never opened", res["mode"] == "action" and sp.calls == 0)

    def failing(text, user, *, cancel):
        raise RuntimeError("down")
        yield  # pragma: no cover

    async def case_fail():
        ns, sp = _load_bridge(failing, _plain_speak)
        return await ns["_stream_voice_turn"]("x", "KAUSTAV", send), sp
    res, sp = asyncio.run(case_fail())
    check("bridge: failure before first sentence -> fallback", res["mode"] == "fallback" and sp.calls == 0)

    def locked(text, user, *, cancel):
        yield ("refused", "DESK LOCKED")
        yield ("final", "")

    async def case_locked():
        ns, sp = _load_bridge(locked, _plain_speak)
        return await ns["_stream_voice_turn"]("x", "KAUSTAV", send), sp
    res, sp = asyncio.run(case_locked())
    check("bridge: a locked desk is neither spoken nor retried", res == {"mode": "refused"} and sp.calls == 0)

    seen = {}

    def endless(text, user, *, cancel):
        i = 0
        while not cancel.is_set() and i < 1000:
            i += 1
            threading.Event().wait(0.005)
            yield ("sentence", f"S{i}.")
        seen["cancelled"] = cancel.is_set()
        yield ("final", "")

    async def case_interrupt():
        ns, sp = _load_bridge(endless, _plain_speak)

        async def trip():
            await asyncio.sleep(0.05)
            ns["interrupt_flag"].set()
        t = asyncio.ensure_future(trip())
        r = await ns["_stream_voice_turn"]("x", "KAUSTAV", send)
        await t
        return r
    res = asyncio.run(case_interrupt())
    check("bridge: interrupt flag cancels the producer thread", seen.get("cancelled") is True
          and res["mode"] == "spoken")


def t_first_audio():
    published = []

    class _Bus:
        def publish_threadsafe(self, ev):
            published.append(ev.payload)

    import modules.event_bus as _eb
    saved = _eb.get_bus
    _eb.get_bus = lambda: _Bus()
    try:
        async def send(d):
            pass

        def spoken_events(text, user, *, cancel):
            yield ("sentence", "One.")
            yield ("final", "One.")

        async def speak_fires(it):
            out = []
            async for s in it:
                out.append(s)
                if len(out) == 1:
                    ns_holder["sp"].on_first_audio()
            return " ".join(out)

        ns_holder = {}

        async def case_spoken():
            ns, sp = _load_bridge(spoken_events, speak_fires)
            ns_holder["sp"] = sp
            return await ns["_stream_voice_turn"]("hi", "KAUSTAV", send, endpoint_t=time.monotonic() - 0.5)
        res = asyncio.run(case_spoken())
        fa = published[-1].get("first_audio_ms") if published else None
        check("first_audio_ms published, measured from endpoint_t",
              isinstance(fa, (int, float)) and fa >= 500.0)
        check("spoken turn still returns its text", res["mode"] == "spoken")

        published.clear()

        async def case_default():
            ns, sp = _load_bridge(spoken_events, speak_fires)
            ns_holder["sp"] = sp
            return await ns["_stream_voice_turn"]("hi", "KAUSTAV", send)
        asyncio.run(case_default())
        fa = published[-1].get("first_audio_ms") if published else None
        check("endpoint_t=None falls back to the turn start (>= 0)",
              isinstance(fa, (int, float)) and fa >= 0)

        published.clear()

        async def silent_speak(it):
            async for _ in it:
                pass
            return ""
        async def case_unplayed():
            ns, sp = _load_bridge(spoken_events, silent_speak)
            return await ns["_stream_voice_turn"]("hi", "KAUSTAV", send, endpoint_t=time.monotonic())
        asyncio.run(case_unplayed())
        check("no audio ever played -> first_audio_ms absent",
              bool(published) and "first_audio_ms" not in published[-1])

        published.clear()

        def action_events(text, user, *, cancel):
            yield ("action", '{"actions": []}')
            yield ("final", "")

        async def case_action():
            ns, sp = _load_bridge(action_events, _plain_speak)
            return await ns["_stream_voice_turn"]("x", "KAUSTAV", send, endpoint_t=time.monotonic())
        r = asyncio.run(case_action())
        check("action turn: no VOICE_LATENCY first_audio_ms (None)",
              r["mode"] == "action" and not any("first_audio_ms" in p for p in published))
    finally:
        _eb.get_bus = saved


def t_source_pins():
    main_src = (HERE / "main.py").read_text(encoding="utf-8", errors="replace")
    check("voice loop consumes the stream", "await _stream_voice_turn(" in main_src and "command_text, active_user, safe_send, endpoint_t=_endpoint_t," in main_src)
    check("remote channel keeps process_command", "asyncio.to_thread(process_command, command_text, user)" in main_src)
    check("stage stamps published as VOICE_LATENCY", "Ev.VOICE_LATENCY" in main_src)
    brain_src = (HERE / "brain.py").read_text(encoding="utf-8", errors="replace")
    body = brain_src.split("def process_command_stream", 1)[1].split("# NOTE: extract_and_store_memory", 1)[0]
    check("brain stream: no os.getenv, no literal model id", "os.getenv" not in body and "gpt-" not in body
          and "llama" not in body.lower())


if __name__ == "__main__":
    for g in (t_fast_path, t_plain_reply, t_filler_and_cap, t_action, t_claims, t_persona_prompt,
              t_bengali, t_cancel, t_reasoning_leak, t_failure_before_output, t_bridge, t_first_audio, t_source_pins):
        group(g)
    passed = sum(_results)
    total = len(_results)
    print(f"{passed}/{total} passed.")
    sys.exit(0 if passed == total else 1)
