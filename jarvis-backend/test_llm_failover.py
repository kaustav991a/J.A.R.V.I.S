r"""
test_llm_failover.py — G5.7 LLM-router robustness (no network)

Run: venv\Scripts\python.exe test_llm_failover.py

Covers the ollama empty-200 fix: an HTTP 200 with an empty message must RAISE
(so universal_llm_call trips the breaker and escalates to cloud) instead of
silently returning "" — which downstream narrates as a false success. Also
checks the non-empty paths still return, and that the cascade escalates past a
failing ollama to the next provider. `requests` is faked; no real HTTP.
"""

import json as _json
import time
import types

from modules import llm_router

_passed = 0
_failed = 0


def check(cond, label):
    global _passed, _failed
    if cond:
        _passed += 1
    else:
        _failed += 1
        print(f"  FAIL: {label}")


class FakeResp:
    def __init__(self, content=None, lines=None):
        self._content = content
        self._lines = lines or []

    def raise_for_status(self):
        pass

    def json(self):
        return {"message": {"content": self._content}}

    # streaming context-manager protocol (`with requests.post(..., stream=True) as r`)
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def iter_lines(self):
        for ln in self._lines:
            yield ln


def _fake_requests(resp):
    m = types.SimpleNamespace()
    m.post = lambda *a, **k: resp
    return m


def _call(stream, resp):
    old = llm_router.requests
    llm_router.requests = _fake_requests(resp)
    try:
        return llm_router._call_ollama(
            [{"role": "user", "content": "hi"}], 0.5, 50, stream, False, None, 5.0)
    finally:
        llm_router.requests = old


def _raises(fn):
    try:
        r = fn()
        # streaming: the raise happens eagerly inside _call_ollama (next(g)), so a
        # return value means it did NOT raise
        return False, r
    except Exception:
        return True, None


def test_empty_200_nonstream_raises():
    raised, _ = _raises(lambda: _call(False, FakeResp(content="")))
    check(raised, "empty 200 (non-stream) must raise, not return ''")


def test_whitespace_200_nonstream_raises():
    raised, _ = _raises(lambda: _call(False, FakeResp(content="   \n ")))
    check(raised, "whitespace-only 200 must raise")


def test_nonempty_nonstream_returns():
    out = _call(False, FakeResp(content="  hello, Sir  "))
    check(out == "hello, Sir", "non-empty 200 returns stripped content")


def test_empty_200_stream_raises():
    raised, _ = _raises(lambda: _call(True, FakeResp(lines=[])))
    check(raised, "empty 200 stream must raise")


def test_nonempty_stream_returns_generator():
    lines = [_json.dumps({"message": {"content": c}}).encode() for c in ("foo", "bar")]
    gen = _call(True, FakeResp(lines=lines))
    check("".join(gen) == "foobar", "non-empty stream yields concatenated content")


def test_cascade_escalates_past_failing_ollama():
    saved = (llm_router._route_order, llm_router._call_ollama,
             llm_router._call_groq, llm_router._trip_ollama_breaker)
    tripped = {"v": False}
    llm_router._route_order = lambda *a, **k: ["ollama", "groq"]

    def _boom(*a, **k):
        raise RuntimeError("ollama returned an empty 200 response")

    llm_router._call_ollama = _boom
    llm_router._call_groq = lambda *a, **k: "CLOUD_OK"
    llm_router._trip_ollama_breaker = lambda e: tripped.__setitem__("v", True)
    try:
        out = llm_router.universal_llm_call(
            [{"role": "user", "content": "hi"}], stream=False)
        check(out == "CLOUD_OK", "cascade escalates to groq when ollama raises")
        check(tripped["v"], "ollama breaker is tripped on the empty-200 failure")
    finally:
        (llm_router._route_order, llm_router._call_ollama,
         llm_router._call_groq, llm_router._trip_ollama_breaker) = saved


# ── The cloud provider order (2026-08-15: Gemini became primary) ─────────────
# The order decides which model answers every ordinary turn, so it is worth
# pinning: a silent revert to Groq-first would show up only as replies drifting
# back into worse Benglish, which nobody would read as a config regression.

import os as _os  # noqa: E402


def _with_env(**kv):
    """Set env for one call and restore it — including keys that were absent."""
    saved = {k: _os.environ.get(k) for k in kv}

    def restore():
        for k, v in saved.items():
            if v is None:
                _os.environ.pop(k, None)
            else:
                _os.environ[k] = v
    for k, v in kv.items():
        if v is None:
            _os.environ.pop(k, None)
        else:
            _os.environ[k] = v
    return restore


