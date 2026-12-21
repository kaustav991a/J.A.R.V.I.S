import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_urgency_budget.py - a background JSON classifier must not starve the cascade.

WHY THIS EXISTS
---------------
Desk run 2026-12-22 (desk-20261222-001004.log). Every one of Mousumi's bridge
messages ran partner_contact's urgency check: universal_llm_call(max_tokens=16,
json_mode=True). Every live text model now reasons before it answers, so 16
tokens is all reasoning and no answer:

  groq        400 json_validate_failed, failed_generation ''   (:178 ... :422)
  openrouter  "returned an empty 200 response"                 (:213)
  nvidia      HTTPError, status not logged                     (:214)
  gemini      504 after the call's 20 s timeout                 (:209, :383)

The Gemini timeout opened the SHARED breaker for 180 s, so one background check
took Gemini away from Kaustav's own turns (:248, :255). Same lesson as F-44
(classify_intent at 140 tokens): a reasoning model needs headroom.

No network: the providers are replaced with fakes.
"""
import ast
import contextlib
import io
import sys
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from modules import llm_router as lr  # noqa: E402
from modules import partner_contact as pc  # noqa: E402

MIN_JSON_BUDGET = 512

_checks = 0
_fails: list[str] = []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")


def test_the_urgency_call_has_a_reasoning_safe_budget_and_spares_the_breakers():
    seen = {}

    def fake(messages, **kw):
        seen.update(kw)
        return '{"urgent": false}'

    saved = lr.universal_llm_call
    lr.universal_llm_call = fake
    try:
        out = pc._router_call([{"role": "user", "content": "x"}])
    finally:
        lr.universal_llm_call = saved
    check(out == '{"urgent": false}', "the model's verdict comes back as-is")
    check(seen.get("max_tokens", 0) >= MIN_JSON_BUDGET,
          f"max_tokens >= {MIN_JSON_BUDGET} (was 16, all of it reasoning): {seen.get('max_tokens')}")
    check(seen.get("json_mode") is True, "still asks for JSON")
    check(seen.get("trip_breaker") is False,
          "a background check never trips a breaker the owner's turns depend on")


def _json_callers():
    """Every universal_llm_call(json_mode=True) in the shipped code, with its budget."""
    found = []
    for path in sorted(HERE.rglob("*.py")):
        rel = path.relative_to(HERE).as_posix()
        if rel.startswith(("venv/", "tests/")) or path.name.startswith("test_"):
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call)
                    and getattr(node.func, "id", getattr(node.func, "attr", None)) == "universal_llm_call"):
                continue
            kw = {k.arg: k.value for k in node.keywords if k.arg}
            jm = kw.get("json_mode")
            if not (isinstance(jm, ast.Constant) and jm.value is True):
                continue
            mt = kw.get("max_tokens")
            budget = mt.value if isinstance(mt, ast.Constant) else None
            found.append((f"{rel}:{node.lineno}", budget))
    return found


def test_no_json_caller_is_starved():
    callers = _json_callers()
    check(len(callers) >= 2, f"the scan finds the JSON callers ({callers})")
    low = [(where, b) for where, b in callers if not isinstance(b, int) or b < MIN_JSON_BUDGET]
    check(not low, f"every json_mode=True call has max_tokens >= {MIN_JSON_BUDGET}: {low}")


@contextlib.contextmanager
def _route(names, **fakes):
    saved = {n: getattr(lr, n) for n in ("_route_order", *fakes)}
    saved_cloud, saved_local = dict(lr._cloud_down_until), lr._ollama_down_until
    lr._route_order = lambda *a, **k: list(names)
    for n, f in fakes.items():
        setattr(lr, n, f)
    lr._cloud_down_until.clear()
    lr._ollama_down_until = 0.0
    try:
        yield
    finally:
        for n, v in saved.items():
            setattr(lr, n, v)
        lr._cloud_down_until.clear()
        lr._cloud_down_until.update(saved_cloud)
        lr._ollama_down_until = saved_local


def _boom(*a, **k):
    raise RuntimeError("504 Deadline Exceeded")


def test_trip_breaker_false_leaves_the_shared_breakers_closed():
    msgs = [{"role": "user", "content": "x"}]
    with _route(["gemini"], _call_gemini=_boom), contextlib.redirect_stdout(io.StringIO()):
        lr.universal_llm_call(msgs, json_mode=True, max_tokens=1024, trip_breaker=False)
        check(not lr._cloud_breaker_open("gemini"), "trip_breaker=False: a 504 does not open the cloud breaker")
    with _route(["gemini"], _call_gemini=_boom), contextlib.redirect_stdout(io.StringIO()):
        lr.universal_llm_call(msgs, json_mode=True, max_tokens=1024)
        check(lr._cloud_breaker_open("gemini"), "the default still opens it - interactive callers unchanged")
    with _route(["ollama"], _call_ollama=_boom), contextlib.redirect_stdout(io.StringIO()):
        lr.universal_llm_call(msgs, max_tokens=1024, trip_breaker=False)
        check(not lr._ollama_breaker_open(), "trip_breaker=False: the local breaker stays closed too")
    with _route(["ollama"], _call_ollama=_boom), contextlib.redirect_stdout(io.StringIO()):
        lr.universal_llm_call(msgs, max_tokens=1024)
        check(lr._ollama_breaker_open(), "the default still opens the local breaker")

    calls = []

    def _ok(*a, **k):
        calls.append(1)
        return "fine"

    with _route(["gemini", "groq"], _call_gemini=_ok, _call_groq=_ok), \
            contextlib.redirect_stdout(io.StringIO()):
        lr._cloud_down_until["gemini"] = lr.time.monotonic() + 60
        out = lr.universal_llm_call(msgs, max_tokens=1024, trip_breaker=False)
        check(out == "fine" and len(calls) == 1, "an already-open breaker is still honoured (gemini skipped)")


def test_an_nvidia_failure_names_its_http_status():
    import requests
    resp = requests.Response()
    resp.status_code = 400

    def _http(*a, **k):
        raise requests.HTTPError("400 Client Error: Bad Request", response=resp)

    saved_models, saved_call = lr.NVIDIA_MODELS, lr._call_nvidia_model
    lr.NVIDIA_MODELS, lr._call_nvidia_model = ["nvidia/some-model"], _http
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            try:
                lr._call_nvidia([], 0.0, 1024, False, True, 5.0)
            except Exception:
                pass
    finally:
        lr.NVIDIA_MODELS, lr._call_nvidia_model = saved_models, saved_call
    line = buf.getvalue()
    check("nvidia/some-model" in line and "HTTPError 400" in line,
          f"the NVIDIA failure line carries the HTTP status ({line.strip()!r})")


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
