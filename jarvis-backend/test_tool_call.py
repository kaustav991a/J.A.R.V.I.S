"""Harness for the agentic core's phase-1 plumbing: modules/tool_calls.py
(normalisation) and llm_router.universal_tool_call (routing).

Fake HTTP, fake Groq client, no keys, no network. What this is really guarding:
a tool turn must never come back ambiguous. A provider that answers with nothing
usable has to look like a FAILURE, because an empty success is exactly what gets
narrated as "Done, Sir" while nothing happened.
"""

import json
import os
import sys
import types

from modules import tool_calls as tc

# llm_router imports the Groq SDK via groq_key_manager at module scope; that is
# already the case for test_llm_failover, so importing here is safe and offline.
from modules import llm_router as lr


TOOLS = [{
    "type": "function",
    "function": {
        "name": "open_app",
        "description": "Launch an application",
        "parameters": {"type": "object", "properties": {"name": {"type": "string"}},
                       "required": ["name"]},
    },
}]


def _msg(content=None, tool_calls=None):
    return {"content": content, "tool_calls": tool_calls}


def _resp(message, model="m", finish="tool_calls"):
    return {"model": model, "choices": [{"message": message, "finish_reason": finish}]}


def _call(name="open_app", args='{"name": "chrome"}', cid="call_1"):
    return {"id": cid, "type": "function", "function": {"name": name, "arguments": args}}


# ---- normalisation ------------------------------------------------------- #

def test_tool_call_arguments_decoded_from_json_string():
    turn = tc.normalise_openai_response(_resp(_msg(None, [_call()])), provider="groq")
    assert turn.ok and turn.wants_tools
    call = turn.tool_calls[0]
    assert call.name == "open_app"
    assert call.arguments == {"name": "chrome"}
    assert call.ok and call.arguments_error is None


def test_arguments_may_arrive_as_a_dict():
    args, err = tc.parse_arguments({"name": "chrome"})
    assert args == {"name": "chrome"} and err is None


def test_fenced_json_arguments_are_recovered():
    """Weak free models wrap JSON in a markdown fence even inside a tool call."""
    args, err = tc.parse_arguments('```json\n{"name": "chrome"}\n```')
    assert err is None and args == {"name": "chrome"}


def test_broken_arguments_are_flagged_not_swallowed():
    """A truncated argument blob must NOT read as 'called with no arguments' —
    that would run the tool with defaults the user never asked for."""
    turn = tc.normalise_openai_response(_resp(_msg(None, [_call(args='{"name": "chr')])))
    call = turn.tool_calls[0]
    assert call.ok is False
    assert "invalid JSON" in call.arguments_error
    assert call.raw_arguments == '{"name": "chr'      # kept for the repair prompt
    assert call.arguments == {}


def test_non_object_arguments_are_rejected():
    for raw in ('["chrome"]', '"chrome"', "42"):
        args, err = tc.parse_arguments(raw)
        assert err and args == {}, raw


def test_json_null_means_no_arguments():
    """Caught by a LIVE Groq call, not by this harness: for a zero-argument tool
    llama-3.3-70b-versatile sends arguments="null". Treating that as malformed
    burned the loop's one repair attempt on every system_status/read_screen."""
    args, err = tc.parse_arguments("null")
    assert args == {} and err is None
    turn = tc.normalise_openai_response(
        _resp(_msg(None, [_call(name="system_status", args="null")])), provider="groq")
    assert turn.ok and turn.tool_calls[0].ok, turn.tool_calls[0].arguments_error
    assert turn.tool_calls[0].arguments == {}


def test_empty_arguments_are_fine():
    args, err = tc.parse_arguments("")
    assert args == {} and err is None


def test_unnamed_tool_call_is_an_error():
    turn = tc.normalise_openai_response(_resp(_msg(None, [_call(name="")])))
    assert turn.tool_calls[0].ok is False


def test_text_only_turn_is_a_success_with_no_calls():
    turn = tc.normalise_openai_response(_resp(_msg("All done, Sir."), finish="stop"))
    assert turn.ok and not turn.wants_tools
    assert turn.text == "All done, Sir." and turn.finish_reason == "stop"


def test_multiple_tool_calls_keep_their_ids():
    turn = tc.normalise_openai_response(_resp(_msg(None, [
        _call(cid="a", args='{"name": "chrome"}'),
        _call(cid="b", args='{"name": "code"}'),
    ])))
    assert [c.id for c in turn.tool_calls] == ["a", "b"]


def test_empty_assistant_turn_is_a_failure():
    """No text AND no tool call is the empty-200 bug in a new costume."""
    turn = tc.normalise_openai_response(_resp(_msg(None, [])), provider="groq")
    assert turn.ok is False and "empty" in turn.error
    assert turn.provider == "groq"


