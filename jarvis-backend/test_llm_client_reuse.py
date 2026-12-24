import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_llm_client_reuse.py - one Groq client and one Gemini client per key,
reused, and a classify-only model route behind env flags.

WHY THIS EXISTS
---------------
WP-4.8 run 000541: classify_intent took 1758 ms p50, and every LLM call built
its client from nothing.

  * groq_key_manager built a new Groq client (connection pool, TLS handshake)
    on every attempt. Now there is one per key, still with max_retries=0.
  * llm_router called `genai.configure()` on every attempt. configure is
    process-global and empties the SDK's client cache, so every call rebuilt
    the transport. A GenerativeModel binds its client lazily, so with two
    threads on two keys a request could go out on the other thread's key.
    Now a key's client is built once under a lock, and configure runs only
    when the key changes. Each model is bound to its key's client inside the
    lock, and models are reused (bounded).
  * classify_intent passes purpose="classify". JARVIS_CLASSIFY_GEMINI_MODEL,
    JARVIS_CLASSIFY_GROQ_MODEL and JARVIS_CLASSIFY_REASONING_EFFORT pick a
    fast model for it. Unset, nothing changes. A failure under an override does
    not open the provider's shared breaker.

Fakes only: the Groq constructor, the genai module and every provider leg are
stubbed; nothing dials. dotenv is stubbed and the settings never read the
desk's .env file.
"""
import ast
import contextlib
import io
import os
import sys
import threading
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
    from modules import groq_key_manager as gkm  # noqa: E402
    from modules import llm_router as lr  # noqa: E402
finally:
    if _saved_dotenv is not None:
        sys.modules["dotenv"] = _saved_dotenv
    else:
        sys.modules.pop("dotenv", None)

_checks = 0
_fails: list[str] = []
MSGS = [{"role": "system", "content": "route this"}, {"role": "user", "content": "open chrome"}]
_ENV = ("JARVIS_CLASSIFY_GEMINI_MODEL", "JARVIS_CLASSIFY_GROQ_MODEL",
        "JARVIS_CLASSIFY_REASONING_EFFORT")


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")
    else:
        print(f"PASS  {label}")


# ── Groq: one client per key ────────────────────────────────────────────────
class _RateLimited(Exception):
    status_code = 429


@contextlib.contextmanager
def groq_rig(keys):
    built: list[dict] = []

    def fake_groq(**kw):
        time.sleep(0.01)                 # widen any construction race
        built.append(dict(kw))
        return types.SimpleNamespace(key=kw.get("api_key"), max_retries=kw.get("max_retries"))

    saved = (gkm.Groq, gkm._KEYS, gkm._active_idx)
    gkm.Groq, gkm._KEYS, gkm._active_idx = fake_groq, list(keys), 0
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            yield built
    finally:
        gkm.Groq, gkm._KEYS, gkm._active_idx = saved


def test_a_key_reuses_one_groq_client():
    with groq_rig(["gsk_a", "gsk_b"]) as built:
        got = [gkm.run_with_key_rotation(lambda c: c) for _ in range(3)]
        first = gkm.get_initial_client()
    check(len(built) == 1, f"three calls on one key build one client ({len(built)})")
    check(got[0] is got[1] is got[2] is first, "every call, and brain.client, get the same client")
    check(bool(built) and built[0].get("max_retries") == 0,
          f"still built with max_retries=0 ({built})")


def test_rotation_builds_each_key_once():
    with groq_rig(["gsk_a", "gsk_b"]) as built:
        def limited_on_a(c):
            if c.key == "gsk_a":
                raise _RateLimited("429 rate limit")
            return c.key
        r1 = gkm.run_with_key_rotation(limited_on_a)
        gkm._active_idx = 0
        r2 = gkm.run_with_key_rotation(limited_on_a)
    check(r1 == r2 == "gsk_b", f"a 429 rotates to the next key ({r1}, {r2})")
    check(len(built) == 2 and all(b.get("max_retries") == 0 for b in built),
          f"two keys, two clients, however often they rotate ({len(built)})")


def test_concurrent_first_use_builds_one_client():
    with groq_rig(["gsk_c"]) as built:
        out = []
        ts = [threading.Thread(target=lambda: out.append(gkm._client("gsk_c"))) for _ in range(8)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
    check(len(built) == 1 and len({id(c) for c in out}) == 1,
          f"eight threads at once build one client ({len(built)} built)")


# ── Gemini: configure once per key, models bound to their key ───────────────
class _FakeGenai:
    """The legacy SDK's shape: configure() is global, models bind lazily."""

    def __init__(self, quota_on=()):
        self.configured: list[str] = []
        self.active = None
        self.quota_on = set(quota_on)
        self.client = types.SimpleNamespace(get_default_generative_client=self._make)
        outer = self

        class GenerativeModel:
            built: list = []

            def __init__(self, name, system_instruction=None, generation_config=None):
                self.name, self._client = name, None
                GenerativeModel.built.append(self)

            def generate_content(self, contents, stream=False, request_options=None):
                if self._client is None:          # the SDK's lazy binding
                    self._client = outer._make()
                key = self._client.key
                if key in outer.quota_on:
                    raise Exception("429 You exceeded your current quota")
                if stream:
                    return iter([types.SimpleNamespace(text=f"{key}|one "),
                                 types.SimpleNamespace(text="two")])
                return types.SimpleNamespace(text=f"{key}|{self.name}")

        self.GenerativeModel = GenerativeModel

    def configure(self, api_key=None):
        time.sleep(0.005)                        # widen the configure/bind window
        self.configured.append(api_key)
        self.active = api_key

    def _make(self):
        return types.SimpleNamespace(key=self.active)


