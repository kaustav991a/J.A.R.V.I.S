import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_router_probe_telemetry.py - only a turn that could go local probes Ollama,
a dead Ollama is probed once a minute at most, and every answered LLM call says
who answered.

WHY THIS EXISTS
---------------
WP-4.8 run 000541 (desk-20261224-000541.log). Ollama was not running; it is
opt-in and never auto-starts. Every voice turn still paid `ollama_probe_ms`
p50 601 ms inside `classify_intent_ms`:

  * `_local_state` reused a probe result for LOCAL_PROBE_TTL = 5 s whatever it
    said, and turns are further apart than that.
  * A refused connect on Windows loopback does not come back fast, so each
    probe ran to its full 0.6 s timeout.

Now a "down" answer is reused for LOCAL_DOWN_TTL (60 s). warm / cold / unknown
keep the 5 s reuse. `_warm_local` and a local answer still clear the cache.

WP-4.8 run 004205 showed that was half of it. Turns are about a minute apart, so
the 60 s ran out each time and four of six voice turns still paid 601-900 ms. The
probe was also pointless: `_route_order` asked Ollama first and decided after, and
every one of those decisions came from a rule that never reads the answer. It now
decides first, and asks only when the turn would go local.

The 000541 run had eight Groq 429s and no line naming the provider that answered
any turn. Each answered call now prints one `[LLM] <provider> answered
model=<id> <n> ms (<kind>)` line.