def test_provider_error_body_is_a_failure():
    turn = tc.normalise_openai_response({"error": {"message": "rate limited"}})
    assert turn.ok is False and "rate limited" in turn.error


def test_no_choices_is_a_failure():
    assert tc.normalise_openai_response({"choices": []}).ok is False
    assert tc.normalise_openai_response(None).ok is False


def test_sdk_objects_normalise_like_dicts():
    """Groq's SDK returns attribute objects, not dicts — same result required."""
    obj = types.SimpleNamespace(
        model="groq-model",
        choices=[types.SimpleNamespace(
            finish_reason="tool_calls",
            message=types.SimpleNamespace(content=None, tool_calls=[
                types.SimpleNamespace(id="x1", function=types.SimpleNamespace(
                    name="open_app", arguments='{"name": "chrome"}'))]))])
    turn = tc.normalise_openai_response(obj, provider="groq")
    assert turn.ok and turn.tool_calls[0].arguments == {"name": "chrome"}
    assert turn.model == "groq-model"


# ---- message round-trip -------------------------------------------------- #

def test_assistant_message_preserves_call_ids():
    """A provider rejects a tool result whose id it never issued, so the ids the
    loop echoes back must be the ones that came in."""
    turn = tc.normalise_openai_response(_resp(_msg("thinking", [_call(cid="zz")])))
    msg = tc.assistant_message(turn)
    assert msg["role"] == "assistant" and msg["content"] == "thinking"
    assert msg["tool_calls"][0]["id"] == "zz"
    assert json.loads(msg["tool_calls"][0]["function"]["arguments"]) == {"name": "chrome"}


def test_tool_result_message_shape():
    turn = tc.normalise_openai_response(_resp(_msg(None, [_call(cid="q")])))
    m = tc.tool_result_message(turn.tool_calls[0], {"launched": True})
    assert m == {"role": "tool", "tool_call_id": "q", "content": '{"launched": true}'}
    assert tc.tool_result_message("raw-id", "plain")["content"] == "plain"


# ---- tool-definition validation ------------------------------------------ #

# ---- dialect adapter ----------------------------------------------------- #
# The registry is authored in Anthropic's shape so a paid Anthropic key later is
# a routing change, not a registry rewrite; the wire wants OpenAI's shape today.

ANTHROPIC_TOOL = {
    "name": "open_app",
    "description": "Launch an application",
    "input_schema": {"type": "object",
                     "properties": {"name": {"type": "string"}},
                     "required": ["name"]},
}


def test_anthropic_tools_are_translated_for_the_wire():
    out = tc.to_openai_tools([ANTHROPIC_TOOL])
    assert out == [{
        "type": "function",
        "function": {
            "name": "open_app",
            "description": "Launch an application",
            "parameters": ANTHROPIC_TOOL["input_schema"],
        },
    }]


def test_openai_tools_pass_through_untouched():
    assert tc.to_openai_tools(TOOLS) == TOOLS
    mixed = tc.to_openai_tools([ANTHROPIC_TOOL] + TOOLS)
    assert len(mixed) == 2 and all(t["type"] == "function" for t in mixed)


def test_dialect_detection():
    assert tc.is_anthropic_tool(ANTHROPIC_TOOL) is True
    assert tc.is_anthropic_tool(TOOLS[0]) is False
    assert tc.is_anthropic_tool("nope") is False


def test_missing_input_schema_becomes_an_empty_object_schema():
    """A no-argument tool must still present a valid object schema, or providers
    reject the whole request."""
    out = tc.to_openai_tools([{"name": "system_status", "description": "d"}])
    # No input_schema at all is NOT the Anthropic dialect, so it passes through
    # untouched and validation catches it — better than silently inventing one.
    assert out[0] == {"name": "system_status", "description": "d"}
    out2 = tc.to_openai_tools([{"name": "x", "input_schema": None}])
    assert out2[0]["function"]["parameters"] == {"type": "object", "properties": {}}


def test_validation_accepts_the_anthropic_dialect():
    assert tc.validate_tool_defs([ANTHROPIC_TOOL]) == []
    bad = dict(ANTHROPIC_TOOL, name="")
    assert tc.validate_tool_defs([bad])


def test_router_translates_before_sending():
    """End of the chain: an Anthropic-shaped registry must reach the provider as
    OpenAI-shaped JSON."""
    sent = {}

    def fake_provider(messages, tools, *a, **k):
        sent["tools"] = tools
        return tc.normalise_openai_response(_resp(_msg("ok")), provider="groq")

    orig = lr._tool_call_groq
    lr._tool_call_groq = fake_provider
    try:
        turn = lr.universal_tool_call([{"role": "user", "content": "x"}],
                                      [ANTHROPIC_TOOL], provider="groq")
    finally:
        lr._tool_call_groq = orig
    assert turn.ok
    assert sent["tools"][0]["type"] == "function"
    assert sent["tools"][0]["function"]["parameters"]["required"] == ["name"]
    assert "input_schema" not in sent["tools"][0]


