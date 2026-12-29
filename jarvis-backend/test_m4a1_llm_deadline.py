"""M4A.1, fix 1: a cancelled reply releases its connection, and no call outlives its deadline.

    venv/Scripts/python.exe test_m4a1_llm_deadline.py

Run 020631 (2026-12-29): a cancelled speculative turn left its Groq stream open, the
garbage collector closed it in the middle of the next call, and the desk waited for
itself until it was shut down. The real Groq SDK runs here, against a server on
127.0.0.1. No key, no .env, no network.
"""
import contextlib
import gc
import io
import json
import os
import sys
import tempfile
import threading
import time
import traceback
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

_TMP = tempfile.TemporaryDirectory(prefix="jarvis-m4a1-llm-", ignore_cleanup_errors=True)
os.environ["JARVIS_LOG_DIR"] = _TMP.name
os.environ["JARVIS_LOG_JSONL"] = "false"
_dot = types.ModuleType("dotenv")
_dot.load_dotenv = lambda *a, **k: False
_dot.find_dotenv = lambda *a, **k: ""
_dot.dotenv_values = lambda *a, **k: {}
sys.modules["dotenv"] = _dot
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from modules import config as _config  # noqa: E402

_config.Settings.model_config["env_file"] = None
_config.get_settings.cache_clear()
from groq import Groq  # noqa: E402

from modules import groq_key_manager as gkm  # noqa: E402
from modules import llm_router as lr  # noqa: E402

MSGS = [{"role": "user", "content": "hello"}]
_checks, _fails = 0, []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
    print(f"{'PASS' if cond else 'FAIL'}  {label}", file=sys.__stdout__, flush=True)


# ── a Groq on this machine ──────────────────────────────────────────────────
class _Api(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    gap = 0.02              # seconds between two words
    words = 200
    silent = False          # accept the request, then say nothing

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        if self.silent:
            time.sleep(6)
            return
        head = {"id": "x", "created": 1, "model": "m"}
        if not body.get("stream"):
            out = json.dumps({**head, "object": "chat.completion", "choices": [{
                "index": 0, "finish_reason": "stop",
                "message": {"role": "assistant", "content": "whole"}}]}).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)
            return
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("transfer-encoding", "chunked")
        self.end_headers()
        with contextlib.suppress(OSError):
            for _ in range(self.words):
                d = ("data: " + json.dumps({**head, "object": "chat.completion.chunk", "choices": [
                    {"index": 0, "delta": {"content": "word "}}]}) + "\n\n").encode()
                self.wfile.write(b"%x\r\n" % len(d) + d + b"\r\n")
                self.wfile.flush()
                time.sleep(self.gap)
            self.wfile.write(b"0\r\n\r\n")


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, *a):
        pass


_srv = _Server(("127.0.0.1", 0), _Api)
threading.Thread(target=_srv.serve_forever, daemon=True).start()
URL = f"http://127.0.0.1:{_srv.server_port}"


@contextlib.contextmanager
def groq(*keys, order=("groq",), **api):
    """The router with only Groq in it, and Groq on this machine. Yields every client built."""
    built = []

    def make(**kw):
        built.append(Groq(base_url=URL, **kw))
        return built[-1]

    fakes = {gkm: {"Groq": make, "_KEYS": list(keys or ("k",)), "_active_idx": 0, "_clients": {}},
             lr: {"_route_order": lambda *a, **k: list(order), "_cloud_breaker_open": lambda n: False,
                  "_trip_cloud_breaker": lambda *a, **k: None}, _Api: api}
    saved = {o: {n: getattr(o, n) for n in v} for o, v in fakes.items()}
    for o, v in fakes.items():
        for n, x in v.items():
            setattr(o, n, x)
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            yield built
    finally:
        for o, v in saved.items():
            for n, x in v.items():
                setattr(o, n, x)


def open_connections(client):
    """How many of this client's pooled connections still belong to a request."""
    pool = client._client._transport._pool
    return sum(not c.is_idle() and not c.is_closed() for c in pool.connections)


def on_thread(fn, wait):
    """(finished, result or exception, seconds). A hang costs `wait`, not the suite."""
    box = {}

    def run():
        try:
            box["r"] = fn()
        except BaseException as e:  # noqa: BLE001
            box["r"] = e
    t0 = time.perf_counter()
    th = threading.Thread(target=run, daemon=True)
    th.start()
    th.join(wait)
    return not th.is_alive(), box.get("r"), time.perf_counter() - t0


