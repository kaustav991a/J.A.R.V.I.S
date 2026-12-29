"""
llm_router.py — Local-First LLM Router (Phase 3)
================================================

Privacy-centric routing: J.A.R.V.I.S. defaults to the LOCAL Ollama cortex for all
standard work (conversational routing, intent classification, general reasoning) and
only escalates to the cloud (Groq / Anthropic via the heavy path) when:

  A) the local model times out or Ollama is unreachable, OR
  B) the caller flags the task as `complexity="heavy"` (complex coding, Figma→HTML,
     architecture design) where an 8B local model will struggle.

2026-11-15: which half leads is now JARVIS_BRAIN_MODE = cloud | hybrid | local
(modules/brain_mode.py). In hybrid a light turn goes local only while the model
is loaded and the prompt fits LOCAL_NUM_CTX; everything else leads with the cloud.

The Vision Cortex passes `model="llava:latest"` (or sets OLLAMA_VISION_MODEL) and is
pinned to local-only — visual data never leaves the machine.

External contract is unchanged: `universal_llm_call(...)` returns a string (stream=False)
or a generator of string chunks (stream=True). Two new optional kwargs were added:
`complexity` ("standard" | "heavy") and `model` (force a specific local model).
"""

import contextvars
import functools
import json
import os
import queue
import re
import time
import threading
from collections import OrderedDict
import requests
from modules import brain_mode as _brain_mode
from modules import turn_timing as _turn_timing
from modules.groq_key_manager import drop_client, groq_model, run_with_key_rotation

# --- Configuration (all env-overridable) ------------------------------------
OLLAMA_URL        = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434/api/chat")
# llama3.2:3b, measured on the RX 7600 on 2026-11-15 against the other installed
# 4-bit models: 85 tok/s and 2.3 GB at 100% GPU (2.7 GB at an 8192 context), a
# one-action JSON turn in ~0.3 s. llama3:8b: 51 tok/s, 4.8 GB, and a 28-33 s cold
# load — longer than LOCAL_TIMEOUT, so its first turn after every idle unload
# would trip the local breaker. qwen2.5-coder: 47 tok/s, ~1.1 s a turn.
LOCAL_MODEL       = os.getenv("OLLAMA_MODEL", "llama3.2:3b")        # primary local reasoning
VISION_MODEL      = os.getenv("OLLAMA_VISION_MODEL", "llava:latest")  # vision cortex
GROQ_MODEL        = groq_model()
# Agentic core: tool turns need a strong tool-use model. The 8B instant model
# above is right for cheap classification and wrong for a multi-step tool loop —
# it invents tool names, drops required args and loops. Kept as a SEPARATE env so
# making the agent smarter never makes every routing turn more expensive.
# `llama-3.3-70b-versatile` until 2026-08-15 — Groq decommissioned it on the
# 16th, and this default is what every TOOL turn ran on: `TOOL_PROVIDERS` puts
# groq first, so the whole §6.8 agent layer went through this one id. Groq's
# recommended replacements are `openai/gpt-oss-120b` and `qwen/qwen3.6-27b`;
# both were confirmed present in the live model list and both emit correct
# tool_calls. gpt-oss-120b is chosen because it returned the argument
# VERBATIM ("notepad") where qwen title-cased it ("Notepad") — tool arguments
# feed target matching, so a model that does not rewrite them is worth having.
# Named so `boot_preflight` checks THIS id rather than its own copy of it.
DEFAULT_GROQ_TOOL_MODEL = "openai/gpt-oss-120b"
GROQ_TOOL_MODEL   = os.getenv("GROQ_TOOL_MODEL", DEFAULT_GROQ_TOOL_MODEL)
# Gemini cloud fallback — separate org/quota from Groq, so a drained Groq daily
# bucket escalates here instead of dying. Skipped automatically if GEMINI_API_KEY
# is unset. Uses the legacy google-generativeai SDK (already a dependency).
# "gemini-flash-latest" is Google's evergreen alias for the current flash model
# — pinned ids (gemini-2.5-flash) get retired for new accounts and start 404ing.
GEMINI_MODEL      = os.getenv("GEMINI_MODEL", "gemini-flash-latest")
GEMINI_TOOL_MODEL = os.getenv("GEMINI_TOOL_MODEL", GEMINI_MODEL)
# Tool turns reach Gemini through Google's OpenAI-COMPATIBILITY endpoint rather
# than the google-generativeai SDK: the SDK wants FunctionDeclaration objects,
# and translating both directions is a second dialect to keep correct for no
# gain. This way all three tool providers share one request/response shape.
GEMINI_OPENAI_URL = os.getenv(
    "GEMINI_OPENAI_URL",
    "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
)
# Lowered from 30s: a healthy local 8B returns its first token well under 15s.
# If the local cortex can't meet this, the circuit breaker (below) routes to the
# cloud instead of making every single call wait out a long timeout.
LOCAL_TIMEOUT     = float(os.getenv("JARVIS_LOCAL_TIMEOUT", "15"))  # seconds for a local call
# "local_first" (default, privacy-centric) or "cloud_first" (legacy behaviour)
LLM_MODE          = os.getenv("JARVIS_LLM_MODE", "local_first").strip().lower()
# After the local route fails, skip it for this many seconds so we don't pay the
# timeout on every subsequent call while Ollama is down/slow/cold.
LOCAL_COOLDOWN    = float(os.getenv("JARVIS_LOCAL_COOLDOWN", "120"))


def _brain_settings():
    """(mode, num_ctx, cold_wait) from modules.config, falling back to the raw
    environment if pydantic-settings is not importable in this process."""
    explicit = os.getenv("JARVIS_BRAIN_MODE", "")
    num_ctx, cold_wait = os.getenv("JARVIS_LOCAL_NUM_CTX", "4096"), os.getenv("JARVIS_LOCAL_COLD_WAIT", "")
    try:
        from modules.config import get_settings
        s = get_settings()
        if "jarvis_brain_mode" in s.model_fields_set:
            explicit = s.jarvis_brain_mode
        num_ctx, cold_wait = s.jarvis_local_num_ctx, s.jarvis_local_cold_wait
    except Exception:  # noqa: BLE001 -- the router must import without it
        pass
    try:
        num_ctx = max(1024, int(num_ctx))
    except (TypeError, ValueError):
        num_ctx = 4096
    if isinstance(cold_wait, str):
        cold_wait = cold_wait.strip().lower() in ("1", "true", "yes", "on")
    return _brain_mode.resolve_mode(explicit, LLM_MODE), num_ctx, bool(cold_wait)


# "cloud" | "hybrid" | "local" — see modules/brain_mode.py. JARVIS_BRAIN_MODE wins;
# without it the legacy JARVIS_LLM_MODE=cloud_first still means "cloud".
BRAIN_MODE, LOCAL_NUM_CTX, LOCAL_COLD_WAIT = _brain_settings()
# Sent with every local request so the model unloads from VRAM when idle even if
# the server was started by something that did not set OLLAMA_KEEP_ALIVE.
LOCAL_KEEP_ALIVE  = os.getenv("OLLAMA_KEEP_ALIVE", "2m")
LOCAL_PROBE_TIMEOUT = 0.6     # seconds; /api/ps answers in single-digit ms when up
LOCAL_PROBE_TTL     = 5.0     # seconds a warm / cold / unknown probe result is reused
# A refused or timed-out probe ("down") is reused for much longer. WP-4.8 run
# 000541: Ollama was not running (it is opt-in and never auto-starts), every
# probe ran to its full timeout because a refused connect on Windows loopback
# does not come back fast, and the 5 s reuse expired between turns, so each
# voice turn paid ~601 ms inside classify_intent for nothing. A started Ollama
# is noticed within this window; `_warm_local` and a local answer clear it.
LOCAL_DOWN_TTL      = float(os.getenv("JARVIS_LOCAL_DOWN_TTL", "60"))


# ===========================================================================
# Circuit breaker for the local (Ollama) route
# ===========================================================================
# When Ollama times out or is unreachable, opening this breaker makes _route_order
# skip the local route for LOCAL_COOLDOWN seconds. That turns "every command waits
# 30s for a dead local model" into "one command pays the cost, the rest go straight
# to the fast cloud provider." A successful local call closes it again.
_ollama_down_until = 0.0  # time.monotonic() deadline; >now means breaker is OPEN


def _ollama_breaker_open() -> bool:
    return time.monotonic() < _ollama_down_until


def _trip_ollama_breaker(err: Exception) -> None:
    global _ollama_down_until
    _ollama_down_until = time.monotonic() + LOCAL_COOLDOWN
    print(
        f"[ROUTER] ⚡ Local (Ollama) circuit breaker OPEN for {LOCAL_COOLDOWN:.0f}s "
        f"({type(err).__name__}). Routing to cloud until it recovers.",
        flush=True,
    )


def _reset_ollama_breaker() -> None:
    global _ollama_down_until
    if _ollama_down_until:
        print("[ROUTER] ✅ Local (Ollama) route recovered — breaker closed.", flush=True)
    _ollama_down_until = 0.0


# ===========================================================================
# The same breaker, for the CLOUD legs
# ===========================================================================
# The local route has had one since the day a cold Ollama made every command wait
# out a 30-second timeout. A cloud provider can be in exactly that state and was
# not covered — **measured on the desk on 2026-08-29**, during the A11 gate rows:
#
#   [ROUTER] Gemini key #1/5 failed (DeadlineExceeded) — rotating.
#   [ROUTER] Gemini key #2/5 failed (DeadlineExceeded) — rotating.
#   [ROUTER] Gemini key #3/5 failed (DeadlineExceeded) — rotating.
#   [ROUTER] Gemini key #4/5 failed (DeadlineExceeded) — rotating.
#   [ROUTER] 'gemini' route failed — Escalating to next provider…
#
# ...on EVERY leg of EVERY turn. A turn has two or three legs (classify, act,
# compose), so "what's on my calendar today?" took **409 seconds** while Groq
# behind it was answering in two. The provider was not down and not out of quota:
# a direct probe from the same machine returned one word in 34.2s on one key and
# timed out on the next. Slow is the hardest failure to route around, because
# every individual call looks like it might still succeed.
#
# So: rotate the keys once, and if the whole rotation fails in a way that says
# THE PROVIDER rather than THIS REQUEST, skip that provider for a cooldown. One
# turn pays the cost instead of all of them.
CLOUD_COOLDOWN = float(os.getenv("JARVIS_CLOUD_COOLDOWN", "180"))

# A DAILY quota is not a blip, and 180 seconds is the wrong answer to it.
#
# Measured 2026-09-05. Every Gemini key was out of its daily free-tier
# allowance. The breaker opened for 180s, expired, and the next turn paid the
# whole five-key rotation again - each key timing out or 429-ing - before
# escalating. One turn ("what did we discuss earlier?") took so long that the
# verifier's 900-second window expired and recorded NO ANSWER for a desk that
# was merely queueing behind a provider it already knew was finished for the
# day. The answer did arrive, minutes later, and was correct.
#
# So the cooldown is matched to the failure: a per-minute limit clears in
# minutes, a per-DAY limit does not clear before tomorrow. Capped at an hour
# rather than set to midnight, because a rolling-window quota would otherwise
# stay shut out far longer than it needs to be.
DAILY_COOLDOWN = float(os.getenv("JARVIS_DAILY_COOLDOWN", "3600"))

