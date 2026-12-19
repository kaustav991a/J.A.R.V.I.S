"""tool_calls.py — provider-agnostic shape for a tool-calling turn.

Agentic core, phase 1 (roadmap §5 Tier C #12). The loop that will sit on top of
this (`modules/agent_core.py`, phase 2) must not care whether a turn came from
Groq, Gemini or OpenRouter, and must never be handed something ambiguous. So
every provider response is squeezed through `normalise_openai_message()` into one
`ToolTurn`, and every failure is an explicit `ok=False` rather than an empty
success — the same lesson as the ollama empty-200 fix: a silent nothing gets
narrated as "Done, Sir".

Deliberately dependency-free (json + dataclasses) so the whole normalisation
layer is harnessable with fake payloads, and so `agent_core` can import it
without dragging in `requests` or the Groq SDK.

All three tool-capable providers speak the OpenAI function-calling shape:
  * Groq — natively, through its SDK.
  * OpenRouter — natively, it IS an OpenAI-compatible gateway.
  * Gemini — through Google's OpenAI-compatibility endpoint, which is why we use
    that instead of translating to/from `FunctionDeclaration`.
Ollama is excluded from tool turns entirely (CPU-box tool-calling is slow and
unreliable, and a wrong tool call is worse than a slow answer).
"""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field
from typing import Any

# Providers that can be asked for tools, in preference order. Groq first for
# latency, Gemini next (separate quota), OpenRouter as the aggregator tail.
# NVIDIA NIM appended, not inserted: it enters behind every leg that has been
# measured, so a machine without NVIDIA_API_KEY set behaves exactly as before.
TOOL_PROVIDERS = ("groq", "gemini", "openrouter", "nvidia")


@dataclass
class ToolCall:
    """One requested tool invocation, arguments already decoded where possible."""

    id: str
    name: str
    arguments: dict = field(default_factory=dict)
    #: Set when the model emitted arguments we could not decode. The caller gets
    #: the raw string so it can attempt its ONE repair prompt instead of
    #: guessing — never silently treated as "no arguments".
    arguments_error: str | None = None
    raw_arguments: str | None = None
    #: The provider's `extra_content` for this call, kept verbatim. Gemini puts
    #: its `google.thought_signature` here and refuses the NEXT request (400
    #: "missing a thought_signature in functionCall parts") unless it is sent
    #: back. Only llm_router decides which provider ever sees it.
    extra: dict | None = None

    @property
    def ok(self) -> bool:
        return self.arguments_error is None


@dataclass
class ToolTurn:
    """One assistant turn: some text, some tool calls, or an honest failure."""

    ok: bool = True
    text: str | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)
    provider: str | None = None
    model: str | None = None
    finish_reason: str | None = None
    error: str | None = None

    @property
    def wants_tools(self) -> bool:
        return bool(self.tool_calls)

    @staticmethod
    def failed(reason: str, provider: str | None = None) -> "ToolTurn":
        """Explicit failure — `ok=False`, no text, no calls. Never mistakable for
        a successful turn in which the model simply chose not to call anything."""
        return ToolTurn(ok=False, error=reason, provider=provider)


def parse_arguments(raw: Any) -> tuple[dict, str | None]:
    """Decode a tool call's arguments. Returns `(args, error)`.

    OpenAI-shaped providers send arguments as a JSON *string*; some models send a
    dict, and weaker free models sometimes send truncated or fenced JSON. Only a
    dict is a valid argument object — a bare list or scalar is a model error, not
    something to coerce, because coercing invents a parameter name.
    """
    if raw is None or raw == "":
        return {}, None
    if isinstance(raw, dict):
        return _drop_nulls(dict(raw)), None
    if not isinstance(raw, str):
        return {}, f"arguments must be an object, got {type(raw).__name__}"
    text = raw.strip()
    # Small models like to wrap JSON in a markdown fence even inside a tool call.
    if text.startswith("```"):
        text = text.strip("`")
        if text[:4].lower() == "json":
            text = text[4:]
        text = text.strip()
    try:
        parsed = json.loads(text)
    except Exception as e:  # noqa: BLE001
        return {}, f"invalid JSON arguments: {e}"
    if parsed is None:
        # Groq sends the literal `null` for a zero-argument tool (verified live
        # 2026-07-26 against llama-3.3-70b-versatile). That is an unambiguous
        # "no arguments", not a malformed call — flagging it would burn the
        # loop's single repair attempt on every system_status/read_screen call.
        return {}, None
    if not isinstance(parsed, dict):
        return {}, f"arguments must be an object, got {type(parsed).__name__}"
    return _drop_nulls(parsed), None


def _drop_nulls(args: dict) -> dict:
    """An argument sent as `null` is an argument NOT sent.

    Strict providers get optional parameters as `[T, "null"]` (see
    `to_openai_tools`), and models do fill them with null ("repo_path": null,
    2026-12-19 git-03 dry run). Dropping the key HERE, once, means the validator
    and every handler see an absent argument - the case they were written for -
    instead of a None that `str(args.get("x", ""))` would turn into the text
    "None". Only None goes: "", 0 and False are values. A required argument sent
    as null then reads as missing, which is what `missing_required` already said.
    """
    return {k: v for k, v in args.items() if v is not None}