# ── every way a stream can end closes its connection ────────────────────────
def t_a_cancelled_stream_gives_its_connection_back():
    gc.disable()            # so that nothing but the router can have closed it
    try:
        with groq() as built:
            s = lr.universal_llm_call(MSGS, stream=True, timeout=10.0)
            first = next(iter(s))
            held = open_connections(built[0])
            has_close = callable(getattr(s, "close", None))
            if has_close:
                s.close()
            left = open_connections(built[0])
        check(first.strip() == "word" and held == 1, f"the stream is running ({first!r}, {held} connection)")
        check(has_close, "what brain.py calls close() on has a close()")
        check(left == 0, f"close() returns only when the connection is released ({left} left)")
        with groq() as built, contextlib.suppress(AttributeError, TypeError):
            with lr.universal_llm_call(MSGS, stream=True, timeout=10.0) as s:
                next(s)
            check(open_connections(built[0]) == 0, "leaving a `with` releases it too")
        with groq() as built:
            s = lr.universal_llm_call(MSGS, stream=True, timeout=10.0)
            next(iter(s))
            del s
            time.sleep(0.4)
            left = open_connections(built[0])
        check(left == 0, f"and so does a caller who simply walks away ({left} left)")
        with groq(words=5, gap=0.0) as built:
            text = "".join(lr.universal_llm_call(MSGS, stream=True, timeout=10.0))
            left = open_connections(built[0])
        check(text == "word " * 5 and left == 0, f"a stream read to its end is whole and closed ({text!r}, {left})")
    finally:
        gc.enable()


def t_every_provider_stream_is_closed():
    closed = []

    class Raw:
        """What a provider hands back: chunks, and a connection behind them."""
        def __init__(self, name, chunks):
            self.name, self.chunks = name, iter(chunks)

        def __iter__(self):
            return self.chunks

        def close(self):
            closed.append(self.name)

        cancel = close

    class Posted:
        """requests.post(..., stream=True), as the three HTTP providers use it."""
        def __init__(self, url, **kw):
            self.line = (b'{"message": {"content": "a "}}' if Posted.name == "ollama"
                         else b'data: {"choices":[{"delta":{"content":"a "}}]}')

        def __enter__(self):
            return self

        def __exit__(self, *a):
            closed.append(Posted.name)

        def raise_for_status(self):
            pass

        def iter_lines(self):
            return iter([self.line] * 9)

    reply = types.SimpleNamespace
    chunk = reply(choices=[reply(delta=reply(content="a "))])
    client = reply(chat=reply(completions=reply(create=lambda **k: Raw("groq", [chunk] * 9))))

    class GeminiReply:
        def __init__(self):
            self._iterator = Raw("gemini", [])

        def __iter__(self):
            return iter([reply(text="a ")] * 9)

    genai = reply(GenerativeModel=lambda *a, **k: reply(generate_content=lambda *a, **k: GeminiReply()))
    real = {n: getattr(lr, n) for n in ("run_with_key_rotation", "_run_with_gemini_rotation",
                                        "_route_order", "_cloud_breaker_open")}
    real_post, env = lr.requests.post, dict(os.environ)
    os.environ.update(OPENROUTER_API_KEY="k", NVIDIA_API_KEY="k")
    lr.requests.post = Posted
    lr.run_with_key_rotation = lambda fn: fn(client)
    lr._run_with_gemini_rotation = lambda fn: fn(genai)
    lr._cloud_breaker_open = lambda n: False
    try:
        for name in ("groq", "gemini", "openrouter", "nvidia", "ollama"):
            Posted.name = name
            lr._route_order = lambda *a, _n=name, **k: [_n]
            closed.clear()
            with contextlib.redirect_stdout(io.StringIO()):
                s = lr.universal_llm_call(MSGS, stream=True, timeout=5.0)
                next(iter(s))
                getattr(s, "close", lambda: None)()
                now = list(closed)
                del s
            check(now == [name], f"{name}: close() reaches the connection, once ({now})")
    finally:
        lr.requests.post = real_post
        for n, f in real.items():
            setattr(lr, n, f)
        for k in ("OPENROUTER_API_KEY", "NVIDIA_API_KEY"):
            os.environ.pop(k, None)
            if k in env:
                os.environ[k] = env[k]