# What in an error text means "not until tomorrow" rather than "not this minute".
_DAILY_SIGNS = ("per day", "perday", "daily", "tokens per day", " tpd",
                "requests per day", " rpd", "free_tier_requests",
                "generaterequestsperdayperprojectpermodel",
                "exceeded your current quota")

# provider name -> monotonic deadline; >now means the breaker is OPEN
_cloud_down_until: dict = {}

# What trips it. Deliberately narrow: a 400 is a malformed request of ours and
# says nothing about the provider's health, so retrying it elsewhere is right but
# blacklisting the provider for three minutes is not.
_BREAKER_SIGNS = ("deadlineexceeded", "timeout", "timed out", "504",
                  "resource_exhausted", "429", "quota", "503",
                  "service unavailable")


def _cloud_breaker_open(name: str) -> bool:
    return time.monotonic() < _cloud_down_until.get(name, 0.0)


def _should_trip(err: Exception) -> bool:
    text = f"{type(err).__name__} {err}".lower()
    return any(sign in text for sign in _BREAKER_SIGNS)


def _is_daily_limit(err: Exception) -> bool:
    """Is this "out until tomorrow", rather than "busy right now"?"""
    return any(sign in f"{type(err).__name__} {err}".lower()
               for sign in _DAILY_SIGNS)


def _trip_cloud_breaker(name: str, err: Exception) -> None:
    if not _should_trip(err):
        return
    daily = _is_daily_limit(err)
    cooldown = DAILY_COOLDOWN if daily else CLOUD_COOLDOWN
    _cloud_down_until[name] = time.monotonic() + cooldown
    why = ("its DAILY allowance is gone — re-trying every few minutes just "
           "pays the key rotation again for a provider that is finished until "
           "the quota resets" if daily else
           "later calls skip it instead of paying the whole key rotation again")
    print(f"[ROUTER] ⚡ '{name}' circuit breaker OPEN for {cooldown:.0f}s "
          f"({type(err).__name__}) — {why}.", flush=True)


# ===========================================================================
# One provider call: a wall clock on it, and its connection always closed
# ===========================================================================
# Run 020631: a cancelled speculative turn left its Groq stream open. Nothing
# closed it (`itertools.chain` has no close()), so Python's garbage collector did,
# in the middle of the NEXT call and on the thread already holding the connection
# pool's lock. That lock is not re-entrant: the turn waited for itself, for ever.
# An HTTP `timeout` is per socket read and covers no lock. Hence both halves here:
# every stream is closed by the thread that reads it, and the caller waits on a
# clock, never on the provider.

#: Held back from a whole-reply call for the providers behind the one being asked.
FALLBACK_RESERVE_S = 15.0
#: How long close() waits for the connection to be released.
CLOSE_WAIT_S = 0.5


class LLMDeadline(TimeoutError):
    """A provider call passed its wall-clock limit. Its text says "timed out", so
    the breaker and the step to the next provider treat it as any other timeout."""


def _close_quietly(thing) -> None:
    close = getattr(thing, "close", None)
    if callable(close):
        try:
            close()
        except Exception:  # noqa: BLE001 -- it is being thrown away
            pass