def test_validate_tool_defs_accepts_a_good_registry():
    assert tc.validate_tool_defs(TOOLS) == []


def test_validate_tool_defs_catches_the_usual_breakage():
    assert tc.validate_tool_defs([]) and tc.validate_tool_defs("nope")
    assert tc.validate_tool_defs([{"type": "function"}])                      # no fn
    assert tc.validate_tool_defs([{"type": "tool", "function": {"name": "a"}}])
    assert tc.validate_tool_defs([{"type": "function", "function": {}}])      # no name
    dup = TOOLS + TOOLS
    assert any("duplicate" in p for p in tc.validate_tool_defs(dup))


# ---- routing ------------------------------------------------------------- #

class _EnvGuard:
    """Set env for one test and always put it back (module globals are sticky)."""

    def __init__(self, **kw):
        self.kw = kw
        self.old = {}

    def __enter__(self):
        for k, v in self.kw.items():
            self.old[k] = os.environ.get(k)
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        return self

    def __exit__(self, *a):
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def test_route_order_is_tool_capable_only():
    """Ollama must never appear: a hallucinated tool call is worse than slow.

    NVIDIA NIM joined the list on 2026-08-29 and these two assertions caught it,
    which is them working. Its key is cleared here alongside the others so this
    test still measures ORDER rather than whatever happens to be in `.env`.
    """
    with _EnvGuard(GEMINI_API_KEYS="k1", GEMINI_API_KEY="", OPENROUTER_API_KEY="k2",
                   NVIDIA_API_KEY=""):
        assert lr._tool_route_order() == ["groq", "gemini", "openrouter"]
    with _EnvGuard(GEMINI_API_KEYS="k1", GEMINI_API_KEY="", OPENROUTER_API_KEY="k2",
                   NVIDIA_API_KEY="k3"):
        # appended, never inserted: the three measured legs keep their places
        assert lr._tool_route_order() == ["groq", "gemini", "openrouter", "nvidia"]
    assert "ollama" not in lr._tool_route_order()


def test_route_order_drops_unconfigured_providers():
    with _EnvGuard(GEMINI_API_KEYS="", GEMINI_API_KEY="", OPENROUTER_API_KEY="",
                   NVIDIA_API_KEY=""):
        assert lr._tool_route_order() == ["groq"]


def test_invalid_tools_fail_before_any_provider_is_touched():
    called = []
    orig = lr._tool_call_groq
    lr._tool_call_groq = lambda *a, **k: called.append(1)
    try:
        turn = lr.universal_tool_call([{"role": "user", "content": "hi"}], tools=[])
    finally:
        lr._tool_call_groq = orig
    assert turn.ok is False and "invalid tool definitions" in turn.error
    assert called == [], "a malformed registry must not reach the network"


def test_cascade_escalates_past_a_dead_provider():
    orig_g, orig_o = lr._tool_call_groq, lr._tool_call_openrouter
    seen = []

    def dead(*a, **k):
        seen.append("groq")
        raise RuntimeError("429 rate limited")

    def good(*a, **k):
        seen.append("openrouter")
        return tc.normalise_openai_response(_resp(_msg(None, [_call()])),
                                            provider="openrouter")

    lr._tool_call_groq, lr._tool_call_openrouter = dead, good
    try:
        with _EnvGuard(GEMINI_API_KEYS="", GEMINI_API_KEY="", OPENROUTER_API_KEY="k"):
            turn = lr.universal_tool_call([{"role": "user", "content": "open chrome"}],
                                          TOOLS)
    finally:
        lr._tool_call_groq, lr._tool_call_openrouter = orig_g, orig_o
    assert seen == ["groq", "openrouter"]
    assert turn.ok and turn.provider == "openrouter"


def test_an_empty_turn_also_escalates():
    """Not just exceptions: a provider that answers with nothing usable is a
    failure worth trying the next provider for."""
    orig_g, orig_o = lr._tool_call_groq, lr._tool_call_openrouter
    lr._tool_call_groq = lambda *a, **k: tc.ToolTurn.failed("empty", "groq")
    lr._tool_call_openrouter = lambda *a, **k: tc.normalise_openai_response(
        _resp(_msg("done")), provider="openrouter")
    try:
        with _EnvGuard(GEMINI_API_KEYS="", GEMINI_API_KEY="", OPENROUTER_API_KEY="k"):
            turn = lr.universal_tool_call([{"role": "user", "content": "x"}], TOOLS)
    finally:
        lr._tool_call_groq, lr._tool_call_openrouter = orig_g, orig_o
    assert turn.ok and turn.provider == "openrouter"