def t_a_fault_in_mid_stream_closes_it_and_reaches_the_caller():
    closed = []

    def raw():
        try:
            yield "one "
            raise RuntimeError("connection reset")
        finally:
            closed.append(1)

    real = lr._route_order, lr._call_groq
    lr._route_order, lr._call_groq = (lambda *a, **k: ["groq"]), (lambda *a, **k: raw())
    got, err = [], None
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            for c in lr.universal_llm_call(MSGS, stream=True, timeout=5.0):
                got.append(c)
    except RuntimeError as e:
        err = str(e)
    finally:
        lr._route_order, lr._call_groq = real
    check(got == ["one "] and err == "connection reset" and closed == [1],
          f"the caller hears the fault after what came before it ({got}, {err}, closed {closed})")


def t_cancelling_over_and_over_never_hangs():
    """The live hang, as it happened: cancel a stream, make the next call, again and again."""
    old = gc.get_threshold()
    gc.set_threshold(200, 5, 5)         # collect often: the hang needed a collection in a bad moment
    pairs, slow = 0, 0.0

    def turn():
        s = lr.universal_llm_call(MSGS, stream=True, timeout=10.0)
        next(iter(s))
        close = getattr(s, "close", None)
        if callable(close):
            close()

    try:
        with groq():
            stop = time.perf_counter() + 6.0
            hung = False
            while time.perf_counter() < stop and not hung:
                ok1, _, _ = on_thread(turn, 5.0)
                ok2, said, took = on_thread(lambda: lr.universal_llm_call(MSGS, timeout=10.0), 5.0)
                hung = not (ok1 and ok2 and said == "whole")
                pairs, slow = pairs + 1, max(slow, took)
    finally:
        gc.set_threshold(*old)
    check(not hung and pairs >= 20, f"{pairs} cancelled streams, each followed by a call: "
                                    f"{'one HUNG' if hung else 'none hung'} (slowest call {slow:.2f} s)")


# ── the clock ───────────────────────────────────────────────────────────────
def t_a_call_stuck_in_a_lock_is_left_at_its_deadline():
    """The pool's lock, held for ever: no socket timeout can see this."""
    with groq() as built:
        assert lr.universal_llm_call(MSGS, timeout=5.0) == "whole"
        pool = built[0]._client._transport._pool
        pool._optional_thread_lock._lock.acquire()
        done, said, took = on_thread(lambda: lr.universal_llm_call(MSGS, timeout=1.0), 4.0)
        fresh = gkm._client("k") is not built[0]
        after = on_thread(lambda: lr.universal_llm_call(MSGS, timeout=5.0), 4.0)
        pool._optional_thread_lock._lock.release()
    check(done and took < 2.0, f"a 1 s call ends after {took:.2f} s although its thread is still stuck")
    check(isinstance(said, str) and "unreachable" in said, f"and says so honestly ({str(said)[:50]!r})")
    check(fresh and len(built) == 2, f"the stuck key has a new client ({len(built)} built)")
    check(after[0] and after[1] == "whole", f"so the very next call is answered ({after[1]!r}, {after[2]:.2f} s)")


def t_only_the_stuck_key_loses_its_client():
    with groq("a", "b") as built:
        a, b = gkm._client("a"), gkm._client("b")
        brain = types.SimpleNamespace(client=a)
        had = sys.modules.get("brain")
        sys.modules["brain"] = brain
        try:
            dropped = gkm.drop_client(a) if hasattr(gkm, "drop_client") else None
            check(dropped is True and gkm._client("a") is not a and gkm._client("b") is b,
                  "one key gets a new client, the other keeps its own")
            check(brain.client is gkm._client("a"), "brain.client does not keep the stuck one")
            check(getattr(gkm, "drop_client", lambda c: None)(object()) is False,
                  "a client that is not ours is left alone")
            check(len(built) == 3 and not a.is_closed(), "the old one is dropped, not closed: closing needs its lock")
        finally:
            sys.modules.pop("brain", None)
            if had is not None:
                sys.modules["brain"] = had