@contextlib.contextmanager
def gemini_rig(genai, keys=("k1", "k2")):
    names = ("_import_genai", "_gemini_keys", "_gemini_key_idx", "_gemini_cooldown_until")
    saved = {n: getattr(lr, n) for n in names}
    saved_dead = set(lr._gemini_dead_keys)
    lr._import_genai = lambda: genai
    lr._gemini_keys = lambda: list(keys)
    lr._gemini_key_idx, lr._gemini_cooldown_until = 0, 0.0
    lr._gemini_dead_keys.clear()
    for cache in ("_gemini_clients", "_gemini_models"):
        if hasattr(lr, cache):
            getattr(lr, cache).clear()
    if hasattr(lr, "_gemini_configured_for"):
        lr._gemini_configured_for = None
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            yield
    finally:
        for n, v in saved.items():
            setattr(lr, n, v)
        lr._gemini_dead_keys.clear()
        lr._gemini_dead_keys.update(saved_dead)


def _gem(stream=False, prompt="route this", model=None):
    msgs = [{"role": "system", "content": prompt}, {"role": "user", "content": "open chrome"}]
    extra = {"model": model} if model else {}
    out = lr._call_gemini(msgs, 0.0, 64, stream, not stream, 10.0, **extra)
    return "".join(out) if stream else out


def test_one_key_configures_once_and_reuses_its_model():
    g = _FakeGenai()
    with gemini_rig(g):
        got = [_gem() for _ in range(3)]
    check(all(r.startswith("k1|") for r in got), f"every call answered on key 1 ({got})")
    check(g.configured == ["k1"], f"configure() ran once, not per call ({g.configured})")
    check(len(g.GenerativeModel.built) == 1,
          f"the same prompt reuses its model ({len(g.GenerativeModel.built)} built)")


def test_switching_keys_reconfigures_once_per_new_key():
    g = _FakeGenai()
    with gemini_rig(g):
        a = _gem()
        lr._gemini_key_idx = 1
        b = _gem()
        lr._gemini_key_idx = 0
        c = _gem()
    check(a.startswith("k1|") and b.startswith("k2|") and c.startswith("k1|"),
          f"each call answers on its own key ({a}, {b}, {c})")
    check(g.configured == ["k1", "k2"],
          f"a new key configures once; back to a known key does not ({g.configured})")


def test_a_quota_error_rotates_onto_the_next_keys_client():
    g = _FakeGenai(quota_on={"k1"})
    with gemini_rig(g):
        r = _gem()
        sticky = lr._gemini_key_idx
    check(r.startswith("k2|"), f"the call answers on key 2 ({r})")
    check(sticky == 1 and g.configured == ["k1", "k2"],
          f"key 2 becomes sticky, each key configured once ({sticky}, {g.configured})")


def test_a_stream_uses_the_bound_client():
    g = _FakeGenai()
    with gemini_rig(g):
        r = _gem(stream=True)
    check(r == "k1|one two", f"the stream answers on its key ({r!r})")