def normalise_openai_message(message: Any, *, provider: str | None = None,
                             model: str | None = None,
                             finish_reason: str | None = None) -> ToolTurn:
    """Turn one OpenAI-shaped assistant message into a `ToolTurn`.

    Accepts a plain dict (HTTP providers) or an SDK object with attributes
    (Groq), because both arrive here and neither should leak upward.
    """
    def _get(obj, key, default=None):
        if isinstance(obj, dict):
            return obj.get(key, default)
        return getattr(obj, key, default)

    if message is None:
        return ToolTurn.failed("provider returned no message", provider)

    text = _get(message, "content") or None
    if isinstance(text, str):
        text = text.strip() or None

    calls: list[ToolCall] = []
    for i, tc in enumerate(_get(message, "tool_calls") or []):
        fn = _get(tc, "function") or {}
        name = (_get(fn, "name") or "").strip()
        raw_args = _get(fn, "arguments")
        args, err = parse_arguments(raw_args)
        if not name:
            err = err or "tool call has no name"
        calls.append(ToolCall(
            id=str(_get(tc, "id") or f"call_{i}"),
            name=name,
            arguments=args,
            arguments_error=err,
            raw_arguments=raw_args if isinstance(raw_args, str) else None,
            extra=_extra_content(tc),
        ))

    if text is None and not calls:
        # An assistant turn with neither words nor an action is the empty-200
        # failure wearing a different hat: escalate instead of "succeeding".
        return ToolTurn.failed("provider returned an empty assistant turn", provider)

    return ToolTurn(ok=True, text=text, tool_calls=calls, provider=provider,
                    model=model, finish_reason=finish_reason)


def _extra_content(tc: Any) -> dict | None:
    """`tool_calls[i].extra_content` as a plain non-empty dict, or None.

    Read from a dict or an SDK object; an SDK model that does not declare the
    field keeps it in `model_extra`.
    """
    if isinstance(tc, dict):
        ex = tc.get("extra_content")
    else:
        ex = getattr(tc, "extra_content", None)
        if ex is None:
            me = getattr(tc, "model_extra", None)
            ex = me.get("extra_content") if isinstance(me, dict) else None
    if ex is not None and not isinstance(ex, dict) and hasattr(ex, "model_dump"):
        try:
            ex = ex.model_dump()
        except Exception:  # noqa: BLE001
            ex = None
    return copy.deepcopy(ex) if isinstance(ex, dict) and ex else None


def normalise_openai_response(data: Any, *, provider: str | None = None,
                              model: str | None = None) -> ToolTurn:
    """Normalise a whole `chat/completions` response body (dict or SDK object)."""
    def _get(obj, key, default=None):
        if isinstance(obj, dict):
            return obj.get(key, default)
        return getattr(obj, key, default)

    if data is None:
        return ToolTurn.failed("provider returned no response", provider)
    err = _get(data, "error")
    if err:
        return ToolTurn.failed(f"provider error: {err}", provider)
    choices = _get(data, "choices") or []
    if not choices:
        return ToolTurn.failed("provider returned no choices", provider)
    first = choices[0]
    return normalise_openai_message(
        _get(first, "message"),
        provider=provider,
        model=model or _get(data, "model"),
        finish_reason=_get(first, "finish_reason"),
    )


# --- messages the loop has to build back up ------------------------------- #

def assistant_message(turn: ToolTurn) -> dict:
    """The assistant turn, re-serialised for the next request's history.

    The tool-call ids must survive verbatim: a provider rejects a `tool` result
    whose `tool_call_id` it never issued.
    """
    msg: dict[str, Any] = {"role": "assistant", "content": turn.text or ""}
    if turn.tool_calls:
        msg["tool_calls"] = []
        for c in turn.tool_calls:
            d = {"id": c.id, "type": "function",
                 "function": {"name": c.name, "arguments": json.dumps(c.arguments)}}
            # PRIVATE key: never sent as-is. llm_router._outbound_messages turns
            # it into `extra_content` for Gemini and strips it for everyone else.
            if c.extra:
                d["_extra_content"] = copy.deepcopy(c.extra)
            msg["tool_calls"].append(d)
    return msg


def tool_result_message(call: ToolCall | str, content: Any) -> dict:
    """A tool's output, in the shape every OpenAI-compatible provider expects."""
    call_id = call.id if isinstance(call, ToolCall) else str(call)
    if not isinstance(content, str):
        try:
            content = json.dumps(content)
        except Exception:  # noqa: BLE001
            content = str(content)
    return {"role": "tool", "tool_call_id": call_id, "content": content}


def is_anthropic_tool(tool: Any) -> bool:
    """True for a tool written in the Anthropic dialect.

    Anthropic: {"name", "description", "input_schema": {...}}
    OpenAI:    {"type": "function", "function": {"name", …, "parameters": {...}}}
    """
    return isinstance(tool, dict) and "input_schema" in tool and "name" in tool