def t_a_stream_that_drips_ends_at_its_deadline():
    with groq(gap=0.1, words=60) as built:      # a word every 0.1 s: no single read is ever late
        t0, got, err = time.perf_counter(), 0, None
        try:
            for _ in lr.universal_llm_call(MSGS, stream=True, timeout=1.0):
                got += 1
        except TimeoutError as e:
            err = str(e)
        took = time.perf_counter() - t0
        time.sleep(0.3)
        left = open_connections(built[0])
    check(err is not None and "timed out" in err and took < 2.0,
          f"60 words at 0.1 s each stop at the 1 s deadline ({got} words, {took:.2f} s, {err})")
    check(left == 0, f"and the connection is released ({left} left)")


def t_nobody_is_reading_at_the_deadline():
    with groq(gap=0.05, words=200) as built:
        s = lr.universal_llm_call(MSGS, stream=True, timeout=0.6)
        next(iter(s))
        time.sleep(1.0)                             # he speaks the first sentence, and the words keep coming
        left = open_connections(built[0])
        got, err = 0, None
        try:
            for _ in s:
                got += 1
        except TimeoutError as e:
            err = str(e)
    check(left == 0, f"the connection is released at the deadline, listener or not ({left} left)")
    check(3 < got < 30 and "timed out" in str(err), f"what came in time is still handed over, then he hears it was cut ({got}, {err})")


def t_words_already_here_are_not_cut_off():
    with groq(gap=0.0, words=8):
        out = []
        for i, c in enumerate(lr.universal_llm_call(MSGS, stream=True, timeout=0.6)):
            out.append(c)
            if i == 0:
                time.sleep(1.0)                 # he is speaking the first sentence
    check(len(out) == 8, f"a slow listener still gets a reply that arrived in time ({len(out)} of 8)")


def t_a_silent_provider_leaves_time_for_the_next():
    asked = []

    def silent(*a, **k):
        asked.append(("groq", a[5]))
        time.sleep(5)

    def backup(*a, **k):
        asked.append(("openrouter", a[5]))
        return iter(["Backup."]) if a[3] else "Backup."

    real = {n: getattr(lr, n) for n in ("_route_order", "_call_groq", "_call_openrouter", "_cloud_breaker_open",
                                        "_trip_cloud_breaker")}
    tripped = []
    lr._route_order = lambda *a, **k: ["groq", "openrouter"]
    lr._call_groq, lr._call_openrouter = silent, backup
    lr._cloud_breaker_open = lambda n: False
    lr._trip_cloud_breaker = lambda n, e: tripped.append((n, lr._should_trip(e)))
    try:
        for stream in (False, True):
            asked.clear()
            with contextlib.redirect_stdout(io.StringIO()):
                done, said, took = on_thread(
                    lambda: "".join(lr.universal_llm_call(MSGS, stream=stream, timeout=2.0)), 4.5)
            check(done and said == "Backup." and took < 2.0,
                  f"stream={stream}: the second provider answers inside the 2 s ({said!r}, {took:.2f} s)")
            check([n for n, _ in asked] == ["groq", "openrouter"] and asked[0][1] == 1.0 and 0.5 < asked[1][1] < 1.05,
                  f"stream={stream}: each is told how long it has ({asked})")
        check(tripped == [("groq", True)] * 2, f"the silent one opens its breaker like any timeout ({tripped})")
        lr._call_openrouter = silent
        with contextlib.redirect_stdout(io.StringIO()):
            done, said, took = on_thread(lambda: lr.universal_llm_call(MSGS, timeout=1.0), 4.0)
        check(done and took < 1.5 and "unreachable" in str(said),
              f"two silent providers together still end at the caller's 1 s ({took:.2f} s)")
    finally:
        for n, f in real.items():
            setattr(lr, n, f)


def t_the_shares():
    f = getattr(lr, "_leg_limit", lambda *a: None)
    check(f(60.0, True, True) == 60.0 and f(15.0, True, False) == 15.0, "the last provider gets all that is left")
    check(f(60.0, False, True) == 30.0, "a stream's first word gets half")
    check(f(120.0, False, False) == 105.0, "a long whole reply (the code writer) keeps nearly everything")
    check(f(15.0, False, False) == 7.5, "a short one (the classifier) gets half")


