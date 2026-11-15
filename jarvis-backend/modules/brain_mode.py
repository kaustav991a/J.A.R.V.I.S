"""brain_mode.py -- which brain answers a turn: local, or the cloud cascade.

Pure decisions, no I/O. `llm_router` supplies the facts (is Ollama up, is the
model loaded) and acts on the verdict.

JARVIS_BRAIN_MODE
-----------------
  cloud    the cloud cascade first, local as the last resort (the old cloud_first)
  hybrid   cloud for everything that needs a mind; local only for TRIVIAL turns
           (see `trivial_reason`) and as the offline fallback -- see `decide`
  local    Ollama only. Nothing is sent to a cloud provider, and a turn fails
           honestly if Ollama cannot answer it.

Tiers in hybrid
---------------
  0  modules/fast_path.py -- deterministic, never reaches a model at all
  1  local Ollama -- ONLY trivial status / timer / time / acknowledgement turns,
     and the last resort when every cloud provider has failed
  2  cloud cascade -- conversation, explanations, knowledge, file writing,
     code and HTML, screen/error analysis, research, every action that is not
     a trivial status check, anything that does not fit the local context
     window, and every turn while Ollama is down or its model is not loaded

Why the default flipped (desk, 2026-11-15 03:16). Hybrid used to send every
"light" turn to llama3.2:3b, and "light" meant "no heavy keyword". Asked "tell me
about your hybrid brain" it searched the web for "hybrid brain jesus"; asked about
a black hole it invented an action called `suppress_response`; asked to lock the
screen it said "The display is now locked" and did nothing. A 3B model cannot hold
the persona and the action catalogue, so it may only answer turns that need
neither. Cloud is the default; local has to be earned by an allowlist.

The context rule is not a preference. Ollama does not refuse a prompt that is
larger than its context window: it drops the START of it, which is the persona
and the action catalogue. A turn routed local that does not fit is answered by
a model that never saw its instructions, so it goes to the cloud instead.
"""
from __future__ import annotations

import re
from typing import Any, Optional

MODES = ("cloud", "hybrid", "local")
DEFAULT_MODE = "hybrid"

#: characters per token, deliberately low (measured English prose: ~4.5). An
#: over-estimate sends a borderline turn to the cloud; an under-estimate truncates.
CHARS_PER_TOKEN = 3.6
#: tokens kept free for the answer when judging whether a prompt fits locally
REPLY_RESERVE = 700
LONG_USER_CHARS = 400
LONG_USER_WORDS = 60

_HEAVY = (
    ("code", re.compile(
        r"```|\b(code|coding|debug\w*|bug|traceback|stack ?trace|exception|refactor\w*|"
        r"function|script|regex|sql|compil\w+|unit tests?|pull request|algorithm|"
        r"python|javascript|typescript|html|css|api endpoint)\b")),
    ("screen", re.compile(
        r"\b(on|in|at) (my|the|this) screen\b|\bscreenshot\b|\bthis error\b|"
        r"\berror (message|on|in)\b|\bwhat am i looking at\b|\bread (my|the) screen\b")),
    ("research", re.compile(
        r"\b(research|deep dive|in depth|in-depth|investigate|compare|comparison|"
        r"versus|pros and cons|sources|cite|find out everything|"
        r"search (the web|online) (for|and)|latest (news|research|developments))\b")),
    ("reasoning", re.compile(
        r"\b(step by step|step-by-step|explain (in detail|why|how)|analy[sz]e|analysis|"
        r"essay|summari[sz]e|write (a|an|me a|me an) "
        r"(report|essay|article|plan|proposal|story|letter|email|speech)|"
        r"draft (a|an|the)|strategy|think (hard|carefully|it through)|"
        r"reason (about|through)|trade-?offs?)\b")),
)