def test_gemini_is_the_default_primary():
    restore = _with_env(JARVIS_CLOUD_ORDER=None)
    try:
        check(llm_router._cloud_chain()[0] == "gemini",
              "Gemini must be the default primary cloud provider")
        # NVIDIA NIM was appended on 2026-08-29 and this assertion caught it,
        # which is the assertion doing its job. Appended rather than inserted:
        # `_route_order` drops it unless NVIDIA_API_KEY is set, so a machine
        # without the key routes exactly as it did before - pinned next door in
        # `test_nvidia_provider.py`. The ORDER is what matters here, and the
        # three measured legs still come first.
        check(llm_router._cloud_chain() == ["gemini", "groq", "openrouter", "nvidia"],
              "the default chain is gemini -> groq -> openrouter -> nvidia")
        check(llm_router._cloud_chain()[:3] == ["gemini", "groq", "openrouter"],
              "...and the three measured legs are still ahead of the new one")
    finally:
        restore()


def test_the_order_is_overridable_without_a_code_change():
    restore = _with_env(JARVIS_CLOUD_ORDER="groq, gemini")
    try:
        check(llm_router._cloud_chain() == ["groq", "gemini"],
              "JARVIS_CLOUD_ORDER must be honoured, whitespace and all")
    finally:
        restore()


def test_a_typo_cannot_silence_the_cloud():
    """An unrecognised order must fall back to every provider, not to none —
    an empty chain would look exactly like every provider being down."""
    restore = _with_env(JARVIS_CLOUD_ORDER="grok,gemeni,nonsense")
    try:
        chain = llm_router._cloud_chain()
        check(chain == list(llm_router._KNOWN_CLOUD),
              f"a fully-invalid order must fall back to all providers, got {chain}")
    finally:
        restore()


def test_duplicates_are_collapsed_order_preserved():
    restore = _with_env(JARVIS_CLOUD_ORDER="gemini,groq,gemini,groq")
    try:
        check(llm_router._cloud_chain() == ["gemini", "groq"],
              "a repeated provider is not attempted twice")
    finally:
        restore()


def test_cloud_first_puts_the_chain_ahead_of_local():
    """cloud_first is this box's configured mode (17GB, CPU-only), so the chain
    must lead and ollama must be the tail, not the head."""
    saved_mode = llm_router.BRAIN_MODE
    restore = _with_env(JARVIS_CLOUD_ORDER="gemini,groq")
    llm_router.BRAIN_MODE = "cloud"
    try:
        order = llm_router._route_order("standard", None)
        check(order[0] == "gemini", f"cloud_first must lead with gemini, got {order}")
        check(order[-1] == "ollama" or "ollama" not in order,
              f"ollama must be the last resort, got {order}")
    finally:
        llm_router.BRAIN_MODE = saved_mode
        restore()
    from modules import brain_mode
    check(brain_mode.resolve_mode("", "cloud_first") == "cloud",
          "the legacy JARVIS_LLM_MODE=cloud_first still means cloud")
    check(brain_mode.resolve_mode("hybrid", "cloud_first") == "hybrid",
          "an explicit JARVIS_BRAIN_MODE beats the legacy variable")
    check(brain_mode.resolve_mode("hybird", "cloud_first") == "cloud"
          and brain_mode.resolve_mode("nonsense", None) == "hybrid",
          "a typo is treated as unset, never as a mode nobody chose")


# ── JARVIS_BRAIN_MODE: hybrid routing (modules/brain_mode.py) ────────────────
# "Light" now means TRIVIAL (brain_mode.trivial_reason): the only turns a 3B
# local model may answer. Everything else is the cloud's.
_LIGHT = [{"role": "system", "content": "You are JARVIS."},
          {"role": "user", "content": "what's the system status"}]


def _hybrid(state="warm", mode="hybrid", num_ctx=8192, cold_wait=False):
    """Pin the router to a mode and a fake local state. Returns (restore, warmed)."""
    saved = (llm_router.BRAIN_MODE, llm_router._local_state, llm_router._warm_local,
             llm_router.LOCAL_NUM_CTX, llm_router.LOCAL_COLD_WAIT,
             llm_router._ollama_down_until)
    env = _with_env(JARVIS_CLOUD_ORDER="gemini,groq", GEMINI_API_KEY="k")
    warmed = []
    llm_router.BRAIN_MODE = mode
    llm_router._local_state = lambda model=None: state
    llm_router._warm_local = lambda model=None: warmed.append(model) or True
    llm_router.LOCAL_NUM_CTX = num_ctx
    llm_router.LOCAL_COLD_WAIT = cold_wait
    llm_router._ollama_down_until = 0.0

    def restore():
        (llm_router.BRAIN_MODE, llm_router._local_state, llm_router._warm_local,
         llm_router.LOCAL_NUM_CTX, llm_router.LOCAL_COLD_WAIT,
         llm_router._ollama_down_until) = saved
        env()
    return restore, warmed