class _Closeable:
    """Shared by both streams below: iterate it, `with` it, close() it."""

    def __iter__(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()

    def close(self) -> None:
        raise NotImplementedError


class _ChunkStream(_Closeable):
    """A chunk already read, then the rest of `source`. The connection behind
    `source` is closed at its end, on a fault, or by close(), whichever is first."""

    def __init__(self, head: str, source):
        self._head, self._source, self._rest = head, source, iter(source)

    def __next__(self) -> str:
        if self._head:
            head, self._head = self._head, ""
            return head
        if self._source is None:
            raise StopIteration
        try:
            return next(self._rest)
        except BaseException:       # its end or its fault: over either way
            self.close()
            raise

    def close(self) -> None:
        source, self._source, self._head = self._source, None, ""
        _close_quietly(source)


#: `.used`: on a provider call's thread, how to drop each client it has tried.
_leg_tls = threading.local()


def _using(drop, client) -> None:
    """Note the client this call is about to use. No-op outside a _Leg."""
    used = getattr(_leg_tls, "used", None)
    if used is not None:
        used.append(functools.partial(drop, client))


class _Leg:
    """One provider call on its own thread. A thread stuck in a lock or a socket
    cannot be interrupted, only left behind; so the caller is never that thread."""

    def __init__(self, name: str, call, ends: float):
        self.name, self._call, self._ends = name, call, ends
        self._items: queue.SimpleQueue = queue.SimpleQueue()
        self._used: list = []
        self.stopped = False        # a plain flag: __del__ may set it from the collector
        self.released = threading.Event()
        threading.Thread(target=contextvars.copy_context().run, args=(self._run,),
                         name=f"llm-{name}", daemon=True).start()

    def _run(self) -> None:
        _leg_tls.used = self._used
        out = None
        try:
            out = self._call()
            last = ("answer", out)
            if isinstance(out, _Closeable):
                self._items.put(("open", None))
                last = ("end", None)
                for chunk in out:
                    if self.stopped:
                        break
                    if time.monotonic() > self._ends:
                        raise LLMDeadline(f"{self.name} timed out: still streaming at its deadline")
                    self._items.put(("chunk", chunk))
        except BaseException as exc:  # noqa: BLE001 -- re-raised on the caller's thread
            last = ("fault", exc)
        _close_quietly(out)           # released before the caller hears it is over
        self.released.set()
        self._items.put(last)

    def take(self, ends: float):
        """What the call produced next, at once if it is here already. Past `ends` the
        call is given up."""
        try:
            return self._items.get(timeout=max(0.0, ends - time.monotonic()))
        except queue.Empty:
            self.stopped = True
            if self._used:
                self._used[-1]()    # the next call must not wait on the same pool
            raise LLMDeadline(f"{self.name} timed out: no answer by its wall-clock "
                              f"deadline") from None


class LLMStream(_Closeable):
    """What a streaming caller gets. close() releases the provider's connection;
    simply dropping it does too, one chunk later."""

    def __init__(self, leg: _Leg, ends: float):
        self._leg, self._ends, self._over = leg, ends, False

    def __next__(self) -> str:
        if self._over:
            raise StopIteration
        try:
            kind, value = self._leg.take(self._ends)
        except LLMDeadline:
            self._over = True
            raise
        if kind == "chunk":
            return value
        self._over = True
        if kind == "fault":
            raise value
        raise StopIteration

    def close(self) -> None:
        self._over = self._leg.stopped = True
        self._leg.released.wait(CLOSE_WAIT_S)

    def __del__(self):
        self._leg.stopped = True


def _bounded(name: str, call, limit: float, ends: float | None = None):
    """call()'s answer, or its stream once the first word is in, within `limit`
    seconds of wall clock. A stream as a whole ends by `ends`."""
    now = time.monotonic()
    ends = max(ends or 0.0, now + limit)
    leg = _Leg(name, call, ends)
    kind, value = leg.take(now + limit)
    if kind == "fault":
        raise value
    return LLMStream(leg, ends) if kind == "open" else value


def _leg_limit(left: float, last: bool, stream: bool) -> float:
    """How much of the `left` seconds one provider may use. The last takes them
    all. On 2026-12-29 the desk logs held 214 streamed answers, the slowest first
    word 1.8 s, so half is plenty there; a whole reply can need nearly everything."""
    if last:
        return left
    return left / 2 if stream else max(left / 2, left - FALLBACK_RESERVE_S)


def _reject_empty(name: str, out, stream: bool):
    """An empty 200 is a FAILURE, and must escalate rather than end the cascade.

    F-79, measured on the desk 2026-08-29. With Gemini out of quota and Groq
    returning 413, the log read:

        [ROUTER] 'groq' route failed (413 ...). Escalating to next provider...
        <nothing>
        INFO: "POST /api/backdoor HTTP/1.1" 200 OK

    No OpenRouter attempt, no NVIDIA attempt, no `FATAL: all providers
    exhausted`. A cloud leg had answered 200 with EMPTY content, the router
    counted that as success and returned "" - so the two remaining legs,
    including the NVIDIA one added that same afternoon precisely as a backstop,
    were never tried. The turn reached him as "I didn't get an answer together on
    that one", which is honest and was nevertheless avoidable.

    **`_call_ollama` has raised on this since G5.7.** The same defect was fixed in
    one leg of five and left in the other four - root cause #4, which is why this
    lives in the dispatch rather than becoming a fifth copy.

    A stream is read up to its FIRST WORD, here, for every leg. Groq opens with a
    chunk that carries no text, and until 2026-12-25 that chunk stopped the clock:
    the [LLM] line ran 266-982 ms ahead of the first word (run 004205). A stream
    that ends without a word is the same empty answer arriving more slowly.
    """
    if stream:
        rest, head = _ChunkStream("", out), ""
        for chunk in rest:
            head += chunk or ""
            if head.strip():
                return _ChunkStream(head, rest)
        raise RuntimeError(f"{name} returned an empty 200 stream")
    if not str(out or "").strip():
        raise RuntimeError(f"{name} returned an empty 200 response")
    return out


def _reset_cloud_breaker(name: str) -> None:
    if _cloud_down_until.pop(name, None):
        print(f"[ROUTER] ✅ '{name}' recovered — breaker closed.", flush=True)


# ===========================================================================
# Routing decision
# ===========================================================================
def _gemini_keys() -> list[str]:
    """All configured Gemini keys, rotation-ready. Merges GEMINI_API_KEYS
    (comma-separated, one key per Google project/account — the free-tier quota
    is per-PROJECT, so separate projects multiply headroom) with the legacy
    single GEMINI_API_KEY. Order preserved, duplicates dropped."""
    raw = (os.getenv("GEMINI_API_KEYS", "") + "," + os.getenv("GEMINI_API_KEY", ""))
    seen: list[str] = []
    for k in raw.split(","):
        k = k.strip()
        if k and k not in seen:
            seen.append(k)
    return seen


def _gemini_configured() -> bool:
    return bool(_gemini_keys())


def _openrouter_configured() -> bool:
    return bool(os.getenv("OPENROUTER_API_KEY", "").strip())


def _nvidia_configured() -> bool:
    return bool(os.getenv("NVIDIA_API_KEY", "").strip())


# Cloud providers, most-preferred first. Env-driven rather than hardcoded so a
# provider switch is a config change instead of an edit — the same discipline the
# cloud gateway's LLM_PROVIDER_* switches follow.
#
# GEMINI IS PRIMARY (2026-08-15, Kaustav's call). This reverses the 2026-07-11
# ordering, and the reason is answer quality in the language he actually writes:
# Gemini handles code-switched romanised Bengali/English markedly better than
# llama-3.1-8b, and a fluent reply in the wrong register is the failure that
# matters more often than a slow one. The cost is real and worth stating: Groq's
# latency is unbeatable for real-time voice, so the spoken path pays for this.
# Put groq back in front here to undo it — no code change, no deploy.
# NVIDIA's own NIM endpoint is appended rather than inserted, and that is the
# whole of the risk assessment: it enters the cascade behind every leg that is
# already measured, so a gateway that has never seen it behaves exactly as it did
# before. Move it up with JARVIS_CLOUD_ORDER once it has been benchmarked the way
# the OpenRouter tool list was - correctness first, on real desk-shaped turns.
_CLOUD_CHAIN_DEFAULT = "gemini,groq,openrouter,nvidia"
_KNOWN_CLOUD = ("gemini", "groq", "openrouter", "nvidia")


def _cloud_chain() -> list[str]:
    """The cloud half of the cascade, in preference order.

    Unknown names are dropped rather than attempted, and an order that names
    nothing valid falls back to every known provider — a typo in `.env` must not
    be able to silence the cloud, which would look exactly like every provider
    being down.
    """
    raw = os.getenv("JARVIS_CLOUD_ORDER") or _CLOUD_CHAIN_DEFAULT
    seen: set[str] = set()
    out: list[str] = []
    for name in (s.strip().lower() for s in raw.split(",")):
        if name in _KNOWN_CLOUD and name not in seen:
            seen.add(name)
            out.append(name)
    return out or list(_KNOWN_CLOUD)


_local_probe = {"at": 0.0, "state": "unknown", "model": None}
_warming = threading.Event()


def _probe_ttl(state: str) -> float:
    """How long a probe result is reused: a dead Ollama for far longer."""
    return LOCAL_DOWN_TTL if state == "down" else LOCAL_PROBE_TTL


def _local_state(model: str | None = None) -> str:
    """"warm" | "cold" | "down" | "unknown" for the local text model.

    One GET /api/ps, reused for LOCAL_PROBE_TTL seconds, or LOCAL_DOWN_TTL when
    the answer was "down". "cold" = the server answers but the model is not in
    VRAM (measured: 16-22 s to load on this box). Anything that is not a plain
    connection failure is "unknown", which the caller treats as warm — the
    breaker catches a wrong guess.
    """
    if _ollama_breaker_open():
        return "down"
    target = (model or LOCAL_MODEL).lower()
    now = time.monotonic()
    if _local_probe["model"] == target and now - _local_probe["at"] < _probe_ttl(_local_probe["state"]):
        return _local_probe["state"]
    _probe_ms = _turn_timing.stopwatch()   # a voice turn's ollama_probe_ms (cache hits cost 0)
    try:
        r = requests.get(OLLAMA_URL.replace("/api/chat", "/api/ps"), timeout=LOCAL_PROBE_TIMEOUT)
        r.raise_for_status()
        loaded = {str(m.get("name", "")).lower() for m in (r.json().get("models") or [])}
        state = "warm" if target in loaded else "cold"
    except Exception as e:  # noqa: BLE001
        refused = any(s in type(e).__name__ for s in ("Connect", "Timeout"))
        state = "down" if refused else "unknown"
    _turn_timing.note_step("ollama_probe_ms", _probe_ms())
    _local_probe.update(at=now, state=state, model=target)
    return state


def _warm_local(model: str | None = None) -> bool:
    """Load the local model in the background so the NEXT light turn is local.
    One load at a time; never raises. Returns True when a load was started."""
    if _warming.is_set():
        return False
    _warming.set()
    target = model or LOCAL_MODEL

    def _load():
        try:
            requests.post(OLLAMA_URL.replace("/api/chat", "/api/generate"),
                          json={"model": target, "keep_alive": LOCAL_KEEP_ALIVE,
                                "options": {"num_ctx": LOCAL_NUM_CTX}},
                          timeout=120)
            print(f"[ROUTER] local model {target} is loaded.", flush=True)
        except Exception as e:  # noqa: BLE001
            print(f"[ROUTER] local warm-up failed ({type(e).__name__}: {e}).", flush=True)
        finally:
            _local_probe["at"] = 0.0          # re-probe on the next turn
            _warming.clear()

    threading.Thread(target=_load, name="ollama-warm", daemon=True).start()
    return True


def _route_order(complexity: str, model: str | None, messages: list | None = None,
                 max_tokens: int = 0) -> list[str]:
    """
    Returns the ordered list of providers to attempt.

    JARVIS_BRAIN_MODE (modules/brain_mode.py) decides which half leads:
    - cloud:  the cloud chain, local as the last resort.
    - hybrid: local for a light turn while the model is loaded; the cloud chain
      for code, screen/error analysis, research, long reasoning, a prompt that
      does not fit LOCAL_NUM_CTX, and whenever Ollama is down or cold.
    - local:  ollama only, whatever the breaker says. Nothing goes to a cloud.

    Phase 5 (2026-07-11, Kaustav-approved — reverses the earlier Groq-only
    request now that the Gemini/OpenRouter keys are in hand): full free-tier
    cascade so J.A.R.V.I.S. never goes dead when one provider's quota drains.

    - A llava/vision model is pinned local-only (there's no cloud llava; the
      Gemini-first VISION cascade lives in universal_vision_call instead).
    - 'heavy' / cloud_first: the cloud chain (see `_cloud_chain`, Gemini first by
      default), with local as the last resort.
    - local_first (privacy default): ollama first, then that same cloud chain.
    - Unconfigured providers are dropped; an OPEN local breaker drops ollama
      from text routes.
    """
    if model and "llava" in model.lower():
        return ["ollama"]
    if BRAIN_MODE == "local":
        return ["ollama"]
    # Decide first, as if the local model were ready. Only a turn that would then go
    # local needs to know whether it is. WP-4.8 run 004205: this probed first, and
    # four of six voice turns paid 601-900 ms for an answer no rule looked at.
    def decide(local_state: str) -> tuple[str, str]:
        return _brain_mode.decide(
            BRAIN_MODE, messages, complexity=complexity, max_tokens=max_tokens,
            num_ctx=LOCAL_NUM_CTX, local_state=local_state, cold_wait=LOCAL_COLD_WAIT)

    state = "warm"
    tier, why = decide(state)
    if BRAIN_MODE == "hybrid":
        if tier == "local":
            state = _local_state(model)
            tier, why = decide(state)
        else:
            _turn_timing.note_step("ollama_probe_ms", 0.0)     # says "no probe", not "unknown"
        if state == "cold" and tier == "cloud" and "not loaded" in why:
            _warm_local(model)
        print(f"[ROUTER] hybrid -> {tier} ({why}).", flush=True)
    if tier == "cloud":
        order = [*_cloud_chain(), "ollama"]
    else:
        order = ["ollama", *_cloud_chain()]

    if not _gemini_configured():
        order = [p for p in order if p != "gemini"]
    if not _openrouter_configured():
        order = [p for p in order if p != "openrouter"]
    if not _nvidia_configured():
        order = [p for p in order if p != "nvidia"]
    if _ollama_breaker_open():
        order = [p for p in order if p != "ollama"] or ["groq"]
    return order


# ===========================================================================
# Public entry point
# ===========================================================================
#: The model id that last answered, for the providers that walk a list.
_answered_model: dict[str, str] = {}


def _log_answer(provider: str, model_id: str, t0: float, stream: bool) -> None:
    """One line per answered call: which provider, which model, how long.

    WP-4.8 run 000541: eight Groq 429s, but no line said which provider had
    answered any turn, so a latency number could not be tied to a provider.
    For a stream the time is to the first word (_reject_empty waits for it).
    """
    ms = (time.perf_counter() - t0) * 1000.0
    kind = "first word" if stream else "whole reply"
    print(f"[LLM] {provider} answered model={model_id} {ms:.0f} ms ({kind})", flush=True)


_REASONING_EFFORTS = ("none", "default", "low", "medium", "high")
_bad_effort_warned: set[str] = set()


def _effort_flag(flag: str) -> str:
    """The flag's effort, or "" when it is unset or unknown (reported once)."""
    effort = os.getenv(flag, "").strip().lower()
    if effort in _REASONING_EFFORTS:
        return effort
    if effort and effort not in _bad_effort_warned:
        _bad_effort_warned.add(effort)
        print(f"[ROUTER] {flag}={effort!r} is not one of "
              f"{', '.join(_REASONING_EFFORTS)} — ignored.", flush=True)
    return ""


def _purpose_overrides(purpose: str | None) -> dict[str, dict]:
    """provider -> extra kwargs for this one call; {} unless the purpose's flags are set.

    "classify" (sprint batch 1, P4). classify_intent returns ~40 tokens of
    routing JSON, and in WP-4.8 run 000541 it still took 1758 ms p50 on the
    same thinking models as the reply. Each flag is read on every call:

      JARVIS_CLASSIFY_GEMINI_MODEL      a Gemini id for classify only. F-44
                                        measured that a non-thinking flash-lite
                                        answers the classify shape at once.
      JARVIS_CLASSIFY_GROQ_MODEL        a Groq id for classify only
      JARVIS_CLASSIFY_REASONING_EFFORT  none/default/low/medium/high, sent only
                                        to a Groq gpt-oss model

    "reply" is the turn's spoken answer. One flag:

      JARVIS_REPLY_REASONING_EFFORT     as above, for GROQ_MODEL when it is a
                                        gpt-oss model. Run 004205: these think
                                        before the first word of every reply.

    With none set, the call is exactly what it was. No id is written here:
    model ids rot (see GEMINI_MODEL). The local leg is never overridden.
    """
    if purpose == "reply":
        effort = _effort_flag("JARVIS_REPLY_REASONING_EFFORT")
        if effort and GROQ_MODEL.startswith(_GROQ_REASONING_FAMILIES):
            return {"groq": {"reasoning_effort": effort}}
        return {}
    if purpose != "classify":
        return {}
    out: dict[str, dict] = {}
    gemini_id = os.getenv("JARVIS_CLASSIFY_GEMINI_MODEL", "").strip()
    if gemini_id:
        out["gemini"] = {"model": gemini_id}
    groq: dict = {}
    groq_id = os.getenv("JARVIS_CLASSIFY_GROQ_MODEL", "").strip()
    if groq_id:
        groq["model"] = groq_id
    effort = _effort_flag("JARVIS_CLASSIFY_REASONING_EFFORT")
    if effort:
        groq["reasoning_effort"] = effort
    if groq:
        out["groq"] = groq
    return out


def universal_llm_call(
    messages: list,
    temperature: float = 0.6,
    max_tokens: int = 150,
    stream: bool = False,
    json_mode: bool = False,
    timeout: float = 45.0,
    complexity: str = "standard",
    model: str | None = None,
    trip_breaker: bool = True,
    purpose: str | None = None,
):
    """
    Route an LLM call through the configured provider chain (local-first by default).
    Falls through to the next provider on any failure; returns a graceful sentinel if
    every provider fails so callers never crash.

    trip_breaker=False is for BACKGROUND callers (2026-12-22): their failures do
    not open the shared circuit breakers, which the owner's own turns depend on.
    An already-open breaker is still honoured. On desk-20261222-001004.log one
    16-token background urgency check timed out on Gemini and opened its breaker
    for 180 s, taking Gemini away from his turns.

    purpose="classify" or "reply" applies that purpose's flags
    (_purpose_overrides). A provider answering under an override does not open
    its shared breaker when it fails: a bad classify-only id must not take the
    provider away from the reply.

    `timeout` is a wall clock for the WHOLE call: every cloud provider tried and,
    for a stream, its last chunk (run 020631). Local Ollama keeps its own limit
    and does not use the cloud's time up. A stream comes back as an LLMStream.
    """
    providers = _route_order(complexity, model, messages, max_tokens)
    overrides = _purpose_overrides(purpose)

    # Skip cloud providers whose breaker is open — but NEVER return an empty
    # chain. If every provider is tripped, the least-bad move is to try the first
    # one anyway: a slow answer beats the sentinel, and a provider that recovered
    # inside its cooldown is only discovered by asking.
    usable = [n for n in providers if n == "ollama" or not _cloud_breaker_open(n)]
    if usable and usable != providers:
        skipped = [n for n in providers if n not in usable]
        print(f"[ROUTER] skipping {', '.join(skipped)} — breaker open.", flush=True)
    providers = usable or providers

    last_err: Exception | None = None
    cloud_ends: float | None = None     # the caller's clock, from the first cloud provider

    def _ask(name: str, limit: float):
        """One provider's answer. Runs on the provider call's own thread."""
        ov = overrides.get(name, {})
        if name == "ollama":
            return _call_ollama(messages, temperature, max_tokens, stream, json_mode, model, limit)
        if name == "gemini":
            return _reject_empty(name, _call_gemini(
                messages, temperature, max_tokens, stream, json_mode, limit, **ov), stream)
        if name == "openrouter":
            return _reject_empty(name, _call_openrouter(
                messages, temperature, max_tokens, stream, json_mode, limit), stream)
        if name == "nvidia":
            return _reject_empty(name, _call_nvidia(
                messages, temperature, max_tokens, stream, json_mode, limit), stream)
        return _reject_empty(name, _call_groq(
            messages, temperature, max_tokens, stream, json_mode, limit, **ov), stream)

    for name in providers:
        _t0 = time.perf_counter()
        try:
            if name == "ollama":
                # local streaming gets a slightly longer ceiling than a single sync call
                limit, ends = LOCAL_TIMEOUT if not stream else max(LOCAL_TIMEOUT, 60.0), None
            else:
                left = timeout if cloud_ends is None else cloud_ends - time.monotonic()
                cloud_ends = cloud_ends or time.monotonic() + timeout
                limit, ends = _leg_limit(left, name == providers[-1], stream), cloud_ends
                if limit <= 0:
                    raise LLMDeadline(f"{name} not asked: the call timed out after {timeout:g} s")
            out = _bounded(name, functools.partial(_ask, name, limit), limit, ends)
            if name == "ollama":
                _reset_ollama_breaker()  # local answered — keep using it
                if _local_probe["state"] == "down":
                    _local_probe["at"] = 0.0   # it answered: the cached "down" is wrong
                answered = model or LOCAL_MODEL
            else:
                _reset_cloud_breaker(name)
                answered = (_answered_model.get(name, "?") if name in ("openrouter", "nvidia")
                            else overrides.get(name, {}).get(
                                "model", GEMINI_MODEL if name == "gemini" else GROQ_MODEL))
            _log_answer(name, answered, _t0, stream)
            return out
        except Exception as e:
            last_err = e
            if not trip_breaker or name in overrides:
                pass                    # a background or override call's failure is its own
            elif name == "ollama":
                # Open the breaker so the NEXT calls skip the slow/dead local route.
                _trip_ollama_breaker(e)
            else:
                _trip_cloud_breaker(name, e)
            print(
                f"[ROUTER] '{name}' route failed ({type(e).__name__}: {e}). "
                f"{'Escalating to next provider…' if providers[-1] != name else 'No providers left.'}",
                flush=True,
            )
            continue

    # Every provider failed — degrade gracefully.
    print(f"[ROUTER] FATAL: all providers exhausted (last error: {last_err}).", flush=True)
    if not stream:
        # HONEST FAILURE: do NOT return '{"actions": []}' in json_mode. Downstream
        # that parses to "zero actions" and gets narrated as "Done, Sir" — a silent
        # false success on a hard provider outage (the classic "it said it did it
        # but nothing happened"). Return a plain, honest failure line in BOTH modes;
        # the parse spine finds no action in it and speaks it verbatim, and any
        # json.loads() caller falls through its own except to a safe default.
        return "My reasoning core is unreachable at the moment, Sir — every AI provider is offline."

    def _err_gen():
        yield "Local AI cortex is offline, Sir."
    return _err_gen()


# ===========================================================================
# Provider: LOCAL OLLAMA
# ===========================================================================
def _call_ollama(messages, temperature, max_tokens, stream, json_mode, model, timeout):
    msgs = messages
    # Never mutate the caller's list/dicts (they're shared with working memory).
    if json_mode and msgs and msgs[-1].get("role") == "user":
        msgs = msgs[:-1] + [{
            "role": "user",
            "content": msgs[-1].get("content", "") + "\n\nRespond ONLY with valid JSON. No other text.",
        }]

    payload = {
        "model": model or LOCAL_MODEL,
        "messages": msgs,
        # num_ctx is sent on EVERY local request, and always the same value: a
        # request with a different context makes Ollama reload the model.
        "options": {"temperature": temperature, "num_predict": max_tokens,
                    "num_ctx": LOCAL_NUM_CTX},
        "keep_alive": LOCAL_KEEP_ALIVE,
        "stream": stream,
    }
    if json_mode:
        payload["format"] = "json"

    if not stream:
        resp = requests.post(OLLAMA_URL, json=payload, timeout=timeout)
        resp.raise_for_status()
        content = resp.json().get("message", {}).get("content", "").strip()
        if not content:
            # Ollama can answer HTTP 200 with an EMPTY message (model still
            # loading, num_predict starvation, an OOM-killed generation). Handing
            # "" back reads downstream as "no answer / zero actions" and gets
            # narrated as a false "Done, Sir" — raise so universal_llm_call trips
            # the breaker and escalates to a cloud provider instead of succeeding
            # silently with nothing.
            raise RuntimeError("ollama returned an empty 200 response")
        return content

    # Streaming: eagerly pull the first chunk so a connection failure raises HERE
    # (inside the try in universal_llm_call) and triggers cloud escalation.
    def _gen():
        with requests.post(OLLAMA_URL, json=payload, stream=True, timeout=timeout) as r:
            r.raise_for_status()
            for line in r.iter_lines():
                if not line:
                    continue
                data = json.loads(line)
                content = data.get("message", {}).get("content", "")
                if content:
                    yield content

    g = _gen()
    first = next(g, "")
    if not first:
        # empty 200 stream (same failure modes as the non-stream path) — escalate
        # rather than hand back a silently-empty generator. This raises inside
        # universal_llm_call's try, so the breaker trips and cloud takes over.
        raise RuntimeError("ollama returned an empty 200 stream")
    return _ChunkStream(first, g)


# ===========================================================================
# Provider: GROQ CLOUD (escalation / fallback)
# ===========================================================================
#: Groq accepts `reasoning_format` only on models that reason. Measured session 4:
#: `allam-2-7b` answers 400 "`reasoning_format` is not supported with this model",
#: so this is sent per-model rather than always. `hidden` drops the reasoning from
#: the response entirely — identical content, and 0.6s instead of 1.0s on
#: gpt-oss-20b, because none of it is serialised back.
_GROQ_REASONING_FAMILIES = ("openai/gpt-oss",)


def _groq_reasoning_kwargs(model: str) -> dict:
    return ({"reasoning_format": "hidden"}
            if model.startswith(_GROQ_REASONING_FAMILIES) else {})


def _groq_create(kwargs: dict):
    """One Groq request through the key rotation; a deadline drops the client in use."""
    def _once(client):
        _using(drop_client, client)
        return client.chat.completions.create(**kwargs)
    return run_with_key_rotation(_once)


def _call_groq(messages, temperature, max_tokens, stream, json_mode, timeout,
               model=None, reasoning_effort=None):
    """`model` / `reasoning_effort` come only from a purpose override."""
    model_id = model or GROQ_MODEL
    reasoning = dict(_groq_reasoning_kwargs(model_id))
    if reasoning_effort and model_id.startswith(_GROQ_REASONING_FAMILIES):
        reasoning["reasoning_effort"] = reasoning_effort
    if not stream:
        kwargs = {
            "model": model_id,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "timeout": timeout,
            **reasoning,
        }
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        return _groq_create(kwargs).choices[0].message.content.strip()

    kwargs = {
        "model": model_id,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": True,
        "timeout": timeout,
        **reasoning,
    }

    def _gen():
        completion_stream = _groq_create(kwargs)
        try:
            for chunk in completion_stream:
                yield (chunk.choices[0].delta.content or "") if chunk.choices else ""
        finally:
            _close_quietly(completion_stream)   # the SDK closes only a stream read to its end

    g = _gen()
    return _ChunkStream(next(g, ""), g)  # next() sends the request; raises on auth/rate errors


# ===========================================================================
# Provider: GEMINI CLOUD (separate-quota fallback, key rotation)
# ===========================================================================
# Phase 5: keys live in separate Google projects, so rotating on quota/auth
# errors multiplies free-tier headroom (mirrors groq_key_manager's approach).
_gemini_key_idx = 0


def _import_genai():
    import warnings
    warnings.filterwarnings("ignore", category=FutureWarning, module="google.generativeai")
    import google.generativeai as genai
    return genai


# Keys the provider has told us are not keys at all. A revoked key never
# recovers inside one process, so re-offering it every call buys a guaranteed
# round-trip of nothing. Live-gate F-36: key #5 of 5 was revoked and was still
# being tried on every single call.
_gemini_dead_keys: set[int] = set()

# When every live key reports quota, the leg is out until the window resets.
# Live-gate F-36: the four working keys share ONE bucket — their retry-after
# values counted down in step from a single reset instant, which is what a
# shared quota looks like from outside. The docstring above says rotation
# "multiplies free-tier headroom"; measured, it multiplies latency. Until the
# window turns over, escalate on the FIRST call instead of paying five
# round-trips to learn the same thing again.
_gemini_cooldown_until: float = 0.0
_GEMINI_COOLDOWN_DEFAULT_S = float(os.getenv("GEMINI_QUOTA_COOLDOWN_S", "60"))


def _is_quota_error(err: Exception) -> bool:
    name = type(err).__name__
    text = str(err).lower()
    return name == "ResourceExhausted" or "429" in text or "quota" in text


def _is_deadline_error(err: Exception) -> bool:
    """True when the call ran out of time rather than being refused."""
    text = str(err).lower()
    return (type(err).__name__ in ("DeadlineExceeded", "Timeout", "ReadTimeout",
                                   "ConnectTimeout", "TimeoutError")
            or "deadline exceeded" in text or "deadline expired" in text
            or text.startswith("504"))


def _is_dead_key_error(err: Exception) -> bool:
    """True when the provider rejected the CREDENTIAL, not the request."""
    text = str(err).lower()
    return ("api_key_invalid" in text
            or "api key not valid" in text
            or type(err).__name__ in ("Unauthenticated", "PermissionDenied"))


def _quota_retry_seconds(err: Exception) -> float:
    """Seconds Google asked us to wait, when it says so."""
    import re as _re
    m = _re.search(r"retry in ([0-9]+(?:\.[0-9]+)?)", str(err), _re.IGNORECASE)
    if m:
        try:
            return min(float(m.group(1)) + 1.0, 300.0)
        except ValueError:
            pass
    return _GEMINI_COOLDOWN_DEFAULT_S


# ── Gemini clients: one per key, built under one lock ──────────────────────
# `genai.configure()` is process-global, and it empties the SDK's client cache
# (google/generativeai/client.py:222). It ran on every attempt, so every Gemini
# call rebuilt its transport. A GenerativeModel also binds its client lazily,
# on its first generate_content (generative_models.py:316): with two threads on
# two keys, one call could configure between the other's configure and its
# request, and the request then went out on the wrong key.
#
# Now a key's client is built once, under _gemini_lock, and configure() runs
# only then, and only when the configured key actually changes. Each model is
# bound to its key's client inside the lock, so a later configure() for
# another key cannot reach it. Models are reused per (key, model, prompt,
# config), bounded at _GEMINI_MODEL_CACHE.
_gemini_lock = threading.Lock()
_gemini_tls = threading.local()           # .key = the key of this thread's attempt
_gemini_configured_for: tuple | None = None   # (genai, key) configure() last ran with
_gemini_clients: dict = {}                # (id(genai), key) -> (genai, client)
_gemini_models: "OrderedDict[tuple, tuple]" = OrderedDict()
_GEMINI_MODEL_CACHE = 32


def _genai_client_module(genai):
    """google.generativeai.client (the package does not expose it as an
    attribute), or a fake's own `client`; None when there is neither."""
    name = getattr(genai, "__name__", "")
    if isinstance(name, str) and name.startswith("google.generativeai"):
        import importlib
        try:
            return importlib.import_module("google.generativeai.client")
        except Exception:  # noqa: BLE001 -- fall back to the lazy client
            return None
    return getattr(genai, "client", None)


def _gemini_client_for(genai, key):
    """`key`'s generative client, built on first use. Caller holds _gemini_lock.
    None when this genai has no client module (a test fake)."""
    global _gemini_configured_for
    hit = _gemini_clients.get((id(genai), key))
    if hit is not None:
        return hit[1]
    if not (_gemini_configured_for and _gemini_configured_for[0] is genai
            and _gemini_configured_for[1] == key):
        genai.configure(api_key=key)
        _gemini_configured_for = (genai, key)
    maker = getattr(_genai_client_module(genai), "get_default_generative_client", None)
    if maker is None:
        return None
    client = maker()
    _gemini_clients[(id(genai), key)] = (genai, client)
    return client


def _gemini_model(genai, model_name: str, **kw):
    """A GenerativeModel for this thread's rotation key, bound to that key's client."""
    key = getattr(_gemini_tls, "key", None)
    if key is None:
        return genai.GenerativeModel(model_name, **kw)
    mk = (id(genai), key, model_name, json.dumps(kw, sort_keys=True, default=str))
    with _gemini_lock:
        hit = _gemini_models.get(mk)
        if hit is not None:
            _gemini_models.move_to_end(mk)
            return hit[1]
        client = _gemini_client_for(genai, key)
        model_obj = genai.GenerativeModel(model_name, **kw)
        if client is None:
            return model_obj            # no client to bind: not cached either
        model_obj._client = client      # bound now, before any other key is configured
        _gemini_models[mk] = (genai, model_obj)
        while len(_gemini_models) > _GEMINI_MODEL_CACHE:
            _gemini_models.popitem(last=False)
        return model_obj


def _drop_gemini_client(key: str) -> None:
    """Forget `key`'s client and models after a call on it passed its deadline."""
    global _gemini_configured_for
    if not _gemini_lock.acquire(timeout=1.0):
        return                          # the stuck call holds it: nothing to drop safely
    try:
        for cache in (_gemini_clients, _gemini_models):
            for k in [k for k in cache if k[1] == key]:
                del cache[k]
        if _gemini_configured_for and _gemini_configured_for[1] == key:
            _gemini_configured_for = None       # the SDK keeps its own copy until configured again
    finally:
        _gemini_lock.release()


def _run_with_gemini_rotation(fn):
    """Run fn(genai) trying each configured Gemini key, starting from the last
    one that worked. Rotates on PROVIDER errors (quota, auth, transient);
    raises the last error only when every key failed so the router escalates.

    Two things it deliberately does NOT rotate on (live-gate F-17):
    a deterministic client-side error, which every key will reproduce
    identically, and a key the provider has already called invalid.
    """
    global _gemini_key_idx, _gemini_cooldown_until
    keys = _gemini_keys()
    if not keys:
        raise RuntimeError("No Gemini keys configured (GEMINI_API_KEYS / GEMINI_API_KEY)")

    now = time.monotonic()
    if now < _gemini_cooldown_until:
        raise RuntimeError(
            f"Gemini quota cooldown — every key reported 429; "
            f"{_gemini_cooldown_until - now:.0f}s left in the window"
        )

    genai = _import_genai()
    live = [i for i in range(len(keys)) if i not in _gemini_dead_keys]
    if not live:
        raise RuntimeError(
            f"All {len(keys)} Gemini key(s) were rejected as invalid by the provider"
        )

    last_err: Exception | None = None
    quota_failures = 0
    tried = 0
    # Start from the last key that worked, if it is still live.
    start = live.index(_gemini_key_idx) if _gemini_key_idx in live else 0
    prev_key = getattr(_gemini_tls, "key", None)
    for offset in range(len(live)):
        idx = live[(start + offset) % len(live)]
        tried += 1
        # This attempt's key, for _gemini_model on this thread. configure() is
        # process-global and is no longer called once per attempt: it runs only
        # when a key's client is first built (_gemini_client_for).
        _gemini_tls.key = keys[idx]
        _using(_drop_gemini_client, keys[idx])
        try:
            result = fn(genai)
            _gemini_key_idx = idx  # sticky: keep using the key that worked
            return result
        except (TypeError, ValueError) as e:
            # F-17: a client-side bug. Five keys produced five identical
            # "contents must not be empty" failures and the log read as five
            # dead keys — the payload was wrong and no key could have helped.
            print(f"[ROUTER] Gemini call is malformed ({type(e).__name__}: {e}) "
                  f"— not a key problem, not rotating.", flush=True)
            raise
        except Exception as e:  # noqa: BLE001
            last_err = e
            if _is_dead_key_error(e):
                _gemini_dead_keys.add(idx)
                print(f"[ROUTER] Gemini key #{idx + 1}/{len(keys)} REVOKED by the "
                      f"provider — dropped for this process.", flush=True)
                continue
            if _is_quota_error(e):
                quota_failures += 1
            if _is_deadline_error(e):
                # 2026-11-15, first live desk run: the boot briefing waited out
                # FOUR consecutive DeadlineExceeded, one per key, and the HUD sat
                # on "BOOTING" for over a minute. A deadline is the request or
                # the service being slow; the keys share one project, so the
                # next key waits out the same deadline. Escalate after the first.
                print(f"[ROUTER] Gemini key #{idx + 1}/{len(keys)} timed out "
                      f"({type(e).__name__}) — a timeout is not a key problem, "
                      f"not rotating.", flush=True)
                raise
            print(f"[ROUTER] Gemini key #{idx + 1}/{len(keys)} failed "
                  f"({type(e).__name__}) — rotating.", flush=True)
        finally:
            _gemini_tls.key = prev_key

    if quota_failures and quota_failures == tried:
        wait = _quota_retry_seconds(last_err) if last_err else _GEMINI_COOLDOWN_DEFAULT_S
        _gemini_cooldown_until = time.monotonic() + wait
        print(f"[ROUTER] Every live Gemini key is quota-limited — the leg is "
              f"shared-bucket, not per-key. Cooling down {wait:.0f}s.", flush=True)

    raise last_err  # type: ignore[misc]


#: What to send when a caller's whole prompt was system text. Gemini rejects an
#: empty `contents` outright, so SOMETHING has to occupy the user turn; this
#: says only "do the thing you were just told to do" and adds no instruction of
#: its own, because anything with content in it would silently edit prompts
#: written for four different call sites.
_GEMINI_SYSTEM_ONLY_NUDGE = "Proceed."


def _split_messages_for_gemini(messages):
    """OpenAI-style messages → (system_instruction, Gemini contents).

    Gemini takes system text separately and uses roles 'user'/'model'.

    Live-gate finding F-17. Hoisting system text out is correct — and when the
    caller passed NOTHING ELSE, it left `contents` empty and the SDK raised
    "contents must not be empty" on every key in the pool. Four call sites do
    exactly that (`brain.py` synthesis ×2, the briefing, and episodic-memory
    summarisation), so the separate-quota fallback was permanently dead on the
    four paths that most needed a second provider — invisibly, because the
    cascade just answered from the next one down.
    """
    system_parts, contents = [], []
    for m in messages:
        role = m.get("role")
        content = m.get("content", "") or ""
        if role == "system":
            system_parts.append(content)
        elif role == "assistant":
            contents.append({"role": "model", "parts": [content]})
        else:  # user (and any unknown role) maps to user
            contents.append({"role": "user", "parts": [content]})
    system_instruction = "\n\n".join(p for p in system_parts if p) or None
    if not contents and system_instruction:
        contents.append({"role": "user", "parts": [_GEMINI_SYSTEM_ONLY_NUDGE]})
    return system_instruction, contents


def _call_gemini(messages, temperature, max_tokens, stream, json_mode, timeout,
                 model=None):
    """`model` comes only from a purpose override (classify)."""
    system_instruction, contents = _split_messages_for_gemini(messages)
    model_id = model or GEMINI_MODEL

    gen_cfg = {"temperature": temperature, "max_output_tokens": max_tokens}
    if json_mode:
        gen_cfg["response_mime_type"] = "application/json"

    req_opts = {"timeout": timeout}

    if not stream:
        def _once(genai):
            model_obj = _gemini_model(
                genai, model_id, system_instruction=system_instruction, generation_config=gen_cfg
            )
            resp = model_obj.generate_content(contents, request_options=req_opts)
            return (resp.text or "").strip()
        return _run_with_gemini_rotation(_once)

    def _start(genai):
        model_obj = _gemini_model(
            genai, model_id, system_instruction=system_instruction, generation_config=gen_cfg
        )
        reply = model_obj.generate_content(contents, stream=True, request_options=req_opts)
        it = iter(reply)
        # Pull the first chunk INSIDE the rotation so auth/quota errors rotate keys.
        return next(it, None), it, getattr(reply, "_iterator", None)

    first_chunk, rest, call = _run_with_gemini_rotation(_start)

    def _gen():
        try:
            if first_chunk is not None:
                yield getattr(first_chunk, "text", "") or ""
            for chunk in rest:
                yield getattr(chunk, "text", "") or ""
        finally:
            cancel = getattr(call, "cancel", None)      # this SDK's word for close
            if callable(cancel):
                cancel()
    return _gen()


# ===========================================================================
# Provider: OPENROUTER (aggregator safety net — :free models, daily cap)
# ===========================================================================
OPENROUTER_URL = os.getenv("OPENROUTER_URL", "https://openrouter.ai/api/v1/chat/completions")
# Individual :free models get rate-limited upstream or retired without notice,
# so the provider walks this list (comma-separated, env-overridable) in order.
#
# RE-VERIFIED 2026-08-15 against the live catalogue, and THREE OF THE FOUR WERE
# GONE: `openai/gpt-oss-120b:free`, `qwen/qwen3-next-80b-a3b-instruct:free` and
# `meta-llama/llama-3.3-70b-instruct:free` no longer exist as `:free` variants —
# the paid base ids do, which is why a casual look says they are fine. Only the
# nemotron tail survived. This is the LAST leg of the cascade, so a dead list
# here is invisible until Groq and Gemini have both already failed.
#
# Every id below was confirmed present AND answered a real request on this
# account today. The `:free` suffix is mandatory: the account is free-tier, so a
# paid id fails at request time rather than at start-up.
OPENROUTER_MODELS = [m.strip() for m in os.getenv(
    "OPENROUTER_MODELS",
    # Re-checked against the LIVE catalogue 2026-11-16: `openai/gpt-oss-20b:free`
    # and `nvidia/nemotron-nano-9b-v2:free` are gone from it; these four answered.
    "nvidia/nemotron-3.5-lightning:free,"      # 1M context, quick
    "nvidia/nemotron-3-ultra-550b-a55b:free,"  # 550B MoE, ~2 s
    "google/gemma-4-31b-it:free,"              # different vendor (429s under load)
    "google/gemma-4-26b-a4b-it:free",
).split(",") if m.strip()]


def _call_openrouter(messages, temperature, max_tokens, stream, json_mode, timeout):
    """OpenAI-compatible HTTP call to OpenRouter (no SDK dependency), trying
    each configured :free model until one answers."""
    last_err: Exception | None = None
    for m in OPENROUTER_MODELS:
        try:
            out = _call_openrouter_model(m, messages, temperature, max_tokens,
                                         stream, json_mode, timeout)
            _answered_model["openrouter"] = m
            return out
        except Exception as e:  # noqa: BLE001
            last_err = e
            print(f"[ROUTER] OpenRouter model '{m}' failed "
                  f"({type(e).__name__}) — trying next free model.", flush=True)
    raise last_err or RuntimeError("no OpenRouter models configured")


def _call_openrouter_model(model, messages, temperature, max_tokens, stream, json_mode, timeout):
    key = os.getenv("OPENROUTER_API_KEY", "").strip()
    if not key:
        raise RuntimeError("OPENROUTER_API_KEY not set")

    msgs = messages
    if json_mode and msgs and msgs[-1].get("role") == "user":
        # Not every :free model honours response_format — belt and braces.
        msgs = msgs[:-1] + [{
            "role": "user",
            "content": msgs[-1].get("content", "") + "\n\nRespond ONLY with valid JSON. No other text.",
        }]

    payload = {
        "model": model,
        "messages": msgs,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": stream,
        # Session 4: this is the leg that spoke a monologue out loud in the room.
        # OpenRouter's own parameter, measured on nemotron-3.5-lightning: the
        # reasoning field comes back empty, the content is identical, and the call
        # took 15s instead of 45s because thousands of thinking characters are no
        # longer generated for a caller that discards them.
        "reasoning": {"exclude": True},
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        # Optional attribution headers OpenRouter recommends.
        "X-Title": "JARVIS",
    }

    if not stream:
        resp = requests.post(OPENROUTER_URL, json=payload, headers=headers, timeout=timeout)
        resp.raise_for_status()
        data = resp.json()
        if "error" in data:
            raise RuntimeError(f"OpenRouter error: {data['error']}")
        return (data["choices"][0]["message"]["content"] or "").strip()

    def _gen():
        with requests.post(OPENROUTER_URL, json=payload, headers=headers,
                           stream=True, timeout=timeout) as r:
            r.raise_for_status()
            for line in r.iter_lines():
                if not line:
                    continue
                text = line.decode("utf-8", errors="replace")
                if not text.startswith("data: "):
                    continue
                chunk = text[6:].strip()
                if chunk == "[DONE]":
                    break
                try:
                    delta = json.loads(chunk)["choices"][0]["delta"].get("content") or ""
                except Exception:
                    continue
                if delta:
                    yield delta

    g = _gen()
    first = next(g, "")  # triggers the request; raises on auth/limit errors → escalate
    if not first.strip():
        # F-79: an empty stream is an empty answer arriving slowly. Ollama has
        # raised here since G5.7; this leg returned nothing and ended the cascade.
        g.close()
        raise RuntimeError("openrouter returned an empty 200 stream")
    return _ChunkStream(first, g)


# ===========================================================================
# NVIDIA NIM (build.nvidia.com) — added 2026-08-29
# ===========================================================================
# OpenAI-compatible, so this is the OpenRouter shape with a different URL, key
# and model id. Three things about it are NOT the same, and each one is a defect
# this project has already paid for once:
#
# **1. It thinks by default.** NVIDIA's own sample passes
# `chat_template_kwargs={"enable_thinking": True}` and reads a `reasoning_content`
# stream. F-48 and F-49 are what that costs here: reasoning shares the output
# budget with the answer, so the desk spoke prefixes ("It is", "System load is"),
# and one leg read a model's private monologue out loud in the room. So thinking
# is **off** by default and `JARVIS_NVIDIA_THINKING=1` turns it back on for
# someone who wants it deliberately.
#
# **2. It is a free tier with its own quota**, which is the actual argument for
# adding it: OpenRouter's free cap is shared across every `:free` id, and Gemini's
# is 20 requests a DAY per project (F-70). A fourth independent bucket is worth
# more here than a faster model on a bucket that is already empty.
#
# **3. MEASURED on 2026-08-29, the same way the OpenRouter tool list was** -
# real requests, a six-tool shelf with close neighbours, from this machine:
#
#   nemotron-3-ultra-550b-a55b   4/4   1.1-15s, highly variable
#   nemotron-3-nano-30b-a3b      3/4   median 0.6s
#
# Ultra got every case right, including the two that matter most: it passed
# "VS Code" through VERBATIM (the OpenRouter lightning model invented "code" for
# the same sentence) and it called **nothing at all** for "tell me a joke". Nano
# is seven times faster and searched the web for the joke - the invent-an-action
# failure, which is why both lists here are ordered by CORRECTNESS, NOT SPEED.
#
# **The free tier returns intermittent HTTP 500s** - one in three on a repeated
# identical request, answering correctly on the retries. That is what the model
# walk below is for, and it is worth knowing before this leg is trusted with
# anything time-critical.
#
# **The "5x faster than Claude and ChatGPT" figure that prompted this is an
# Instagram post** and appears nowhere on NVIDIA's page, which makes no latency
# claim at all. A plain chat turn measured 1.1s here, which is genuinely quick -
# and 15s on another call of the identical request.
NVIDIA_URL = os.getenv(
    "NVIDIA_URL", "https://integrate.api.nvidia.com/v1/chat/completions")

# Walked in order, like OPENROUTER_MODELS. Ultra first because it is the one the
# catalogue calls agentic; nano is a small, quick tail for when Ultra is busy.
# Both ids were CHECKED against the live catalogue on 2026-08-29, and the first
# draft of this list was wrong: `nvidia/nemotron-nano-9b-v2` is an OpenRouter id
# and does not exist on NIM at all. An id assumed to transfer between providers
# is precisely the rot ladder item 0.3 exists to catch, and the boot preflight
# caught it within a minute of the key being set.
NVIDIA_MODELS = [m.strip() for m in os.getenv(
    "NVIDIA_MODELS",
    "nvidia/nemotron-3-ultra-550b-a55b,"       # 561B MoE, 1M context, 4/4 tools
    # 2026-11-16: `nemotron-3-nano-30b-a3b` left the NIM catalogue; this replaces it.
    "nvidia/nemotron-3.5-lightning-30b-a3b",   # 30B MoE, ~0.4s, quick tail
).split(",") if m.strip()]

# Off by default. See point 1 above - this is F-49's guard at the request, before
# a monologue is ever generated, rather than a strip after it arrives.
NVIDIA_THINKING = os.getenv("JARVIS_NVIDIA_THINKING", "0").strip() == "1"

# Tool-capable NIM ids, kept SEPARATE from the chat list for the same reason the
# OpenRouter pair are separate: plenty of good chat models reject `tools`
# outright, and discovering that inside an agent loop is a failure halfway
# through a task rather than at the door.
# Ultra FIRST despite being the slower of the two, and that is the same trade the
# OpenRouter list already records: this leg only ever runs once Groq and Gemini
# have both failed, so it is reached in a degraded state where a wrong action
# costs more than a slow one. Nano is kept as a tail rather than dropped - the
# free tier 500s intermittently, and one model with no fallback is not a cascade.
NVIDIA_TOOL_MODELS = [m.strip() for m in os.getenv(
    "NVIDIA_TOOL_MODELS",
    "nvidia/nemotron-3-ultra-550b-a55b,"       # 4/4 - verbatim args, and called
                                               # nothing when nothing fitted
    "nvidia/nemotron-3.5-lightning-30b-a3b",   # (2026-11-16 swap) - the old nano
                                               # id is gone; the old one searched the web for
                                               # "tell me a joke"; fast last resort
).split(",") if m.strip()]


def _nvidia_payload(model, messages, temperature, max_tokens, stream, json_mode):
    payload = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": stream,
        # NVIDIA's own knob. Sent explicitly either way rather than omitted: the
        # server-side default is ON, and relying on a default we do not control
        # is how the budget findings happened in the first place.
        "chat_template_kwargs": {"enable_thinking": NVIDIA_THINKING},
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    return payload


def _call_nvidia(messages, temperature, max_tokens, stream, json_mode, timeout):
    """Try each configured NIM model until one answers."""
    last_err: Exception | None = None
    for m in NVIDIA_MODELS:
        try:
            out = _call_nvidia_model(m, messages, temperature, max_tokens,
                                     stream, json_mode, timeout)
            _answered_model["nvidia"] = m
            return out
        except Exception as e:  # noqa: BLE001
            last_err = e
            # The status code says WHICH failure (400 bad request vs 429 vs 5xx);
            # the bare type name did not (desk-20261222-001004.log:214).
            status = getattr(getattr(e, "response", None), "status_code", None)
            what = f"{type(e).__name__} {status}" if status else type(e).__name__
            print(f"[ROUTER] NVIDIA model '{m}' failed "
                  f"({what}) — trying next.", flush=True)
    raise last_err or RuntimeError("no NVIDIA models configured")


def _call_nvidia_model(model, messages, temperature, max_tokens, stream,
                       json_mode, timeout):
    key = os.getenv("NVIDIA_API_KEY", "").strip()
    if not key:
        raise RuntimeError("NVIDIA_API_KEY not set")

    msgs = messages
    if json_mode and msgs and msgs[-1].get("role") == "user":
        # Same belt-and-braces as OpenRouter: `response_format` is honoured
        # unevenly across NIM models, and a JSON caller that gets prose parses to
        # "zero actions", which is narrated as success.
        msgs = msgs[:-1] + [{
            "role": "user",
            "content": msgs[-1].get("content", "") + "\n\nRespond ONLY with valid JSON. No other text.",
        }]

    payload = _nvidia_payload(model, msgs, temperature, max_tokens, stream, json_mode)
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}

    if not stream:
        resp = requests.post(NVIDIA_URL, json=payload, headers=headers, timeout=timeout)
        resp.raise_for_status()
        data = resp.json()
        if "error" in data:
            raise RuntimeError(f"NVIDIA error: {data['error']}")
        return (data["choices"][0]["message"]["content"] or "").strip()

    def _gen():
        with requests.post(NVIDIA_URL, json=payload, headers=headers,
                           stream=True, timeout=timeout) as r:
            r.raise_for_status()
            for line in r.iter_lines():
                if not line:
                    continue
                text = line.decode("utf-8", errors="replace")
                if not text.startswith("data: "):
                    continue
                chunk = text[6:].strip()
                if chunk == "[DONE]":
                    break
                try:
                    delta = json.loads(chunk)["choices"][0]["delta"]
                except Exception:
                    continue
                # `reasoning_content` is read and DISCARDED on purpose. With
                # thinking off it should never arrive; if a model ignores the
                # flag, the monologue still must not reach `content` and be
                # spoken. F-49 is why this is explicit rather than incidental.
                piece = delta.get("content") or ""
                if piece:
                    yield piece

    g = _gen()
    first = next(g, "")  # triggers the request; raises on auth/limit errors
    if not first.strip():
        g.close()
        raise RuntimeError("nvidia returned an empty 200 stream")  # F-79
    return _ChunkStream(first, g)