def test_all_providers_down_fails_honestly():
    orig = lr._tool_call_groq
    lr._tool_call_groq = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
    try:
        # NVIDIA cleared too: "all providers down" has to mean ALL of them, or
        # this test quietly measures a cascade that still had a leg left
        with _EnvGuard(GEMINI_API_KEYS="", GEMINI_API_KEY="", OPENROUTER_API_KEY="",
                       NVIDIA_API_KEY=""):
            turn = lr.universal_tool_call([{"role": "user", "content": "x"}], TOOLS)
    finally:
        lr._tool_call_groq = orig
    assert turn.ok is False
    assert "boom" in turn.error and not turn.tool_calls


def test_pinned_provider_skips_the_cascade():
    orig_g, orig_o = lr._tool_call_groq, lr._tool_call_openrouter
    lr._tool_call_groq = lambda *a, **k: (_ for _ in ()).throw(AssertionError("groq used"))
    lr._tool_call_openrouter = lambda *a, **k: tc.normalise_openai_response(
        _resp(_msg("ok")), provider="openrouter")
    try:
        turn = lr.universal_tool_call([{"role": "user", "content": "x"}], TOOLS,
                                      provider="openrouter")
    finally:
        lr._tool_call_groq, lr._tool_call_openrouter = orig_g, orig_o
    assert turn.ok and turn.provider == "openrouter"


def test_http_provider_posts_openai_shaped_tools():
    """Fake `requests` — assert what actually goes on the wire."""
    sent = {}

    class _Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return _resp(_msg(None, [_call()]), model="free-model")

    def fake_post(url, json=None, headers=None, timeout=None):
        sent.update(url=url, payload=json, headers=headers, timeout=timeout)
        return _Resp()

    orig = lr.requests.post
    lr.requests.post = fake_post
    try:
        turn = lr._openai_tool_http("https://x/y", "KEY", "free-model",
                                    [{"role": "user", "content": "open chrome"}],
                                    TOOLS, "auto", 0.2, 512, 30, "openrouter")
    finally:
        lr.requests.post = orig
    assert sent["payload"]["tools"] == TOOLS
    assert sent["payload"]["tool_choice"] == "auto"
    assert sent["payload"]["stream"] is False
    assert sent["headers"]["Authorization"] == "Bearer KEY"
    assert turn.ok and turn.provider == "openrouter" and turn.model == "free-model"


def test_openrouter_walks_its_tool_model_list():
    attempts = []

    def fake_http(url, key, model, *a, **k):
        attempts.append(model)
        if len(attempts) < 2:
            raise RuntimeError("model refuses tools")
        return tc.normalise_openai_response(_resp(_msg("ok"), model=model),
                                            provider="openrouter", model=model)

    orig = lr._openai_tool_http
    lr._openai_tool_http = fake_http
    try:
        with _EnvGuard(OPENROUTER_API_KEY="k"):
            turn = lr._tool_call_openrouter([{"role": "user", "content": "x"}],
                                            TOOLS, "auto", 0.2, 512, 30)
    finally:
        lr._openai_tool_http = orig
    assert len(attempts) == 2 and attempts[0] != attempts[1]
    assert turn.ok


def test_gemini_rotates_keys_on_failure():
    used = []

    def fake_http(url, key, model, *a, **k):
        used.append(key)
        if key == "bad":
            raise RuntimeError("quota exhausted")
        return tc.normalise_openai_response(_resp(_msg("ok")), provider="gemini")

    orig = lr._openai_tool_http
    lr._openai_tool_http = fake_http
    try:
        with _EnvGuard(GEMINI_API_KEYS="bad,good", GEMINI_API_KEY=""):
            turn = lr._tool_call_gemini([{"role": "user", "content": "x"}],
                                        TOOLS, "auto", 0.2, 512, 30)
    finally:
        lr._openai_tool_http = orig
    assert used == ["bad", "good"] and turn.ok