def _user(text):
    return [_LIGHT[0], {"role": "user", "content": text}]


def test_hybrid_sends_a_light_turn_local_first():
    restore, warmed = _hybrid("warm")
    try:
        order = llm_router._route_order("standard", None, _LIGHT, 600)
        check(order[0] == "ollama", f"a light turn leads with ollama, got {order}")
        check(order[1:] == ["gemini", "groq"], f"the cloud chain is still the fallback, got {order}")
        check(not warmed, "a warm model is not re-warmed")
        for text in ("what time is it", "battery status", "how long is left on the timer",
                     "Hey Jarvis, status report", "thank you jarvis", "is the timer still running"):
            o = llm_router._route_order("standard", None, _user(text), 600)
            check(o[0] == "ollama", f"{text!r} is a trivial turn, got {o}")
    finally:
        restore()


def test_hybrid_sends_conversation_and_knowledge_to_the_cloud():
    """Desk 2026-11-15: every one of these went to llama3.2:3b as a 'light turn'.
    It answered the first with a web search for 'hybrid brain jesus', the second
    with an invented action, and the last by claiming a lock that never happened."""
    restore, warmed = _hybrid("warm")
    try:
        for text in ("You have a hybrid brain, how does it work?",
                     "can you tell me about Black Hole",
                     "can you you know lock the screen",
                     "open the Notepad", "set the volume to 30 percent",
                     "how are you today", "hello jarvis, what is a neutron star",
                     "create a HTML file for Nike shoes with animations",
                     "update the file with 3 + 1"):
            o = llm_router._route_order("standard", None, _user(text), 600)
            check(o[0] == "gemini" and o[-1] == "ollama",
                  f"{text!r} leads with the cloud, local last, got {o}")
        check(not warmed, "a warm local model is left alone")
    finally:
        restore()


def test_hybrid_escalates_heavy_requests_to_the_cloud():
    restore, _w = _hybrid("warm")
    try:
        for text, kind in (
                ("debug this traceback from my python script", "code"),
                ("write a function that parses the csv", "code"),
                ("what is this error on my screen", "screen"),
                ("research the best 4k monitors and compare them", "research"),
                ("explain in detail how transformers work step by step", "reasoning"),
                ("write me an essay about the roman empire", "reasoning"),
                ("word " * 80, "long")):
            o = llm_router._route_order("standard", None, _user(text), 600)
            check(o[0] == "gemini" and o[-1] == "ollama",
                  f"a {kind} request leads with the cloud, got {o} for {text[:40]!r}")
        o = llm_router._route_order("heavy", None, _LIGHT, 600)
        check(o[0] == "gemini", f"complexity='heavy' still forces the cloud, got {o}")
    finally:
        restore()


def test_hybrid_never_sends_a_prompt_that_does_not_fit_locally():
    """Ollama drops the START of an oversized prompt — the persona and the action
    catalogue — without an error. That turn must go to the cloud instead."""
    big = [{"role": "system", "content": "x" * 18000}, _LIGHT[1]]     # the measured brain payload
    restore, _w = _hybrid("warm", num_ctx=4096)
    try:
        o = llm_router._route_order("standard", None, big, 600)
        check(o[0] == "gemini", f"an 18k-char prompt does not fit 4096 and goes cloud, got {o}")
    finally:
        restore()
    restore, _w = _hybrid("warm", num_ctx=8192)
    try:
        o = llm_router._route_order("standard", None, big, 600)
        check(o[0] == "ollama", f"the same prompt fits 8192 and stays local, got {o}")
    finally:
        restore()


def test_hybrid_falls_back_to_the_cloud_when_ollama_is_offline():
    restore, warmed = _hybrid("down")
    try:
        o = llm_router._route_order("standard", None, _LIGHT, 600)
        check(o[0] == "gemini", f"ollama down: the cloud leads, got {o}")
        check(not warmed, "a server that is down is not asked to warm a model")
    finally:
        restore()
    # ...and end to end: the turn is ANSWERED, by the cloud, without touching ollama.
    restore, _w = _hybrid("down")
    saved = (llm_router._call_ollama, llm_router._call_gemini)
    called = []
    llm_router._call_ollama = lambda *a, **k: called.append("ollama") or "local"
    llm_router._call_gemini = lambda *a, **k: called.append("gemini") or "from the cloud"
    try:
        out = llm_router.universal_llm_call(_LIGHT, max_tokens=600)
        check(out == "from the cloud" and called == ["gemini"],
              f"offline fallback answers from the cloud only, got {out!r} via {called}")
    finally:
        llm_router._call_ollama, llm_router._call_gemini = saved
        restore()


