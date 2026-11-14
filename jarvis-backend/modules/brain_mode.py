"""brain_mode.py -- which brain answers a turn: local, or the cloud cascade.

Pure decisions, no I/O. `llm_router` supplies the facts (is Ollama up, is the
model loaded) and acts on the verdict.

JARVIS_BRAIN_MODE
-----------------
  cloud    the cloud cascade first, local as the last resort (the old cloud_first)
  hybrid   local for light turns, cloud for heavy ones -- see `decide`
  local    Ollama only. Nothing is sent to a cloud provider, and a turn fails
           honestly if Ollama cannot answer it.

Tiers in hybrid
---------------
  0  modules/fast_path.py -- deterministic, never reaches a model at all
  1  local Ollama -- short conversation, status, timers, media/OS/TV control,
     one-step actions
  2  cloud cascade -- code and debugging, screen/error analysis, research,
     long reasoning, anything that does not fit the local context window,
     and every turn while Ollama is down or its model is not loaded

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
    need = estimate_tokens(messages) + min(max(int(max_tokens or 0), 0), REPLY_RESERVE)
    if need > num_ctx:
        return "cloud", f"~{need} tokens does not fit the local {num_ctx} window"
    if local_state == "down":
        return "cloud", "ollama is not running"
    if local_state == "cold" and not cold_wait:
        return "cloud", "local model not loaded (warming it)"
    return "local", "light turn"