def test_groq_tool_model_is_configured_and_alive():
    """Both Groq legs must be set, and neither may be a decommissioned id.

    This asserted `GROQ_TOOL_MODEL != GROQ_MODEL` until live-gate session 4. The
    reason was sound: a cheap chat leg and a strong tool leg on separate ids mean
    a rate limit on one does not close the other, and the 8B instant chat model
    could not hold a tool loop anyway.

    What changed is the catalogue, not the reasoning. Groq decommissioned
    `llama-3.1-8b-instant`, and measured against the desk's real payload (9-14
    messages, ~16-19k chars, streamed) there is no second viable id left on this
    account: `gpt-oss-20b` answered one turn with ZERO characters and answered
    the live desk with `400 tool_use_failed`; `compound`/`compound-mini` route
    internally and hit other models' rate limits; `qwen/qwen3.6-27b` streams
    3,271 characters of `<think>` monologue inside content. Only
    `openai/gpt-oss-120b` survives, and it is already the tool model.

    So the two legs now share one id and therefore one daily bucket. The cost is
    real and is recorded in modules/groq_key_manager.py. What is still worth
    pinning is what a dead or empty id would break, so that is what this asserts.
    Split them again the day a small plain instruct model returns.
    """
    assert lr.GROQ_MODEL, "GROQ_MODEL must not be empty"
    sent = {}

    def fake_rotation(fn):
        class _C:
            class chat:
                class completions:
                    @staticmethod
                    def create(**kw):
                        sent.update(kw)
                        return _resp(_msg(None, [_call()]))
        return fn(_C)

    orig = lr.run_with_key_rotation
    lr.run_with_key_rotation = fake_rotation
    try:
        turn = lr._tool_call_groq([{"role": "user", "content": "x"}], TOOLS,
                                  "auto", 0.2, 512, 30)
    finally:
        lr.run_with_key_rotation = orig
    assert sent["model"] == lr.GROQ_TOOL_MODEL
    assert sent["tools"] == TOOLS and sent["tool_choice"] == "auto"
    assert turn.ok and turn.provider == "groq"


# ---- 2026-12-19: nullable optionals for strict providers, 4xx bodies ------ #
# The git-03 dry run died on Groq with "`/repo_path`: expected string, but got
# null" - the model filled an OPTIONAL parameter with null and Groq refused the
# turn server-side. Then four Gemini 400s left no reason at all.

NULLABLE_TOOL = {
    "name": "probe",
    "description": "d",
    "input_schema": {
        "type": "object",
        "properties": {
            "must": {"type": "string"},
            "text": {"type": "string"},
            "count": {"type": "integer"},
            "ratio": {"type": "number"},
            "flag": {"type": "boolean"},
            "mode": {"type": "string", "enum": ["a", "b"]},
            "tags": {"type": "array", "items": {"type": "string"}},
            "opts": {"type": "object", "required": ["k"],
                     "properties": {"k": {"type": "string"}, "v": {"type": "string"}}},
        },
        "required": ["must"],
    },
}


def _params(tools):
    return tools[0]["function"]["parameters"]


def test_strict_providers_get_nullable_optional_scalars():
    for provider in ("groq", "openrouter", "nvidia"):
        p = _params(tc.to_openai_tools([NULLABLE_TOOL], provider=provider))["properties"]
        assert p["must"]["type"] == "string", provider             # required: never null
        assert p["text"]["type"] == ["string", "null"], provider
        assert p["count"]["type"] == ["integer", "null"], provider
        assert p["ratio"]["type"] == ["number", "null"], provider
        assert p["flag"]["type"] == ["boolean", "null"], provider
        assert p["mode"]["type"] == ["string", "null"], provider
        assert p["mode"]["enum"] == ["a", "b", None], provider     # enum admits the null too
        assert p["tags"]["type"] == "array", provider               # non-scalars untouched
        assert p["opts"]["type"] == "object", provider
        assert p["opts"]["properties"]["k"]["type"] == "string"     # nested required
        assert p["opts"]["properties"]["v"]["type"] == ["string", "null"]


def test_gemini_and_no_provider_stay_plain():
    for provider in ("gemini", None):
        p = _params(tc.to_openai_tools([NULLABLE_TOOL], provider=provider))
        assert p == NULLABLE_TOOL["input_schema"], provider


def test_widening_never_mutates_the_registry_schema():
    import copy
    before = copy.deepcopy(NULLABLE_TOOL)
    openai_before = copy.deepcopy(TOOLS)
    for provider in ("groq", "openrouter", "nvidia", "gemini"):
        tc.to_openai_tools([NULLABLE_TOOL] + TOOLS, provider=provider)
    assert NULLABLE_TOOL == before
    assert TOOLS == openai_before


def test_openai_dialect_entries_are_widened_as_a_copy():
    tool = {"type": "function", "function": {
        "name": "x", "parameters": {"type": "object",
                                    "properties": {"a": {"type": "string"}}, "required": []}}}
    out = tc.to_openai_tools([tool], provider="groq")
    assert out[0]["function"]["parameters"]["properties"]["a"]["type"] == ["string", "null"]
    assert tool["function"]["parameters"]["properties"]["a"]["type"] == "string"


def test_null_arguments_are_dropped_but_falsy_values_kept():
    raw = '{"a": null, "b": "", "c": 0, "d": false, "e": "x", "f": []}'
    args, err = tc.parse_arguments(raw)
    assert err is None
    assert args == {"b": "", "c": 0, "d": False, "e": "x", "f": []}, args
    args2, _ = tc.parse_arguments({"a": None, "c": 0, "d": False})
    assert args2 == {"c": 0, "d": False}, args2
    turn = tc.normalise_openai_response(
        _resp(_msg(None, [_call(name="github_status", args='{"repo_path": null}')])))
    assert turn.tool_calls[0].arguments == {} and turn.tool_calls[0].ok