def test_two_threads_on_two_keys_never_cross():
    g = _FakeGenai()
    crossed, answered_n = [], []
    with gemini_rig(g, keys=("kA", "kB")):
        barrier = threading.Barrier(2)

        def worker(key):
            for i in range(10):
                lr._gemini_tls.key = key
                m = lr._gemini_model(g, "m", system_instruction=f"p{i}",
                                     generation_config={"t": 0})
                barrier.wait()
                answered = m.generate_content(["x"]).text.split("|")[0]
                answered_n.append(key)
                if answered != key:
                    crossed.append((key, answered))
            lr._gemini_tls.key = None

        ts = [threading.Thread(target=worker, args=(k,)) for k in ("kA", "kB")]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
    check(len(answered_n) == 20 and crossed == [],
          f"all 20 requests answered, none on the other thread's key "
          f"({len(answered_n)}, {crossed[:3]})")
    check(sorted(g.configured) == ["kA", "kB"],
          f"each key configured once under the lock ({g.configured})")


def test_the_model_cache_is_bounded():
    g = _FakeGenai()
    with gemini_rig(g):
        for i in range(lr._GEMINI_MODEL_CACHE + 8):
            _gem(prompt=f"prompt {i}")
        size = len(lr._gemini_models)
    check(size == lr._GEMINI_MODEL_CACHE, f"the model cache stays at its bound ({size})")


def test_a_fake_without_a_client_module_still_rotates():
    calls = []
    plain = types.SimpleNamespace(configure=lambda api_key=None: calls.append(api_key))
    with gemini_rig(plain):
        r = lr._run_with_gemini_rotation(lambda genai: "ok")
    check(r == "ok", f"a configure-only genai (the other harnesses' fake) still works ({r})")


# ── the classify route ──────────────────────────────────────────────────────
@contextlib.contextmanager
def env(**values):
    saved = {k: os.environ.get(k) for k in _ENV}
    for k in _ENV:
        os.environ.pop(k, None)
    os.environ.update({k: v for k, v in values.items() if v is not None})
    try:
        yield
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


@contextlib.contextmanager
def route(order):
    names = ("_route_order", "_cloud_breaker_open", "_trip_cloud_breaker",
             "run_with_key_rotation")
    saved = {n: getattr(lr, n) for n in names}
    trips, sent = [], []

    class _Completions:
        def create(self, **kw):
            sent.append(kw)
            msg = types.SimpleNamespace(content='{"intent": "PC_OP"}')
            return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)])

    fake_client = types.SimpleNamespace(chat=types.SimpleNamespace(completions=_Completions()))
    lr._route_order = lambda *a, **k: list(order)
    lr._cloud_breaker_open = lambda name: False
    lr._trip_cloud_breaker = lambda name, e=None, *a, **k: trips.append(name)
    lr.run_with_key_rotation = lambda fn: fn(fake_client)
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            yield sent, trips, buf
    finally:
        for n, v in saved.items():
            setattr(lr, n, v)


def test_unset_flags_change_nothing():
    with env():
        check(lr._purpose_overrides("classify") == {}, "no flags, no overrides")
        saved = lr._call_groq
        seen = []

        def strict(messages, temperature, max_tokens, stream, json_mode, timeout):
            seen.append(1)                 # the other harnesses' six-argument fake
            return "fine"
        lr._call_groq = strict
        try:
            with route(["groq"]):
                out = lr.universal_llm_call(MSGS, json_mode=True, purpose="classify")
        finally:
            lr._call_groq = saved
    check(out == "fine" and seen == [1], f"a classify call reaches a strict leg unchanged ({out!r})")