#: The ONLY turns a 3B local model may answer in hybrid. Whole-utterance matches:
#: a trivial opener followed by a real request ("hello, explain black holes")
#: must not qualify.
_TRIVIAL = (
    ("status", re.compile(
        r"(?:(?:what(?:'s| is)|give me|show me|check)\s+)?(?:the |your |my )?"
        r"(?:system |battery |cpu |ram |memory |disk )?(?:status|uptime|battery( level)?)"
        r"(?: check| report)?")),
    # a CHECK on a timer; setting or cancelling one is an action, so it is not here
    ("timer", re.compile(
        r"(?!.*\b(?:set|start|create|make|cancel|stop|delete|remove|add|change)\b)"
        r".*\b(?:timer|alarm|stopwatch|countdown)s?\b.*")),
    ("time", re.compile(
        r"(?:what(?:'s| is) the (?:time|date|day)|what time is it|what day is it)(?: now| today)?")),
    ("ack", re.compile(
        r"(?:ok(?:ay)?|thanks?(?: you)?|thank you(?: jarvis)?|got it|never ?mind|"
        r"all right|alright|cool|great|nice|good (?:morning|afternoon|evening|night))"
        r"(?: jarvis| sir)?")),
)
TRIVIAL_MAX_WORDS = 9


def trivial_reason(user_text: str) -> Optional[str]:
    """Why this turn is trivial enough for the local model, or None."""
    text = re.sub(r"[^\w\s']", " ", (user_text or "").lower())
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"^(?:hey |hello |hi )?jarvis\s+", "", text)
    if not text or len(text.split()) > TRIVIAL_MAX_WORDS:
        return None
    for name, pattern in _TRIVIAL:
        if pattern.fullmatch(text):
            return name
    return None


def resolve_mode(explicit: Optional[str], legacy: Optional[str] = None) -> str:
    """JARVIS_BRAIN_MODE wins; else the legacy JARVIS_LLM_MODE; else hybrid.

    An unknown value is treated as unset rather than guessed at: a typo must not
    be able to pick a mode nobody chose.
    """
    mode = (explicit or "").strip().lower()
    if mode in MODES:
        return mode
    if (legacy or "").strip().lower() == "cloud_first":
        return "cloud"
    return DEFAULT_MODE


def last_user_text(messages: Any) -> str:
    for msg in reversed(list(messages or [])):
        if isinstance(msg, dict) and msg.get("role") == "user":
            content = msg.get("content")
            return content if isinstance(content, str) else ""
    return ""


def estimate_tokens(messages: Any) -> int:
    chars = 0
    for msg in list(messages or []):
        if isinstance(msg, dict):
            content = msg.get("content")
            chars += len(content) if isinstance(content, str) else 0
    return int(chars / CHARS_PER_TOKEN)


def heavy_reason(user_text: str) -> Optional[str]:
    """Why this user turn belongs in the cloud, or None for a light turn."""
    text = (user_text or "").strip().lower()
    if not text:
        return None
    for name, pattern in _HEAVY:
        if pattern.search(text):
            return name
    if len(text) > LONG_USER_CHARS or len(text.split()) > LONG_USER_WORDS:
        return "long"
    return None


def decide(mode: str, messages: Any = None, *, complexity: str = "standard",
           max_tokens: int = 0, num_ctx: int = 4096, local_state: str = "warm",
           cold_wait: bool = False) -> "tuple[str, str]":
    """-> ("local" | "cloud", reason).

    `local_state` is "warm" (model loaded), "cold" (server up, model not loaded),
    "down", or "unknown" (could not tell -- treated as warm; the breaker catches
    a wrong guess).
    """
    if mode == "local":
        return "local", "mode=local"
    if mode == "cloud":
        return "cloud", "mode=cloud"
    if complexity == "heavy":
        return "cloud", "caller marked it heavy"
    why = heavy_reason(last_user_text(messages))
    if why:
        return "cloud", f"{why} request"
    trivial = trivial_reason(last_user_text(messages))
    if not trivial:
        # Conversation, knowledge, explanations, actions: all of it needs the
        # persona and the catalogue, and the local model holds neither.
        return "cloud", "conversation/knowledge turn"
    need = estimate_tokens(messages) + min(max(int(max_tokens or 0), 0), REPLY_RESERVE)
    if need > num_ctx:
        return "cloud", f"~{need} tokens does not fit the local {num_ctx} window"
    if local_state == "down":
        return "cloud", "ollama is not running"
    if local_state == "cold" and not cold_wait:
        return "cloud", "local model not loaded (warming it)"
    return "local", f"trivial {trivial} turn"