def test_router_shapes_the_schema_per_provider():
    import copy
    seen = {}

    def fake(name):
        def _p(messages, tools, *a, **k):
            seen[name] = tools
            return tc.normalise_openai_response(_resp(_msg("ok")), provider=name)
        return _p

    before = copy.deepcopy(NULLABLE_TOOL)
    orig_g, orig_m = lr._tool_call_groq, lr._tool_call_gemini
    lr._tool_call_groq, lr._tool_call_gemini = fake("groq"), fake("gemini")
    try:
        lr.universal_tool_call([{"role": "user", "content": "x"}], [NULLABLE_TOOL],
                               provider="groq")
        lr.universal_tool_call([{"role": "user", "content": "x"}], [NULLABLE_TOOL],
                               provider="gemini")
    finally:
        lr._tool_call_groq, lr._tool_call_gemini = orig_g, orig_m
    assert _params(seen["groq"])["properties"]["text"]["type"] == ["string", "null"]
    assert _params(seen["gemini"])["properties"]["text"]["type"] == "string"
    assert NULLABLE_TOOL == before


class _ErrResp:
    def __init__(self, status, text):
        self.status_code, self.text = status, text

    def raise_for_status(self):
        if self.status_code >= 400:
            raise lr.requests.HTTPError(f"{self.status_code} Client Error")

    def json(self):
        return _resp(_msg("ok"))


def _post_capturing(resp):
    import contextlib
    import io
    buf = io.StringIO()
    orig = lr.requests.post
    lr.requests.post = lambda *a, **k: resp
    raised = None
    try:
        with contextlib.redirect_stdout(buf):
            try:
                lr._openai_tool_http("https://x/y", "SECRET-KEY-123", "m",
                                     [{"role": "user", "content": "x"}], TOOLS,
                                     "auto", 0.2, 64, 5, "gemini")
            except Exception as e:  # noqa: BLE001
                raised = e
    finally:
        lr.requests.post = orig
    return buf.getvalue(), raised


def test_a_refused_request_logs_its_status_and_body():
    body = ('{"error": {"code": 400, "message": "Invalid JSON payload received. '
            'Unknown name \\"type\\" key=SECRET-KEY-123"}}' + " pad" * 200)
    out, raised = _post_capturing(_ErrResp(400, body))
    assert raised is not None                          # still raises, as before
    line = next((ln for ln in out.splitlines() if "status=400" in ln), "")
    assert line, out
    assert "Invalid JSON payload" in line and "provider=gemini" in line
    assert "SECRET-KEY-123" not in out                 # the key is scrubbed
    logged = line.split("body=", 1)[1]
    assert len(logged) <= lr.HTTP_ERROR_BODY_MAX, len(logged)


def test_a_good_response_logs_nothing():
    out, raised = _post_capturing(_ErrResp(200, "fine"))
    assert raised is None and "status=" not in out, out


# ── Gemini thought signatures (git-03 dry run, 2026-12-19) ────────────────────
# Every Gemini tool request after a tool call failed 400 "Function call is
# missing a thought_signature in functionCall parts", on all four keys.

_SIG = {"google": {"thought_signature": "SIG-abc"}}


def _signed_response():
    call = _call()
    call["extra_content"] = _SIG
    return _resp(_msg(None, [call]))


def _history(*calls):
    return [{"role": "user", "content": "commit"},
            {"role": "assistant", "content": "", "tool_calls": list(calls)},
            {"role": "tool", "tool_call_id": "call_1", "content": "ok"}]


def _tc(cid, **extra):
    d = {"id": cid, "type": "function",
         "function": {"name": "open_app", "arguments": "{}"}}
    d.update(extra)
    return d


def test_a_gemini_signature_survives_the_round_trip():
    turn = tc.normalise_openai_response(_signed_response(), provider="gemini")
    assert turn.tool_calls[0].extra == _SIG, turn.tool_calls[0]
    sdk_call = types.SimpleNamespace(
        id="c9", extra_content=_SIG,
        function=types.SimpleNamespace(name="open_app", arguments="{}"))
    sdk = tc.normalise_openai_message(types.SimpleNamespace(content=None, tool_calls=[sdk_call]),
                                      provider="gemini")
    assert sdk.tool_calls[0].extra == _SIG, "an SDK object carries it too"
    plain = tc.normalise_openai_response(_resp(_msg(None, [_call()])), provider="groq")
    assert plain.tool_calls[0].extra is None, "no extra_content -> None, never {}"
    am = tc.assistant_message(turn)
    assert am["tool_calls"][0]["_extra_content"] == _SIG
    assert "extra_content" not in am["tool_calls"][0], "stored privately, not on the wire"
    out = lr._outbound_messages([{"role": "user", "content": "x"}, am], "gemini")
    sent = out[1]["tool_calls"][0]
    assert sent["extra_content"] == _SIG and "_extra_content" not in sent, sent