def t_the_agent_and_the_eye_have_the_same_clock():
    from modules import tool_calls as tc
    real = lr._tool_call_groq, lr.run_with_key_rotation, gkm.run_with_key_rotation, os.environ.get("JARVIS_VISION_ORDER")
    lr._tool_call_groq = lambda *a: time.sleep(5)
    tool = [{"name": "t", "description": "d", "input_schema": {"type": "object", "properties": {}}}]
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            done, turn, took = on_thread(
                lambda: lr.universal_tool_call(MSGS, tool, timeout=0.6, provider="groq"), 3.0)
        check(done and took < 1.5 and isinstance(turn, tc.ToolTurn) and not turn.ok,
              f"a tool turn is given up at its deadline ({took:.2f} s)")
        gkm.run_with_key_rotation = lambda fn: time.sleep(5)
        os.environ["JARVIS_VISION_ORDER"] = "groq"
        from modules import ram_budget
        real_post, real_apply = lr.requests.post, ram_budget.apply
        ram_budget.apply = lambda *a: 5.0           # it asks a local Ollama what is loaded
        lr.requests.post = lambda *a, **k: types.SimpleNamespace(
            raise_for_status=lambda: None, json=lambda: {"response": "a desk"})
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                done, said, took = on_thread(lambda: lr.universal_vision_call("what", "aGk=", timeout=0.6), 3.0)
        finally:
            lr.requests.post, ram_budget.apply = real_post, real_apply
        check(done and took < 1.5 and said == "a desk", f"so is a look at the screen ({said!r}, {took:.2f} s)")
    finally:
        lr._tool_call_groq, lr.run_with_key_rotation, gkm.run_with_key_rotation = real[:3]
        os.environ.pop("JARVIS_VISION_ORDER", None)
        if real[3] is not None:
            os.environ["JARVIS_VISION_ORDER"] = real[3]


def t_a_slow_gemini_key_gets_a_new_client():
    configured = []

    class Genai:
        """The SDK's shape: configure() is global, the default client is cached until the next one."""
        def __init__(self):
            self.client = types.SimpleNamespace(get_default_generative_client=lambda: self.made)

        def configure(self, api_key):
            configured.append(api_key)
            self.made = object()

        def GenerativeModel(self, name, **kw):
            return types.SimpleNamespace(name=name)

    genai, block = Genai(), threading.Event()
    real = {n: getattr(lr, n) for n in ("_import_genai", "_gemini_keys", "_gemini_clients", "_gemini_models",
                                        "_gemini_configured_for", "_gemini_key_idx", "_gemini_dead_keys",
                                        "_gemini_cooldown_until")}
    lr._import_genai, lr._gemini_keys = (lambda: genai), (lambda: ["k1", "k2"])
    lr._gemini_clients, lr._gemini_models = {}, lr.OrderedDict()
    lr._gemini_configured_for, lr._gemini_key_idx = None, 0
    lr._gemini_dead_keys, lr._gemini_cooldown_until = set(), 0.0
    try:
        first = lr._run_with_gemini_rotation(lambda g: lr._gemini_model(g, "m"))
        bounded = getattr(lr, "_bounded", None)
        err = None
        try:
            bounded("gemini", lambda: lr._run_with_gemini_rotation(lambda g: block.wait(5)), 0.3)
        except Exception as e:  # noqa: BLE001
            err = type(e).__name__
        again = lr._run_with_gemini_rotation(lambda g: lr._gemini_model(g, "m"))
        check(err == "LLMDeadline" and again is not first and configured == ["k1", "k1"],
              f"its client and models are built again ({err}, configured {len(configured)} times)")
    finally:
        block.set()
        for n, v in real.items():
            setattr(lr, n, v)


def t_the_turn_clock_follows_the_call():
    """main and brain time a voice turn through a ContextVar: the call's own thread must still see it."""
    from modules import turn_timing
    seen = []
    real = lr._route_order, lr._call_groq
    lr._route_order = lambda *a, **k: ["groq"]
    lr._call_groq = lambda *a, **k: seen.append((turn_timing.turn_open(), threading.current_thread().daemon)) or "ok"
    try:
        turn_timing.begin_turn()
        with contextlib.redirect_stdout(io.StringIO()):
            lr.universal_llm_call(MSGS)
    finally:
        turn_timing.end_turn()
        lr._route_order, lr._call_groq = real
    check(seen == [(True, True)], f"the open turn is visible, and the thread cannot hold up a shutdown ({seen})")


if __name__ == "__main__":
    for _n, _f in [(n, f) for n, f in list(globals().items()) if n.startswith("t_")]:
        try:
            _f()
        except Exception:  # noqa: BLE001
            check(False, f"{_n} raised")
            traceback.print_exc(file=sys.stdout)
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    sys.exit(1 if _fails else 0)