def test_hybrid_uses_the_cloud_while_the_local_model_is_cold_and_warms_it():
    """A cold load was measured at 16-22 s. That turn goes to the cloud and the
    model is loaded in the background, so the next one is local."""
    restore, warmed = _hybrid("cold")
    try:
        o = llm_router._route_order("standard", None, _LIGHT, 600)
        check(o[0] == "gemini", f"cold model: this turn leads with the cloud, got {o}")
        check(len(warmed) == 1, "and one background warm-up is started")
        llm_router._route_order("heavy", None, _LIGHT, 600)
        llm_router._route_order("standard", None, _user("debug this python script"), 600)
        check(len(warmed) == 1, "a turn that was going to the cloud anyway warms nothing")
    finally:
        restore()
    restore, warmed = _hybrid("cold", cold_wait=True)
    try:
        o = llm_router._route_order("standard", None, _LIGHT, 600)
        check(o[0] == "ollama" and not warmed,
              f"JARVIS_LOCAL_COLD_WAIT=1 waits for the local model instead, got {o}")
    finally:
        restore()


def test_local_mode_never_names_a_cloud_provider():
    restore, _w = _hybrid("down", mode="local")
    try:
        for cx in ("standard", "heavy"):
            o = llm_router._route_order(cx, None, _user("debug this python traceback"), 600)
            check(o == ["ollama"], f"local mode is ollama only ({cx}), got {o}")
    finally:
        restore()


def test_cloud_mode_ignores_the_local_state():
    restore, warmed = _hybrid("warm", mode="cloud")
    try:
        o = llm_router._route_order("standard", None, _LIGHT, 600)
        check(o[0] == "gemini" and o[-1] == "ollama" and not warmed,
              f"cloud mode leads with the cloud for a light turn, got {o}")
    finally:
        restore()


def test_the_local_probe_reads_api_ps():
    saved = (llm_router.requests, llm_router._ollama_down_until, llm_router.LOCAL_MODEL)
    llm_router._ollama_down_until = 0.0
    llm_router.LOCAL_MODEL = "llama3.2:3b"

    class _R:
        def __init__(self, models):
            self._m = models

        def raise_for_status(self):
            pass

        def json(self):
            return {"models": [{"name": n} for n in self._m]}

    class ConnectionError(Exception):       # same NAME as requests' own
        pass

    def fake(get):
        llm_router._local_probe.update(at=0.0, model=None)
        llm_router.requests = types.SimpleNamespace(get=get)
        return llm_router._local_state()

    urls = []
    try:
        check(fake(lambda url, timeout: urls.append(url) or _R(["llama3.2:3b"])) == "warm",
              "the model listed by /api/ps is warm")
        check(urls and urls[0].endswith("/api/ps"), f"the probe asks /api/ps, got {urls}")
        check(fake(lambda url, timeout: _R(["llava:latest"])) == "cold",
              "a server holding a different model is cold for this one")
        check(fake(lambda url, timeout: _R([])) == "cold", "a server holding nothing is cold")

        def refuse(url, timeout):
            raise ConnectionError("refused")
        check(fake(refuse) == "down", "a refused connection is down")

        def odd(url, timeout):
            raise ValueError("not json")
        check(fake(odd) == "unknown", "anything else is unknown, not down")
        llm_router._ollama_down_until = time.monotonic() + 60
        check(fake(lambda url, timeout: _R(["llama3.2:3b"])) == "down",
              "an open local breaker reads as down without probing")
    finally:
        llm_router.requests, llm_router._ollama_down_until, llm_router.LOCAL_MODEL = saved
        llm_router._local_probe.update(at=0.0, model=None)


def test_every_local_request_pins_the_context_and_the_keep_alive():
    saved = (llm_router.requests, llm_router.LOCAL_NUM_CTX, llm_router.LOCAL_KEEP_ALIVE)
    sent = []
    llm_router.LOCAL_NUM_CTX, llm_router.LOCAL_KEEP_ALIVE = 8192, "2m"
    llm_router.requests = types.SimpleNamespace(
        post=lambda url, json=None, timeout=None, **k: sent.append(json) or FakeResp(content="ok"))
    try:
        llm_router._call_ollama(_LIGHT, 0.0, 50, False, False, None, 5)
        check(sent and sent[0]["options"].get("num_ctx") == 8192,
              "num_ctx is sent, so the server default cannot truncate a prompt that was judged to fit")
        check(sent[0].get("keep_alive") == "2m", "keep_alive is sent, so VRAM is released when idle")
    finally:
        llm_router.requests, llm_router.LOCAL_NUM_CTX, llm_router.LOCAL_KEEP_ALIVE = saved