def test_an_unsigned_turn_gets_the_placeholder_on_its_first_call_for_gemini_only():
    hist = _history(_tc("a"), _tc("b"))
    out = lr._outbound_messages(hist, "gemini")
    first, second = out[1]["tool_calls"]
    assert first["extra_content"] == {"google": {"thought_signature":
                                                 "skip_thought_signature_validator"}}, first
    assert "extra_content" not in second, "only the first call of the turn is signed"
    # unrelated keys already on the first call survive the injection
    hist2 = _history(_tc("a", _extra_content={"other": {"x": 1}}))
    first2 = lr._outbound_messages(hist2, "gemini")[1]["tool_calls"][0]
    assert first2["extra_content"]["other"] == {"x": 1}
    assert first2["extra_content"]["google"]["thought_signature"] == "skip_thought_signature_validator"
    # a turn already signed on ANY call is left alone
    hist3 = _history(_tc("a"), _tc("b", _extra_content=_SIG))
    a3, b3 = lr._outbound_messages(hist3, "gemini")[1]["tool_calls"]
    assert "extra_content" not in a3 and b3["extra_content"] == _SIG


def test_other_providers_never_see_extra_content():
    hist = _history(_tc("a", _extra_content=_SIG), _tc("b", extra_content=_SIG))
    for provider in ("groq", "openrouter", "nvidia", None):
        out = lr._outbound_messages(hist, provider)
        blob = json.dumps(out)
        assert "extra_content" not in blob, (provider, blob)


def test_the_callers_messages_are_never_changed():
    hist = _history(_tc("a", _extra_content=_SIG), _tc("b"))
    before = json.dumps(hist, sort_keys=True)
    for provider in ("gemini", "groq", "openrouter", "nvidia"):
        lr._outbound_messages(hist, provider)
    assert json.dumps(hist, sort_keys=True) == before

    seen = {}
    orig_g, orig_m = lr._tool_call_groq, lr._tool_call_gemini

    def groq(messages, *a, **k):
        seen["groq"] = json.dumps(messages)
        raise RuntimeError("down")

    def gem(messages, *a, **k):
        seen["gemini"] = messages
        return tc.normalise_openai_response(_resp(_msg("ok")), provider="gemini")

    lr._tool_call_groq, lr._tool_call_gemini = groq, gem
    try:
        with _EnvGuard(GEMINI_API_KEYS="k", GEMINI_API_KEY=""):
            turn = lr.universal_tool_call(hist, TOOLS)
    finally:
        lr._tool_call_groq, lr._tool_call_gemini = orig_g, orig_m
    assert turn.ok and "extra_content" not in seen["groq"], "the Groq leg gets a clean copy"
    assert seen["gemini"][1]["tool_calls"][0]["extra_content"] == _SIG, "Gemini gets it back"
    assert json.dumps(hist, sort_keys=True) == before, "universal_tool_call leaves history alone"


class _HttpResp:
    def __init__(self, status, text):
        self.status_code, self.text = status, text

    def raise_for_status(self):
        if self.status_code >= 400:
            raise lr.requests.HTTPError(f"{self.status_code} Client Error", response=self)

    def json(self):
        return _resp(_msg("ok"))


def _gemini_with_posts(responses):
    posts = []

    def fake_post(url, json=None, headers=None, timeout=None):
        posts.append(headers["Authorization"])
        return responses[min(len(posts) - 1, len(responses) - 1)]

    orig = lr.requests.post
    lr.requests.post = fake_post
    raised = turn = None
    try:
        with _EnvGuard(GEMINI_API_KEYS="k1,k2,k3", GEMINI_API_KEY=""):
            try:
                turn = lr._tool_call_gemini([{"role": "user", "content": "x"}],
                                            TOOLS, "auto", 0.2, 64, 5)
            except Exception as e:  # noqa: BLE001
                raised = e
    finally:
        lr.requests.post = orig
    return posts, turn, raised


def test_a_gemini_format_400_is_not_retried_on_every_key():
    body = ('[{"error": {"code": 400, "message": "Function call is missing a '
            'thought_signature in functionCall parts.", "status": "INVALID_ARGUMENT"}}]')
    posts, turn, raised = _gemini_with_posts([_HttpResp(400, body)])
    assert len(posts) == 1, f"one request, not one per key ({len(posts)})"
    assert raised is not None, "and it fails, so the cascade moves on"