def test_the_groq_flags_reach_the_classify_call_only():
    with env(JARVIS_CLASSIFY_GROQ_MODEL="openai/gpt-oss-test",
             JARVIS_CLASSIFY_REASONING_EFFORT="low"):
        with route(["groq"]) as (sent, trips, buf):
            lr.universal_llm_call(MSGS, json_mode=True, purpose="classify")
            lr.universal_llm_call(MSGS, json_mode=True)
            try:
                list(lr._call_groq(MSGS, 0.6, 50, True, False, 10.0))
            except Exception:  # noqa: BLE001 -- the fake has no stream; the kwargs are what count
                pass
    check(len(sent) == 3, f"three calls made ({len(sent)})")
    if len(sent) == 3:
        c, plain, streamed = sent
        check(c["model"] == "openai/gpt-oss-test" and c.get("reasoning_effort") == "low"
              and c.get("reasoning_format") == "hidden",
              f"classify gets its model and low effort ({c.get('model')}, {c.get('reasoning_effort')})")
        expect_fmt = lr._groq_reasoning_kwargs(lr.GROQ_MODEL).get("reasoning_format")
        check(plain["model"] == lr.GROQ_MODEL and "reasoning_effort" not in plain
              and plain.get("reasoning_format") == expect_fmt,
              f"the reply keeps the default model and reasoning format, no effort "
              f"({plain.get('model')}, {plain.get('reasoning_format')})")
        check(streamed.get("stream") is True and streamed["model"] == lr.GROQ_MODEL
              and streamed.get("reasoning_format") == expect_fmt
              and "reasoning_effort" not in streamed,
              f"the streamed reply carries the same reasoning format ({streamed.get('reasoning_format')})")
    check("model=openai/gpt-oss-test" in buf.getvalue(),
          "the [LLM] line names the classify model")


def test_effort_goes_only_to_a_reasoning_model():
    with env(JARVIS_CLASSIFY_GROQ_MODEL="plain-model-test",
             JARVIS_CLASSIFY_REASONING_EFFORT="low"):
        with route(["groq"]) as (sent, trips, buf):
            lr.universal_llm_call(MSGS, json_mode=True, purpose="classify")
    check(bool(sent) and sent[0]["model"] == "plain-model-test"
          and "reasoning_effort" not in sent[0] and "reasoning_format" not in sent[0],
          f"a non-reasoning model gets neither field ({sent[:1]})")


def test_a_bad_effort_is_ignored_with_one_warning():
    lr._bad_effort_warned.discard("turbo")
    buf = io.StringIO()
    with env(JARVIS_CLASSIFY_REASONING_EFFORT="turbo"), contextlib.redirect_stdout(buf):
        a = lr._purpose_overrides("classify")
        b = lr._purpose_overrides("classify")
    check(a == b == {}, f"an unknown effort is not sent ({a})")
    check(buf.getvalue().count("ignored") == 1, "and is reported once")


def test_the_gemini_flag_picks_the_classify_model():
    g = _FakeGenai()
    with env(JARVIS_CLASSIFY_GEMINI_MODEL="gemini-classify-test"), gemini_rig(g):
        with route(["gemini"]) as (sent, trips, buf):
            c = lr.universal_llm_call(MSGS, json_mode=True, purpose="classify")
            plain = lr.universal_llm_call(MSGS, json_mode=True)
    check(c.endswith("|gemini-classify-test"), f"classify answers on its model ({c})")
    check(plain.endswith("|" + lr.GEMINI_MODEL), f"the reply keeps the default ({plain})")
    check("gemini answered model=gemini-classify-test" in buf.getvalue(),
          "the [LLM] line names it")


def test_an_override_failure_does_not_open_the_shared_breaker():
    g = _FakeGenai(quota_on={"k1", "k2"})
    with env(JARVIS_CLASSIFY_GEMINI_MODEL="gemini-classify-test"), gemini_rig(g):
        with route(["gemini", "groq"]) as (sent, trips, buf):
            out = lr.universal_llm_call(MSGS, json_mode=True, purpose="classify")
            lr._gemini_cooldown_until = 0.0
            lr.universal_llm_call(MSGS, json_mode=True)
    check(out == '{"intent": "PC_OP"}', f"groq answers when the override fails ({out!r})")
    check(trips == ["gemini"],
          f"only the reply's own gemini failure opens the breaker ({trips})")


def test_classify_intent_asks_for_the_classify_route():
    tree = ast.parse((HERE / "brain.py").read_text(encoding="utf-8"))
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "classify_intent":
            for call in ast.walk(node):
                if (isinstance(call, ast.Call)
                        and getattr(call.func, "id", None) == "universal_llm_call"):
                    found += [getattr(kw.value, "value", None) for kw in call.keywords
                              if kw.arg == "purpose"]
    check(found == ["classify"], f"classify_intent passes purpose='classify' ({found})")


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