def test_a_gemini_timeout_does_not_walk_every_key():
    """2026-11-15: the boot briefing waited out four DeadlineExceeded in a row,
    one per key, while the HUD sat on BOOTING. A timeout is not a key problem."""
    class DeadlineExceeded(Exception):
        pass

    class ResourceExhausted(Exception):
        pass

    saved = (llm_router._gemini_keys, llm_router._import_genai, llm_router._gemini_key_idx,
             set(llm_router._gemini_dead_keys), llm_router._gemini_cooldown_until)
    llm_router._gemini_keys = lambda: ["k1", "k2", "k3", "k4"]
    llm_router._import_genai = lambda: types.SimpleNamespace(configure=lambda api_key=None: None)
    llm_router._gemini_dead_keys.clear()
    llm_router._gemini_cooldown_until = 0.0
    calls = []

    def slow(genai):
        calls.append(1)
        raise DeadlineExceeded("504 Deadline expired before operation could complete.")

    def limited(genai):
        calls.append(1)
        raise ResourceExhausted("429 quota")

    import contextlib
    import io as _io
    try:
        with contextlib.redirect_stdout(_io.StringIO()):
            try:
                llm_router._run_with_gemini_rotation(slow)
                raised = None
            except Exception as e:  # noqa: BLE001
                raised = type(e).__name__
        check(raised == "DeadlineExceeded" and len(calls) == 1,
              f"a deadline is raised after ONE key, got {len(calls)} call(s), {raised}")
        calls.clear()
        with contextlib.redirect_stdout(_io.StringIO()):
            try:
                llm_router._run_with_gemini_rotation(limited)
            except Exception:  # noqa: BLE001
                pass
        check(len(calls) == 4, f"a quota error still rotates through every key, got {len(calls)}")
        check(llm_router._is_deadline_error(TimeoutError("x"))
              and not llm_router._is_deadline_error(ResourceExhausted("429 quota")),
              "only timeouts count as deadline errors")
    finally:
        (llm_router._gemini_keys, llm_router._import_genai, llm_router._gemini_key_idx,
         dead, llm_router._gemini_cooldown_until) = saved
        llm_router._gemini_dead_keys.clear()
        llm_router._gemini_dead_keys.update(dead)


def test_a_llava_model_is_still_local_only():
    """Regression guard: the vision pin must survive the reorder — there is no
    cloud llava, so a cloud-first chain must not capture it."""
    check(llm_router._route_order("heavy", "llava:latest") == ["ollama"],
          "a llava model stays local-only regardless of the cloud order")


TESTS = [test_empty_200_nonstream_raises, test_whitespace_200_nonstream_raises,
         test_nonempty_nonstream_returns, test_empty_200_stream_raises,
         test_nonempty_stream_returns_generator,
         test_cascade_escalates_past_failing_ollama,
         test_gemini_is_the_default_primary,
         test_the_order_is_overridable_without_a_code_change,
         test_a_typo_cannot_silence_the_cloud,
         test_duplicates_are_collapsed_order_preserved,
         test_cloud_first_puts_the_chain_ahead_of_local,
         test_a_llava_model_is_still_local_only,
         test_a_gemini_timeout_does_not_walk_every_key,
         test_hybrid_sends_a_light_turn_local_first,
         test_hybrid_sends_conversation_and_knowledge_to_the_cloud,
         test_hybrid_escalates_heavy_requests_to_the_cloud,
         test_hybrid_never_sends_a_prompt_that_does_not_fit_locally,
         test_hybrid_falls_back_to_the_cloud_when_ollama_is_offline,
         test_hybrid_uses_the_cloud_while_the_local_model_is_cold_and_warms_it,
         test_local_mode_never_names_a_cloud_provider,
         test_cloud_mode_ignores_the_local_state,
         test_the_local_probe_reads_api_ps,
         test_every_local_request_pins_the_context_and_the_keep_alive]


def main():
    print("=" * 60)
    print("llm_router failover harness")
    print("=" * 60)
    for t in TESTS:
        t()
    print("-" * 60)
    print(f"{_passed} passed, {_failed} failed")
    return 0 if _failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