# ===========================================================================
# TOOL CALLING (agentic core, phase 1) — roadmap §5 Tier C #12
# ===========================================================================
# `universal_llm_call` is text-only: `_call_groq` posts `messages` with no
# `tools`, so there was no way to run an agent loop through the router at all.
# This is its sibling. Differences that matter:
#
#   * Ollama is EXCLUDED. Tool-calling on the 17GB CPU box is slow and
#     unreliable, and a hallucinated tool call is worse than a slow sentence.
#   * No streaming. A tool call is only actionable once complete.
#   * Failure is EXPLICIT (`ToolTurn.ok is False`), never an empty success — the
#     same rule the ollama empty-200 fix established.
#   * Every provider answer goes through modules/tool_calls.normalise_*, so the
#     agent loop never sees a provider-shaped object.

# Free tool-capable models on OpenRouter, walked in order like OPENROUTER_MODELS.
# Kept SEPARATE because plenty of good free chat models reject `tools` outright.
#
# This list was WHOLLY DEAD when re-checked on 2026-08-15 — all three `:free`
# variants had been withdrawn, so the tool cascade's last leg could not have
# answered anything. Nothing surfaced it because it only runs once Groq and
# Gemini have both failed.
#
# Each id below was sent real tool requests today against a six-tool shelf with
# close neighbours (close_app vs native_app_launcher vs tv_launch_app) and had to
# pick correctly, pass the argument through verbatim, AND call nothing when
# nothing fitted. Measured, not assumed:
#
#   nemotron-3-super-120b-a12b:free   4/4   median 3.8s
#   nemotron-nano-9b-v2:free          4/4   median 5.0s
#   openai/gpt-oss-20b:free           4/4   median 12.8s
#   nemotron-3.5-lightning:free       3/4   median 1.3s   <- fastest, but see below
#
# ORDERED BY CORRECTNESS, NOT SPEED, and that is deliberate. Lightning is three
# times quicker and would be the obvious head of the list — it also answered
# "shut down VS Code on the pc" with `close_app(app_name="code")`, inventing a
# target that was never said. This leg only ever runs when Groq AND Gemini have
# both already failed, so it is reached in a degraded state where a wrong action
# costs more than a slow one. Latency is Groq's job; this list's job is to be right.
OPENROUTER_TOOL_MODELS = [m.strip() for m in os.getenv(
    "OPENROUTER_TOOL_MODELS",
    # 2026-11-16: super-120b:free, nano-9b-v2:free and gpt-oss-20b:free are no longer
    # in the live catalogue. All three below returned a correct close_app call.
    "nvidia/nemotron-3-ultra-550b-a55b:free,"  # 550B MoE, 5.6 s, correct args
    "nvidia/nemotron-3.5-super-vl:free,"       # 1.1 s, correct args
    "nvidia/nemotron-3.5-lightning:free",      # 0.7 s — fast last resort
).split(",") if m.strip()]