#: Providers that check the MODEL'S arguments against the schema on their own
#: servers and reject the turn when an optional parameter comes back null. Groq
#: does (2026-12-19: "`/repo_path`: expected string, but got null", a 400 before
#: our parser ever saw the call). OpenRouter and NVIDIA serve models that do the
#: same. Gemini is left plain until one live call shows what its compatibility
#: endpoint makes of a type list - unmeasured, so unchanged.
NULLABLE_OPTIONAL_PROVIDERS = frozenset({"groq", "openrouter", "nvidia"})

#: Scalar types an optional parameter may be widened from. Arrays and objects
#: are left alone: no failure has been seen there, and a nullable object is a
#: different contract.
_WIDEN_TYPES = frozenset({"string", "integer", "number", "boolean"})


def _widen_optional(schema: Any) -> Any:
    """Return a copy of an object schema whose OPTIONAL scalar properties also
    accept null. Required properties stay non-null. Recurses into nested object
    properties, each against its own `required` list. Never mutates `schema`."""
    if not isinstance(schema, dict):
        return schema
    out = copy.deepcopy(schema)
    props = out.get("properties")
    if not isinstance(props, dict):
        return out
    required = out.get("required")
    required = set(required) if isinstance(required, list) else set()
    for name, spec in props.items():
        if not isinstance(spec, dict):
            continue
        if isinstance(spec.get("properties"), dict):
            props[name] = spec = _widen_optional(spec)
        if name in required:
            continue
        t = spec.get("type")
        if isinstance(t, str) and t in _WIDEN_TYPES:
            spec["type"] = [t, "null"]
        elif isinstance(t, list) and "null" not in t and set(t) <= _WIDEN_TYPES:
            spec["type"] = list(t) + ["null"]
        else:
            continue
        # An enum is checked AFTER the type: a null that passes the type would
        # still fail an enum without it, so it goes in too, the same way every
        # time it is widened.
        if isinstance(spec.get("enum"), list) and None not in spec["enum"]:
            spec["enum"] = list(spec["enum"]) + [None]
    return out


def to_openai_tools(tools: Any, provider: str | None = None) -> list:
    """Translate Anthropic-dialect tool defs to what the wire actually takes.

    `provider` (2026-12-19): for a provider in NULLABLE_OPTIONAL_PROVIDERS each
    tool's parameters are a widened COPY (`_widen_optional`) - the registry's
    own schemas are never touched, so one provider's dialect cannot leak into
    another's request or into local validation. No provider: the plain shape.

    The registry authors tools in the Anthropic shape because that is the shape
    a paid Anthropic key would consume directly — so switching provider later is
    a routing change, not a registry rewrite. But every provider JARVIS can
    afford today (Groq, Gemini's compatibility endpoint, OpenRouter) speaks
    OpenAI function-calling, so the translation happens HERE, once, at the
    boundary — not in the registry and not in the loop.

    Entries already in the OpenAI shape pass through untouched (apart from the
    same widened-copy for a strict provider), so a mixed list (or a hand-written
    OpenAI def in a test) still works.
    """
    widen = provider in NULLABLE_OPTIONAL_PROVIDERS
    out = []
    for t in tools or []:
        if is_anthropic_tool(t):
            schema = t.get("input_schema")
            if not isinstance(schema, dict):
                schema = {"type": "object", "properties": {}}
            out.append({
                "type": "function",
                "function": {
                    "name": t.get("name"),
                    "description": t.get("description", ""),
                    "parameters": _widen_optional(schema) if widen else schema,
                },
            })
        elif (widen and isinstance(t, dict) and isinstance(t.get("function"), dict)
              and isinstance(t["function"].get("parameters"), dict)):
            fn = dict(t["function"], parameters=_widen_optional(t["function"]["parameters"]))
            out.append(dict(t, function=fn))
        else:
            out.append(t)
    return out


def validate_tool_defs(tools: Any) -> list[str]:
    """Cheap structural check of a tool list, returning human-readable problems.

    Catching a malformed registry here beats a 400 from the provider mid-task,
    and beats a weak model hallucinating around a tool whose schema never loaded.

    Accepts either dialect: Anthropic entries are translated first, so the rules
    below (and their messages) stay written against the one wire shape.
    """
    problems: list[str] = []
    if not isinstance(tools, list) or not tools:
        return ["tools must be a non-empty list"]
    seen: set[str] = set()
    for i, t in enumerate(to_openai_tools(tools)):
        if not isinstance(t, dict):
            problems.append(f"tool[{i}] is not an object")
            continue
        if t.get("type") != "function":
            problems.append(f"tool[{i}] type must be 'function'")
        fn = t.get("function")
        if not isinstance(fn, dict):
            problems.append(f"tool[{i}] has no function block")
            continue
        name = fn.get("name")
        if not name or not isinstance(name, str):
            problems.append(f"tool[{i}] has no name")
        elif name in seen:
            problems.append(f"duplicate tool name '{name}'")
        else:
            seen.add(name)
        params = fn.get("parameters")
        if params is not None and not isinstance(params, dict):
            problems.append(f"tool '{name}' parameters must be a JSON schema object")
    return problems