def test_a_gemini_invalid_key_400_still_rotates():
    bad = ('[{"error": {"code": 400, "message": "API key not valid. Please pass a valid '
           'API key.", "status": "INVALID_ARGUMENT", "details": [{"reason": "API_KEY_INVALID"}]}}]')
    posts, turn, raised = _gemini_with_posts([_HttpResp(400, bad), _HttpResp(200, "")])
    assert posts == ["Bearer k1", "Bearer k2"], posts
    assert raised is None and turn.ok
    posts, turn, raised = _gemini_with_posts([_HttpResp(429, "quota"), _HttpResp(200, "")])
    assert len(posts) == 2 and turn.ok, "a 429 rotates as before"
    posts, turn, raised = _gemini_with_posts([_HttpResp(503, "down"), _HttpResp(200, "")])
    assert len(posts) == 2 and turn.ok, "a 5xx rotates as before"


# ── Groq off-shelf tool_use_failed (git-03 dry run, 2026-12-19) ───────────────
# Groq refused a call to a tool the model knew of but had not loaded, and the
# router escalated the WHOLE turn (Gemini 4 keys, then OpenRouter).

def _groq_400(message, code="tool_use_failed"):
    import groq
    import httpx
    body = {"error": {"message": message, "type": "invalid_request_error", "code": code}}
    req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    resp = httpx.Response(400, request=req, json=body)
    return groq.BadRequestError(f"Error code: 400 - {body}", response=resp, body=body)


def _off_shelf(tool):
    return _groq_400("Tool call validation failed: attempted to call tool "
                     f"'{tool}' which was not in request.tools")


class _FakeGroq:
    """Stands in for the Groq SDK client; each create() takes the next item."""

    def __init__(self, *outcomes):
        self.outcomes, self.calls = list(outcomes), 0
        self.chat = types.SimpleNamespace(
            completions=types.SimpleNamespace(create=self._create))

    def _create(self, **kw):
        self.calls += 1
        item = self.outcomes.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def _with_groq(client, fn):
    orig = lr.run_with_key_rotation
    lr.run_with_key_rotation = lambda call_fn: call_fn(client)
    try:
        return fn()
    finally:
        lr.run_with_key_rotation = orig


def _cascade(client):
    """universal_tool_call with a fake Groq and a Gemini spy behind it."""
    gemini_calls = []
    orig_m = lr._tool_call_gemini

    def gem(*a, **k):
        gemini_calls.append(1)
        return tc.normalise_openai_response(_resp(_msg("gemini answered")), provider="gemini")

    lr._tool_call_gemini = gem
    try:
        with _EnvGuard(GEMINI_API_KEYS="k", GEMINI_API_KEY="", OPENROUTER_API_KEY="",
                       NVIDIA_API_KEY=""):
            turn = _with_groq(client, lambda: lr.universal_tool_call(
                [{"role": "user", "content": "x"}], TOOLS))
    finally:
        lr._tool_call_gemini = orig_m
    return turn, gemini_calls


def test_a_groq_off_shelf_refusal_comes_back_as_a_repairable_call():
    client = _FakeGroq(_off_shelf("github_status"))
    turn, gemini_calls = _cascade(client)
    assert gemini_calls == [], "the turn must not escalate to Gemini"
    assert client.calls == 1, "one request, no retry"
    assert turn.ok and turn.provider == "groq", turn
    assert [c.name for c in turn.tool_calls] == ["github_status"], turn.tool_calls
    assert turn.tool_calls[0].arguments == {} and turn.tool_calls[0].ok
    assert turn.tool_calls[0].id.startswith("groq_rejected_")
    again, _ = _cascade(_FakeGroq(_off_shelf("github_status")))
    assert again.tool_calls[0].id != turn.tool_calls[0].id, "ids are unique per refusal"


def test_off_shelf_names_with_hyphens_and_colons_are_recovered():
    for name in ("github-status", "mcp:fs_read", "a.b/c"):
        turn = _with_groq(_FakeGroq(_off_shelf(name)), lambda: lr._tool_call_groq(
            [{"role": "user", "content": "x"}], TOOLS, "auto", 0.2, 64, 5))
        assert [c.name for c in turn.tool_calls] == [name], (name, turn.tool_calls)


def test_any_other_groq_400_still_escalates():
    for exc in (_groq_400("messages[1] is invalid", code="invalid_request_error"),
                _groq_400("Failed to call a function. Please adjust your prompt."),
                _groq_400("attempted to call tool 'x' which was not in request.tools",
                          code="something_else")):
        turn, gemini_calls = _cascade(_FakeGroq(exc))
        assert gemini_calls == [1], (str(exc), gemini_calls)
        assert turn.ok and turn.provider == "gemini"


if __name__ == "__main__":
    import traceback

    tests = [(n, f) for n, f in sorted(globals().items())
             if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"PASS  {name}")
        except Exception:
            failed += 1
            print(f"FAIL  {name}")
            traceback.print_exc()
    print(f"\n{len(tests) - failed}/{len(tests)} passed.")
    sys.exit(1 if failed else 0)