def _tool_route_order() -> list[str]:
    """Tool-capable providers only, in preference order, minus unconfigured ones.

    Note there is no local tail here on purpose: if every cloud provider is out,
    an agent task must fail honestly rather than be handed to a model that will
    invent tool calls.
    """
    from modules.tool_calls import TOOL_PROVIDERS

    order = list(TOOL_PROVIDERS)
    if not _gemini_configured():
        order = [p for p in order if p != "gemini"]
    if not _openrouter_configured():
        order = [p for p in order if p != "openrouter"]
    if not _nvidia_configured():
        order = [p for p in order if p != "nvidia"]
    return order


def universal_tool_call(
    messages: list,
    tools: list,
    tool_choice: str = "auto",
    temperature: float = 0.2,
    max_tokens: int = 1024,
    timeout: float = 60.0,
    provider: str | None = None,
):
    """One tool-calling turn, normalised. Returns a `tool_calls.ToolTurn`.

    `messages` is standard OpenAI history INCLUDING prior `assistant` turns with
    `tool_calls` and their `tool` results. `tools` is a list of OpenAI function
    definitions — validated here, because a malformed registry should fail at the
    door rather than as a provider 400 halfway through an agent task.

    `provider` pins a single provider (used by tests and by an operator debugging
    one route); by default the cascade is walked.

    Temperature defaults LOW: tool selection is a decision, not prose.
    `timeout` is a wall clock for the whole call, as in `universal_llm_call`.
    """
    from modules.tool_calls import ToolTurn, to_openai_tools, validate_tool_defs

    problems = validate_tool_defs(tools)
    if problems:
        return ToolTurn.failed("invalid tool definitions: " + "; ".join(problems))
    # The registry authors tools in the Anthropic dialect; every provider we can
    # reach today speaks OpenAI function-calling. Translated here, PER provider:
    # strict ones get optional parameters as nullable copies (see
    # tool_calls.NULLABLE_OPTIONAL_PROVIDERS); the registry itself is never touched.
    registry = tools

    providers = [provider] if provider else _tool_route_order()
    if not providers:
        return ToolTurn.failed("no tool-capable provider is configured")

    legs = {"groq": _tool_call_groq, "gemini": _tool_call_gemini,
            "openrouter": _tool_call_openrouter, "nvidia": _tool_call_nvidia}
    last_err: str | None = None
    ends: float | None = None
    for name in providers:
        if name not in legs:
            last_err = f"'{name}' cannot serve tool calls"
            print(f"[ROUTER] {last_err}.", flush=True)
            continue
        tools = to_openai_tools(registry, provider=name)
        # Each leg gets its OWN copy of the history, shaped for it (Gemini's
        # thought signatures); the caller's list is never touched.
        sent = _outbound_messages(messages, name)
        try:
            left = timeout if ends is None else ends - time.monotonic()
            ends = ends or time.monotonic() + timeout
            limit = _leg_limit(left, name == providers[-1], False)
            if limit <= 0:
                raise LLMDeadline(f"{name} not asked: the call timed out after {timeout:g} s")
            turn = _bounded(name, functools.partial(
                legs[name], sent, tools, tool_choice, temperature, max_tokens, limit), limit)
            if turn.ok:
                return turn
            # A normalised-but-empty answer counts as a failure worth escalating:
            # the next provider may well produce a real tool call.
            last_err = turn.error
            print(f"[ROUTER] tool route '{name}' unusable ({turn.error}) — escalating.",
                  flush=True)
        except Exception as e:  # noqa: BLE001
            last_err = f"{type(e).__name__}: {e}"
            print(f"[ROUTER] tool route '{name}' failed ({last_err}) — escalating.",
                  flush=True)

    print(f"[ROUTER] FATAL: no tool provider answered (last: {last_err}).", flush=True)
    return ToolTurn.failed(f"all tool providers failed (last error: {last_err})")