Fakes only: requests.get / requests.post and every provider leg are stubbed;
nothing dials. The desk's .env is never loaded. dotenv is stubbed before
groq_key_manager's import-time load_dotenv, and the settings are kept off the
file: llm_router builds Settings at import (`_brain_settings`), and
pydantic-settings would otherwise parse .env into it.
"""
import contextlib
import io
import os
import re
import sys
import time
import traceback
import types
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from modules import config as _config  # noqa: E402

_config.Settings.model_config["env_file"] = None      # never parse the desk's .env
_config.get_settings.cache_clear()
_saved_dotenv = sys.modules.get("dotenv")
sys.modules["dotenv"] = types.SimpleNamespace(load_dotenv=lambda *a, **k: False)
try:
    from modules import llm_router as lr  # noqa: E402
    from modules import turn_timing as tt  # noqa: E402
finally:
    if _saved_dotenv is not None:
        sys.modules["dotenv"] = _saved_dotenv
    else:
        sys.modules.pop("dotenv", None)

_checks = 0
_fails: list[str] = []

MODEL = "llama3.2:3b"
MSGS = [{"role": "user", "content": "hello"}]


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")
    else:
        print(f"PASS  {label}")


class _Clock:
    """`time` for llm_router, with a monotonic clock the test moves."""

    def __init__(self, t: float):
        self.t = t

    def monotonic(self):
        return self.t

    def __getattr__(self, name):
        return getattr(time, name)


_ATTRS = ("time", "_route_order", "_call_ollama", "_call_gemini", "_call_groq",
          "_call_openrouter_model", "_cloud_breaker_open", "_trip_cloud_breaker",
          "_trip_ollama_breaker", "OPENROUTER_MODELS", "_ollama_down_until",
          "LOCAL_DOWN_TTL", "BRAIN_MODE", "LOCAL_COLD_WAIT", "_warm_local")


@contextlib.contextmanager
def patched(get=None, post=None):
    saved = {a: getattr(lr, a) for a in _ATTRS if hasattr(lr, a)}
    saved_get, saved_post = lr.requests.get, lr.requests.post
    saved_probe = dict(lr._local_probe)
    clock = _Clock(1000.0)
    lr.time = clock
    lr._ollama_down_until = 0.0
    lr.LOCAL_DOWN_TTL = 60.0
    if get is not None:
        lr.requests.get = get
    if post is not None:
        lr.requests.post = post
    lr._local_probe.update(at=0.0, state="unknown", model=None)
    try:
        yield clock
    finally:
        for a in _ATTRS:
            if a in saved:
                setattr(lr, a, saved[a])
            elif hasattr(lr, a):
                delattr(lr, a)
        lr.requests.get, lr.requests.post = saved_get, saved_post
        lr._local_probe.clear()
        lr._local_probe.update(saved_probe)


def _refused_counter():
    calls = {"n": 0}

    def refused(*a, **k):
        calls["n"] += 1
        time.sleep(0.02)
        raise ConnectionError("refused")     # no network: the stub never dials
    return calls, refused


# ── the probe cache ─────────────────────────────────────────────────────────
def test_the_down_window_default():
    if "JARVIS_LOCAL_DOWN_TTL" in os.environ:
        check(True, "LOCAL_DOWN_TTL default not checked: the env overrides it")
        return
    check(getattr(lr, "LOCAL_DOWN_TTL", 0.0) >= 60.0,
          f"a down Ollama is reused for at least 60 s by default "
          f"({getattr(lr, 'LOCAL_DOWN_TTL', None)})")
    check(lr.LOCAL_PROBE_TTL == 5.0, "a live answer keeps the 5 s reuse")


def test_a_refused_probe_is_reused_across_turns():
    calls, refused = _refused_counter()
    with patched(get=refused) as clock:
        rec1 = tt.begin_turn()
        s1 = lr._local_state(MODEL)
        tt.end_turn()
        clock.t += 10.0          # past the old 5 s reuse that cost ~601 ms a turn
        rec2 = tt.begin_turn()
        s2 = lr._local_state(MODEL)
        tt.end_turn()
        clock.t += 45.0          # 55 s after the probe
        s3 = lr._local_state(MODEL)
        inside = calls["n"]
        clock.t += 6.0           # 61 s: the window is over
        s4 = lr._local_state(MODEL)
    check(s1 == s2 == s3 == s4 == "down", f"every answer is down ({s1}, {s2}, {s3}, {s4})")
    check(inside == 1, f"one probe inside the 60 s window ({inside})")
    p1 = rec1["steps"].get("ollama_probe_ms")
    check(p1 is not None and p1 >= 15.0, f"the first turn pays the real probe ({p1})")
    check("ollama_probe_ms" not in rec2["steps"],
          f"the next turn pays 0 ms ({rec2['steps'].get('ollama_probe_ms')})")
    check(calls["n"] == 2, f"after the window it probes again ({calls['n']})")


def test_a_live_answer_keeps_the_short_reuse():
    calls = {"n": 0}

    class _Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"models": [{"name": MODEL}]}

    def warm(*a, **k):
        calls["n"] += 1
        return _Resp()

    with patched(get=warm) as clock:
        s1 = lr._local_state(MODEL)
        clock.t += 4.0
        lr._local_state(MODEL)
        n4 = calls["n"]
        clock.t += 2.0           # 6 s: past the 5 s reuse
        s2 = lr._local_state(MODEL)
    check(s1 == s2 == "warm", f"a loaded model reads warm ({s1}, {s2})")
    check(n4 == 1 and calls["n"] == 2,
          f"warm is re-probed after 5 s, not cached for the down window ({n4}, {calls['n']})")


def test_warm_local_clears_the_cache():
    calls, refused = _refused_counter()

    def no_post(*a, **k):
        raise ConnectionError("refused")

    with patched(get=refused, post=no_post) as clock:
        lr._local_state(MODEL)
        clock.t += 1.0
        started = lr._warm_local(MODEL)
        deadline = time.time() + 3.0
        while lr._warming.is_set() and time.time() < deadline:
            time.sleep(0.01)
        lr._local_state(MODEL)
    check(started, "_warm_local started its load")
    check(calls["n"] == 2, f"after _warm_local the next turn re-probes ({calls['n']})")


def test_a_local_answer_clears_a_cached_down():
    with patched() as clock:
        lr._local_probe.update(at=clock.t, state="down", model=MODEL)
        lr._route_order = lambda *a, **k: ["ollama"]
        lr._call_ollama = lambda *a, **k: "local reply"
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            out = lr.universal_llm_call(MSGS)
        at = lr._local_probe["at"]
    check(out == "local reply", f"the local leg answered ({out!r})")
    check(at == 0.0, f"a local answer clears the cached down ({at})")


# ── decide first, probe second ───────────────────────────────────────────────
def _route(clock, text, *, complexity="standard", gap=0.0):
    """One voice turn through the real `_route_order`: (order, its probe step)."""
    clock.t += gap
    rec = tt.begin_turn()
    with contextlib.redirect_stdout(io.StringIO()):
        order = lr._route_order(complexity, None, [{"role": "user", "content": text}], 300)
    tt.end_turn()
    return order, rec["steps"].get("ollama_probe_ms")


CLOUD_TURNS = (("tell me about black holes", "standard"),
               ("debug this python traceback for me", "standard"),
               ("compare the two phones and cite your sources", "standard"),
               ("what is on my calendar for tomorrow", "standard"),
               ("what time is it", "heavy"))


def test_a_cloud_turn_never_asks_ollama():
    calls, refused = _refused_counter()
    with patched(get=refused) as clock:
        lr.BRAIN_MODE = "hybrid"
        got = [_route(clock, text, complexity=cx, gap=75.0) for text, cx in CLOUD_TURNS]
    check(calls["n"] == 0,
          f"{len(got)} cloud turns 75 s apart make no Ollama probe ({calls['n']})")
    check([ms for _o, ms in got] == [0.0] * len(got),
          f"each one logs ollama_probe_ms 0 ({[ms for _o, ms in got]})")
    check(all(o[0] != "ollama" and o[-1] == "ollama" for o, _ms in got),
          f"the cloud leads and Ollama stays the last resort ({[o for o, _ms in got]})")


def test_a_local_eligible_turn_still_probes_and_caches():
    calls, refused = _refused_counter()
    with patched(get=refused) as clock:
        lr.BRAIN_MODE = "hybrid"
        o1, p1 = _route(clock, "what time is it")
        o2, p2 = _route(clock, "thank you jarvis", gap=30.0)
        inside = calls["n"]
        o3, p3 = _route(clock, "tell me about black holes", gap=31.0)
        cloud = calls["n"]
        o4, p4 = _route(clock, "what time is it", gap=5.0)
    check(inside == 1 and p1 is not None and p1 >= 15.0,
          f"the first trivial turn pays one real probe ({inside}, {p1})")
    check(p2 is None, f"the next, 30 s later, reuses its answer ({p2})")
    check(cloud == 1 and p3 == 0.0, f"a cloud turn after the window still does not probe ({cloud}, {p3})")
    check(calls["n"] == 2 and (p4 or 0.0) >= 15.0,
          f"a trivial turn after the window probes again ({calls['n']}, {p4})")
    check(all(o[0] != "ollama" for o in (o1, o2, o3, o4)), "with Ollama down every turn leads with the cloud")


def test_the_probe_answer_still_decides_a_trivial_turn():
    class _Resp:
        def __init__(self, models):
            self.models = models

        def raise_for_status(self):
            pass

        def json(self):
            return {"models": [{"name": m} for m in self.models]}

    for models, first, warms in (([lr.LOCAL_MODEL], "ollama", 0), ([], "groq", 1)):
        asked, warmed = [], []
        with patched(get=lambda *a, **k: asked.append(1) or _Resp(models)) as clock:
            lr.BRAIN_MODE, lr.LOCAL_COLD_WAIT = "hybrid", False
            lr._warm_local = lambda model=None: warmed.append(model)
            order, _ms = _route(clock, "what time is it")
            cloud, _ms = _route(clock, "tell me about black holes", gap=75.0)
        word = "loaded" if models else "cold"
        check(order[0] == first and len(asked) == 1,
              f"{word} model: a trivial turn leads with {first} after one probe ({order}, {len(asked)})")
        check(len(warmed) == warms,
              f"{word} model: {warms} warm-up, and none for the cloud turn after it ({len(warmed)})")
        check(cloud[0] == "groq", f"{word} model: the conversation turn stays in the cloud ({cloud})")


# ── one line per answered call ──────────────────────────────────────────────
_LINE = re.compile(r"\[LLM\] (\S+) answered model=(\S+) (\d+) ms \((whole reply|first chunk)\)")


def _answer_lines(text):
    return [m.groups() for m in (_LINE.fullmatch(l.strip()) for l in text.splitlines()) if m]


def test_an_answered_call_names_its_provider():
    def gemini_fails(*a, **k):
        raise RuntimeError("quota")

    def groq_ok(messages, temperature, max_tokens, stream, json_mode, timeout):
        time.sleep(0.02)
        return "fine"

    with patched():
        lr._route_order = lambda *a, **k: ["gemini", "groq"]
        lr._cloud_breaker_open = lambda name: False
        lr._trip_cloud_breaker = lambda *a, **k: None
        lr._call_gemini, lr._call_groq = gemini_fails, groq_ok
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            out = lr.universal_llm_call(MSGS, json_mode=True)
    lines = _answer_lines(buf.getvalue())
    check(out == "fine", f"the groq leg answered ({out!r})")
    check(len(lines) == 1, f"exactly one answer line ({lines})")
    if lines:
        prov, model, ms, kind = lines[0]
        check(prov == "groq" and model == lr.GROQ_MODEL,
              f"it names the provider and model that answered ({prov}, {model})")
        check(int(ms) >= 15 and kind == "whole reply", f"with the elapsed ms ({ms}, {kind})")
    check("gemini answered" not in buf.getvalue(), "the failed leg leaves no answer line")


def test_a_stream_is_timed_to_its_first_chunk():
    def groq_stream(messages, temperature, max_tokens, stream, json_mode, timeout):
        time.sleep(0.02)

        def gen():
            yield "first "
            yield "second."
        return gen()

    with patched():
        lr._route_order = lambda *a, **k: ["groq"]
        lr._cloud_breaker_open = lambda name: False
        lr._call_groq = groq_stream
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            out = "".join(lr.universal_llm_call(MSGS, stream=True))
    lines = _answer_lines(buf.getvalue())
    check(out == "first second.", f"the stream is returned whole ({out!r})")
    check(len(lines) == 1 and lines[0][0] == "groq" and lines[0][3] == "first chunk",
          f"a stream logs its first-chunk time ({lines})")


def test_a_list_walking_leg_names_the_model_that_answered():
    def model_leg(m, *a, **k):
        if m == "model-a:free":
            raise RuntimeError("gone")
        return "from b"

    with patched():
        lr.OPENROUTER_MODELS = ["model-a:free", "model-b:free"]
        lr._route_order = lambda *a, **k: ["openrouter"]
        lr._cloud_breaker_open = lambda name: False
        lr._call_openrouter_model = model_leg
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            out = lr.universal_llm_call(MSGS)
    lines = _answer_lines(buf.getvalue())
    check(out == "from b", f"the second free model answered ({out!r})")
    check(len(lines) == 1 and lines[0][:2] == ("openrouter", "model-b:free"),
          f"the line names the model that answered, not the first tried ({lines})")


def test_a_local_answer_names_the_local_model():
    with patched():
        lr._route_order = lambda *a, **k: ["ollama"]
        lr._call_ollama = lambda *a, **k: "local reply"
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            lr.universal_llm_call(MSGS)
    lines = _answer_lines(buf.getvalue())
    check(len(lines) == 1 and lines[0][:2] == ("ollama", lr.LOCAL_MODEL),
          f"ollama logs its model ({lines})")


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