#: Gemini's documented stand-in for a function call it did not sign itself
#: (a turn another provider produced, or one whose signature was lost).
GEMINI_SKIP_SIGNATURE = "skip_thought_signature_validator"


def _outbound_messages(messages: list, provider: str | None) -> list:
    """A deep copy of the tool-loop history, shaped for ONE provider.

    git-03 dry run, 2026-12-19: every Gemini tool request after a tool call
    failed 400 "Function call is missing a thought_signature in functionCall
    parts", on all four keys. Gemini returns `extra_content.google.
    thought_signature` on each call and demands it back; the history kept by
    `tool_calls.assistant_message` holds it under the private `_extra_content`.

    - gemini: `_extra_content` becomes `extra_content`. An assistant turn in
      which no call carries a signature (Groq or OpenRouter produced it) gets
      the documented skip value on its FIRST call, merged into whatever
      `extra_content` that call already has.
    - every other provider: both keys are removed. Whether they would tolerate
      it is unmeasured, and a strict validator refusing an unknown field is
      exactly how Groq behaves elsewhere.
    """
    import copy

    out = copy.deepcopy(list(messages or []))
    for m in out:
        if not isinstance(m, dict) or m.get("role") != "assistant":
            continue
        calls = m.get("tool_calls")
        if not isinstance(calls, list) or not calls:
            continue
        for c in calls:
            if not isinstance(c, dict):
                continue
            private = c.pop("_extra_content", None)
            if provider != "gemini":
                c.pop("extra_content", None)
                continue
            if isinstance(private, dict) and private:
                current = c.get("extra_content")
                merged = dict(current) if isinstance(current, dict) else {}
                merged.update(private)
                c["extra_content"] = merged
        if provider != "gemini":
            continue

        def _signature(call):
            ec = call.get("extra_content") if isinstance(call, dict) else None
            google = ec.get("google") if isinstance(ec, dict) else None
            return google.get("thought_signature") if isinstance(google, dict) else None

        if not any(_signature(c) for c in calls) and isinstance(calls[0], dict):
            ec = calls[0].get("extra_content")
            ec = dict(ec) if isinstance(ec, dict) else {}
            google = ec.get("google")
            google = dict(google) if isinstance(google, dict) else {}
            google["thought_signature"] = GEMINI_SKIP_SIGNATURE
            ec["google"] = google
            calls[0]["extra_content"] = ec
    return out


def _tool_call_groq(messages, tools, tool_choice, temperature, max_tokens, timeout):
    from modules.tool_calls import normalise_openai_response

    kwargs = {
        "model": GROQ_TOOL_MODEL,
        "messages": messages,
        "tools": tools,
        "tool_choice": tool_choice,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "timeout": timeout,
    }
    try:
        completion = _groq_create(kwargs)
    except Exception as e:  # noqa: BLE001
        tool = _groq_off_shelf_tool(e)
        if tool is None:
            raise
        # git-03 dry run, 2026-12-19: the model named a tool it knew of but had
        # not loaded, Groq refused the whole generation, and the router spent
        # Gemini's four keys and OpenRouter on what is a MODEL mistake. Hand it
        # back as the call the model tried: agent_core's unknown-tool repair
        # then tells it what is loaded and how to load the rest.
        from uuid import uuid4

        from modules.tool_calls import ToolCall, ToolTurn
        print(f"[ROUTER] Groq refused a call to unloaded tool '{tool}' — returning "
              "it to the loop as a repair, not escalating.", flush=True)
        return ToolTurn(ok=True, provider="groq", model=GROQ_TOOL_MODEL,
                        finish_reason="tool_use_failed",
                        tool_calls=[ToolCall(id=f"groq_rejected_{uuid4().hex[:8]}",
                                             name=tool, arguments={})])
    return normalise_openai_response(completion, provider="groq", model=GROQ_TOOL_MODEL)


_GROQ_OFF_SHELF_RE = re.compile(
    r"attempted to call tool '([^']+)' which was not in request\.tools")


def _groq_off_shelf_tool(exc: BaseException) -> str | None:
    """The tool name, when `exc` is Groq's 400 `tool_use_failed` for a call to a
    tool absent from `request.tools`; None for every other error."""
    if getattr(exc, "status_code", None) != 400:
        return None
    body = getattr(exc, "body", None)
    err = body.get("error") if isinstance(body, dict) else None
    if not isinstance(err, dict):
        err = body if isinstance(body, dict) else None
    if not err or err.get("code") != "tool_use_failed":
        return None
    m = _GROQ_OFF_SHELF_RE.search(str(err.get("message") or ""))
    return m.group(1) if m else None


def _tool_call_gemini(messages, tools, tool_choice, temperature, max_tokens, timeout):
    """Gemini via its OpenAI-compatibility endpoint, reusing the key rotation."""
    from modules.tool_calls import ToolTurn

    def _attempt(key):
        return _openai_tool_http(
            GEMINI_OPENAI_URL, key, GEMINI_TOOL_MODEL, messages, tools,
            tool_choice, temperature, max_tokens, timeout, provider="gemini")

    keys = _gemini_keys()
    if not keys:
        return ToolTurn.failed("no Gemini key configured", "gemini")
    last: Exception | None = None
    for key in keys:
        try:
            return _attempt(key)
        except Exception as e:  # noqa: BLE001
            last = e
            if not _gemini_key_may_help(e):
                # A 400 about the REQUEST is the same on every key: the git-03
                # dry run spent four identical requests per turn on one.
                print("[ROUTER] Gemini tool request refused (400, not a key "
                      "problem) — not rotating.", flush=True)
                raise
            print(f"[ROUTER] Gemini tool key failed ({type(e).__name__}) — rotating.",
                  flush=True)
    raise last or RuntimeError("gemini tool call failed")


def _gemini_key_may_help(exc: BaseException) -> bool:
    """Would the NEXT Gemini key plausibly succeed where this one failed?

    Yes for anything about the key or its quota (401, 403, 429), for the
    service (5xx), for the network (no HTTP response at all), and for the 400
    Gemini returns for a bad key (API_KEY_INVALID / "API key not valid"). No
    only for any other 400: a malformed request is malformed on every key.
    """
    resp = getattr(exc, "response", None)
    status = getattr(resp, "status_code", None) if resp is not None else None
    if status != 400:
        return True
    body = str(getattr(resp, "text", "") or "")
    return "API_KEY_INVALID" in body or "api key not valid" in body.lower()


def _tool_call_openrouter(messages, tools, tool_choice, temperature, max_tokens, timeout):
    """Walk the free tool-capable models until one actually answers."""
    key = os.getenv("OPENROUTER_API_KEY", "").strip()
    if not key:
        raise RuntimeError("OPENROUTER_API_KEY not set")
    last: Exception | None = None
    for m in OPENROUTER_TOOL_MODELS:
        try:
            turn = _openai_tool_http(OPENROUTER_URL, key, m, messages, tools,
                                     tool_choice, temperature, max_tokens, timeout,
                                     provider="openrouter")
            if turn.ok:
                return turn
            last = RuntimeError(turn.error or "empty turn")
        except Exception as e:  # noqa: BLE001
            last = e
        print(f"[ROUTER] OpenRouter tool model '{m}' unusable "
              f"({type(last).__name__}) — trying next.", flush=True)
    raise last or RuntimeError("no OpenRouter tool models configured")


def _tool_call_nvidia(messages, tools, tool_choice, temperature, max_tokens, timeout):
    """Walk the configured NIM models until one answers with a usable turn.

    `_openai_tool_http` already carries the shape - NIM is OpenAI-compatible, and
    that shared helper is why adding this provider is a URL, a key and a model id
    rather than a fourth copy of the same request.
    """
    key = os.getenv("NVIDIA_API_KEY", "").strip()
    if not key:
        raise RuntimeError("NVIDIA_API_KEY not set")
    last: Exception | None = None
    for m in NVIDIA_TOOL_MODELS:
        try:
            turn = _openai_tool_http(NVIDIA_URL, key, m, messages, tools,
                                     tool_choice, temperature, max_tokens, timeout,
                                     provider="nvidia")
            if turn.ok:
                return turn
            last = RuntimeError(turn.error or "empty turn")
        except Exception as e:  # noqa: BLE001
            last = e
        print(f"[ROUTER] NVIDIA tool model '{m}' unusable "
              f"({type(last).__name__}) — trying next.", flush=True)
    raise last or RuntimeError("no NVIDIA tool models configured")


def _openai_tool_http(url, key, model, messages, tools, tool_choice,
                      temperature, max_tokens, timeout, provider):
    """One OpenAI-compatible tool request over plain HTTP.

    Shared by Gemini's compatibility endpoint and OpenRouter — the only
    differences between them are the URL, the key and the model id.
    """
    from modules.tool_calls import normalise_openai_response

    payload = {
        "model": model,
        "messages": messages,
        "tools": tools,
        "tool_choice": tool_choice,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        "X-Title": "JARVIS",
    }
    resp = requests.post(url, json=payload, headers=headers, timeout=timeout)
    _log_http_error(resp, provider, model, key)
    resp.raise_for_status()
    return normalise_openai_response(resp.json(), provider=provider, model=model)


#: How much of a provider's error body reaches the log. Enough for the reason a
#: request was refused ("Invalid JSON payload ... type"), not a dump.
HTTP_ERROR_BODY_MAX = 300


def _log_http_error(resp, provider, model, key) -> None:
    """Log the status and the start of the body of a refused (>= 400) request.

    `raise_for_status` keeps only "400 Client Error" - the four Gemini 400s of
    the 2026-12-19 git-03 dry run left no record of WHY. The key is scrubbed
    from the body in case a provider echoes it; headers are never logged.
    Logging must never be the thing that fails the request.
    """
    try:
        status = int(getattr(resp, "status_code", 0) or 0)
        if status < 400:
            return
        body = str(getattr(resp, "text", "") or "")
        if key:
            body = body.replace(key, "***")
        body = " ".join(body.split())[:HTTP_ERROR_BODY_MAX]
        from modules.jlog import get_logger
        get_logger("ROUTER").warn("tool request refused", provider=provider,
                                  model=model, status=status, body=body)
    except Exception:  # noqa: BLE001
        pass


# ===========================================================================
# Vision cascade (Phase 5): Gemini flash first, local llava as offline fallback
# ===========================================================================
#: How long Gemini gets as the FIRST leg of the vision cascade before the next
#: cloud provider is tried. Not the caller's timeout: a fast leg behind it makes
#: patience here expensive rather than safe.
_GEMINI_FIRST_LEG_S = float(os.getenv("JARVIS_GEMINI_VISION_TIMEOUT_S", "20"))


def universal_vision_call(prompt: str, img_b64: str,
                          temperature: float = 0.2, max_tokens: int = 1024,
                          timeout: float = 60.0) -> str:
    """Describe/reason over one JPEG (base64) with the free-vision cascade.

    Three legs, in this order, and the middle one was missing until 2026-08-22:

        Gemini flash   a real quality upgrade over llava on this CPU-only box
        Groq vision    cloud, ~2 s, needs no local RAM at all
        local llava    offline / no-key fallback, 4.4 GB and 30-90 s

    Why the middle leg matters more than it looks. Gemini's free tier is a small
    DAILY quota, so it is routinely exhausted -- measured on 2026-08-22 with all
    four keys valid and all four returning 429. Without a cloud leg behind it,
    every "what is on my screen?" for the rest of that day fell straight to
    llava: 4.4 GB loaded on a 16 GB box, about 30 s warm and **91.9 s measured
    under memory pressure**. Groq answered the same question in **2.3 s** with
    five working keys, and had been sitting there unused because this function
    never asked it. `screen_reader` already had a Groq leg; this one did not,
    which is root cause #4 across two files again.

    Returns the model text, or raises if EVERY vision provider failed (callers
    keep their own honest-failure handling).
    """
    last_err: Exception | None = None

    # ORDER (2026-11-16). Groq first, Gemini second. Desk log: the "look" action
    # took 20-35 s because Gemini was first -- 503 "high demand" and a dead key in
    # the rotation each cost seconds, and the fast leg behind it was a 404 on a
    # retired Groq id. Groq's live vision model answered a test image in 1.3 s the
    # same day. JARVIS_VISION_ORDER=gemini,groq restores the old order.
    def _gemini_leg() -> str:
        nonlocal last_err
        if not _gemini_configured():
            return ""
        try:
            def _once(genai):
                model_obj = _gemini_model(
                    genai, GEMINI_MODEL,
                    generation_config={"temperature": temperature,
                                       "max_output_tokens": max_tokens},
                )
                # A SHORTER deadline than the caller asked for, deliberately:
                # there is a fast cloud leg beside this one, so the SDK's internal
                # retries are pure loss (60 s measured on 2026-08-22).
                resp = model_obj.generate_content(
                    [{"mime_type": "image/jpeg", "data": img_b64}, prompt],
                    request_options={"timeout": min(timeout, _GEMINI_FIRST_LEG_S)},
                )
                return (resp.text or "").strip()
            return _bounded("gemini", lambda: _run_with_gemini_rotation(_once), timeout) or ""
        except Exception as e:  # noqa: BLE001
            last_err = e
            print(f"[ROUTER] Gemini vision failed ({type(e).__name__}: {e}) — "
                  f"trying the next vision leg.", flush=True)
            return ""

    # Groq vision costs no local RAM, so it beats llava whenever a key is live.
    # Its model emits a <think> block, hence the reasoning guard (as screen_reader).
    def _groq_leg() -> str:
        nonlocal last_err
        try:
            from modules.groq_key_manager import (groq_vision_model,
                                                  run_with_key_rotation)
            from modules import reasoning_guard

            def _groq_vision(client):
                _using(drop_client, client)
                resp = client.chat.completions.create(
                    model=groq_vision_model(),
                    messages=[{"role": "user", "content": [
                        {"type": "text", "text": prompt},
                        {"type": "image_url", "image_url": {
                            "url": "data:image/jpeg;base64," + img_b64}},
                    ]}],
                    max_tokens=(max(max_tokens, 1024)
                                + reasoning_guard.THINKING_HEADROOM),
                    temperature=temperature,
                )
                return reasoning_guard.strip_reasoning(
                    resp.choices[0].message.content or "").strip()

            return _bounded("groq", lambda: run_with_key_rotation(_groq_vision), timeout) or ""
        except Exception as e:                          # noqa: BLE001
            last_err = last_err or e
            print(f"[ROUTER] Groq vision failed ({type(e).__name__}: {e}) - "
                  f"trying the next vision leg.", flush=True)
            return ""

    _legs = {"groq": _groq_leg, "gemini": _gemini_leg}
    _order = [x.strip().lower() for x in
              (os.getenv("JARVIS_VISION_ORDER") or "groq,gemini").split(",")]
    _order = [x for x in _order if x in _legs] or ["groq", "gemini"]
    for _name in _order:
        out = _legs[_name]()
        if out:
            return out

    # Offline fallback: local llava via Ollama /api/generate.
    #
    # Tier 3.2, and the measurement overturned the obvious design. llava is
    # 4.4 GB on a box that usually has 4-6 GB free, so the first instinct was to
    # refuse the load. Measured instead: with 2.56 GB free it loaded and answered
    # correctly in 91.9 s -- three times a warm call, but not a failure. Refusing
    # would have deleted a working feature, and there is nothing left to escalate
    # to here anyway: Gemini above has already failed by the time we arrive.
    #
    # What a tight load DOES need is a longer deadline (a 120 s ceiling over a
    # 92 s call is how a working answer gets reported as "vision offline") and a
    # short keep_alive, because nothing ever set one and a single screen read was
    # parking 4.4 GB for ollama's default five minutes.
    from modules import ram_budget
    try:
        payload = {"model": VISION_MODEL, "prompt": prompt,
                   "images": [img_b64], "stream": False}
        deadline = ram_budget.apply(VISION_MODEL, payload,
                                    max(timeout, 120.0), "router vision")
        resp = requests.post(
            OLLAMA_URL.replace("/api/chat", "/api/generate"),
            json=payload, timeout=deadline,
        )
        resp.raise_for_status()
        out = (resp.json().get("response") or "").strip()
        if out:
            return out
        raise RuntimeError("llava returned empty response")
    except Exception as e:  # noqa: BLE001
        raise last_err or e
