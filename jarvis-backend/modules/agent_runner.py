"""agent_runner.py — the one wired intent, behind a flag.

Agentic core, phase 4. Everything before this was plumbing with no caller. This
is the glue that lets ONE kind of request run through the tool loop while every
other command keeps taking the existing one-shot path:

    should_use_agent(text)  -> is this a wired intent, and is the flag on?
    tool_set_for(text)      -> which curated set that intent needs
    run_agent_command(...)  -> run it, narrate it, return an AgentResult

Deliberately narrow. `JARVIS_AGENT_LOOP` defaults to **off**, and even switched
on only a request that matches the demo intent is routed here. On any failure
the caller falls back to the one-shot pipeline, so today's behaviour cannot be
lost by turning the flag on.

**CONFIRM resolves by PRESENCE**, reusing the Track B fused verdict:

  * `at_desk` — the interactive path, and the reason this exists. The HUD is
    asked, the loop parks on a Future (outside the engine lock, so nothing else
    freezes), and on approval it executes with `governance_bypass=True` and
    continues IN PLACE. No serialisation, no Telegram, no exit.
  * anything else (phase 5) — the action is PARKED as a durable queued task and
    the owner is pinged wherever he is; "approve task ab12cd34" from his phone
    runs it later (see `modules/agent_yield.py`). The loop is told the call was
    refused, because parked is not done.

Phase 5 also gives the parent a `delegate_subtask` tool when asked for it: one
sub-question, one read-only helper agent, one sentence back
(`modules/agent_subagents.py`). The transcript budget that makes that worth doing
lives in `agent_core.compact_messages`.

Narration is first-class: every step is pushed to the HUD through
`socket_manager` as it happens, so the ReAct trace is watchable live rather than
a black box that returns one string at the end.
"""

from __future__ import annotations

import asyncio
import atexit
import os
import re
import threading
import time
from typing import Any

from modules import (agent_confirm, agent_core, agent_metrics, agent_skills,
                     agent_subagents, agent_yield)
from modules.agent_core import AgentLimits, Decision
from modules.agent_search import CompositeRegistry, ToolShelf
from modules.log_redact import redact_foreign
from modules.tool_calls import ToolCall

#: Feature flag. OFF by default — the one-shot path stays the default everywhere.
FLAG_ENV = "JARVIS_AGENT_LOOP"
#: Escape hatch for the deferred-schema shelf (§6.8.2, rule 13). Default ON.
SHELF_ENV = "JARVIS_AGENT_SHELF"
#: Escape hatch for the skill playbooks (§6.8.2, rule 18). Default ON.
SKILLS_ENV = "JARVIS_AGENT_SKILLS"
#: External MCP tool servers (§6.8.3). Default OFF — unlike the shelf and the
#: playbooks, turning this on SPAWNS SUBPROCESSES that JARVIS did not write, so
#: it is opt-in even though an absent config file already makes it inert.
MCP_ENV = "JARVIS_AGENT_MCP"

#: WebSocket frame type the HUD listens for. Additive: no existing frame changes.
FRAME = "agent_step"
CONFIRM_FRAME = "agent_confirm"
PARKED_FRAME = "agent_parked"

#: How many CONFIRM actions one away run may park. One. A model that keeps
#: reaching for a writing tool must not turn into five phone notifications.
MAX_PARKS_PER_RUN = 1

SYSTEM_PROMPT = (
    "You are JARVIS, working through a task for Kaustav with tools.\n"
    "Rules:\n"
    "- Call ONE tool at a time and read its result before deciding the next step.\n"
    "- Pass FULL paths to file tools. If a listing gave you a path, copy it "
    "verbatim — a bare filename is resolved against a different root and fails.\n"
    "- Use the tools to find things out. Never invent a filename, a path or a "
    "file's contents — if a tool did not tell you, you do not know it.\n"
    "- When you have the answer, reply in plain prose with no tool call. Be brief "
    "and specific: name the actual file and say what is actually in it.\n"
    "- If a tool fails or is refused, say so plainly and try another route or stop. "
    "Never claim something was done when it was not."
)

# The wired intents. Conservative on purpose, in the spirit of
# planner.should_plan — a false negative just keeps today's path, a false positive
# routes a trivial command through a multi-step loop.
#
# 1. READ: "find my most recent workspace file and tell me what's in it".
_FIND = ("recent", "latest", "last", "newest")
_THING = ("file", "files", "script", "document", "note")
_READ = ("what's in", "whats in", "what is in", "tell me what", "read it",
         "contents", "summarise", "summarize", "inside")

# 2. WRITE: "write a note called x.md saying y". Narrower still, and the reason it
#    exists is that the read intent can never reach a CONFIRM — the `files` set is
#    read-only by construction, so without this the desk-confirm and away-park
#    paths would be code nobody can actually exercise. The write itself is still
#    CONFIRM-tier: this only decides which loop looks at the request.
_WRITE = ("write", "save", "create", "append")
_CONTENT = ("saying", "that says", "with the text", "containing", "contents:",
            "with content")


# 3. EXPLICIT. F-59, and the measurement that produced it: the two wired shapes
#    above accept **0 of the 14** A22 gate phrases. "turn the TV volume up", "what
#    have I changed in the project", "did she message me today", "chart my last 5
#    days of steps" -- none of them reach this loop, so the 56-tool catalogue, the
#    shelf, `search_tools`, the skills and MCP were only ever exercised by a file
#    goal. Six waves of tool work behind a door that opens for two sentences.
#
#    The narrowness above is CORRECT and stays: routing "turn the TV up" through a
#    multi-step loop makes a one-second command take six, and it already works. So
#    the way in is a phrase he chooses to say, which is:
#
#      * additive -- no request that works today changes route
#      * unambiguous -- no false positives to tune, because he opted in
#      * the only way the rest of the tool layer is reachable at the microphone
#
#    The trigger is STRIPPED before the goal is used. Leaving it in pollutes the
#    shelf preload, whose query is the goal itself: "work through this"
#    contributes nothing to finding `tv_volume` and dilutes what does.
_EXPLICIT = ("work through this", "work through it", "work through",
             "figure out", "work out how", "sort this out", "handle this",
             "use your tools", "take your time and", "do this properly")

#: A trigger with nothing after it is not a task. Short, because the goal has
#: already been stripped of the trigger by the time this applies.
_MIN_EXPLICIT_GOAL = 6


def explicit_trigger(text: str) -> str | None:
    """The trigger phrase in `text`, or None. Case-insensitive, anywhere."""
    if not text:
        return None
    low = text.lower()
    for phrase in _EXPLICIT:
        if phrase in low:
            return phrase
    return None


def agent_goal(text: str) -> str:
    """`text` with any explicit trigger removed, so the goal is just the task.

    Both call sites pass this to `run_agent_command` AND to `tool_set_for`, so
    the trigger cannot leak into the shelf's search query or the wired-intent
    test.
    """
    phrase = explicit_trigger(text)
    if not phrase:
        return (text or "").strip()
    low = (text or "").lower()
    i = low.index(phrase)
    rest = (text[:i] + " " + text[i + len(phrase):]).strip()
    # Whatever punctuation joined the trigger to the task -- "work through this:
    # turn the TV up" -- is not part of the task either.
    # No fallback to the original text when nothing remains. "figure out" on its
    # own is a trigger with no task, and returning the trigger as the goal made
    # the gate accept it -- an empty goal must read as empty so the caller can
    # refuse it.
    return rest.lstrip(":,;-— ").strip()


def _is_read_intent(t: str) -> bool:
    return (any(w in t for w in _FIND)
            and any(f" {w} " in t or f" {w}," in t for w in _THING)
            and any(w in t for w in _READ))


def _is_write_intent(t: str) -> bool:
    return (any(f" {w} " in t for w in _WRITE)
            and any(f" {w} " in t or f" {w}," in t for w in _THING)
            and any(w in t for w in _CONTENT))


def tool_set_for(text: str) -> str:
    """Which curated set this request needs. Read-only unless it asks to write.

    An explicitly triggered goal that matches neither wired shape gets `open` --
    one tool -- so the goal-driven preload can fill the remaining slots with what
    the request actually needs. Handing a TV goal five file tools was the whole
    finding behind tier 2.1; doing it again through the new door would
    reintroduce it.
    """
    goal = agent_goal(text)
    t = f" {goal.lower().strip()} "
    if _is_write_intent(t):
        return "authoring"
    if _is_read_intent(t):
        return "files"
    return "open" if explicit_trigger(text) else "files"


def workspace_note() -> str:
    """One line naming the directories the file tools can actually reach.

    Live 2026-07-26 the loop listed the user's HOME (that is `list_directory`'s
    sandbox), picked the newest file there, and handed it to `workspace_read`,
    whose roots are entirely different — so the read failed and the run ended with
    a file it could name but not open. The model cannot infer either sandbox; the
    honest fix is to tell it where its territory is.
    """
    try:
        from pathlib import Path

        from modules.workspace_agent import WORKSPACE_ROOTS
        roots = [Path(p) for p in WORKSPACE_ROOTS]
    except Exception:  # noqa: BLE001 — a missing root list must not break a run
        return ""
    if not roots:
        return ""
    # The two file tools do NOT share a sandbox: `list_directory` (terminal_agent)
    # refuses anything outside the user's home, while `workspace_read` allows the
    # workspace roots — which mostly sit on another drive. Only their INTERSECTION
    # can be browsed and then read, and that is what the model must be told to
    # start from. Live 2026-07-26 it was told "list the workspace roots", dutifully
    # tried F:\work, got "Access denied" as an ordinary result, and thrashed
    # between roots until the step cap stopped it.
    home = Path.home()
    listable = [r for r in roots if r == home or home in r.parents]
    note = "- Files you can READ live under: " + "; ".join(str(r) for r in roots) + ".\n"
    note += (f"- But you can only LIST directories inside {home}"
             + (f" — start from: {'; '.join(str(r) for r in listable)}"
                if listable else "")
             + ". Listing anything outside it is refused, so do not retry it.\n")
    return note


#: Process-wide skill library, built on first use. The directory is scanned per
#: run (a stat and a small read per file), so a new playbook is available
#: without a restart — but the object is shared, because parsing it per run for
#: a directory that rarely changes is waste.
_library = None


def skill_library(root=None):
    """The playbooks JARVIS ships with, as a `SkillLibrary`.

    `root` is for tests; production always reads `jarvis-backend/skills`.
    """
    global _library
    if root is not None:
        return agent_skills.SkillLibrary(root)
    if _library is None:
        from pathlib import Path
        _library = agent_skills.SkillLibrary(
            Path(__file__).resolve().parent.parent / "skills")
    else:
        _library.refresh()
    return _library


def system_prompt(skills=None) -> str:
    """The system prompt, with the live workspace roots and the skill INDEX.

    The index is the whole cost of rule 18 while nothing is loaded: one line per
    playbook, against a body that can be thousands of tokens. Groq has no prompt
    caching, so anything in here is paid for on every request of every run —
    which is exactly why the bodies are not.
    """
    extra = workspace_note()
    if skills is not None:
        extra += skills.index()
    if not extra:
        return SYSTEM_PROMPT
    return SYSTEM_PROMPT.replace("Rules:\n", "Rules:\n" + extra, 1)


_mcp = None
_mcp_lock = threading.Lock()
#: After a try in which no server came up, the next run does not wait for them again before this.
MCP_RETRY_S = 300.0
_mcp_not_before = float("-inf")


def mcp_enabled(env: dict | None = None) -> bool:
    """Are external tool servers in force? Default OFF, and deliberately the
    opposite of the shelf and the playbooks: this is the one switch that starts
    processes JARVIS did not write."""
    env = os.environ if env is None else env
    return str(env.get(MCP_ENV, "0")).strip().lower() in ("1", "true", "yes", "on")


def mcp_registry(config_path=None):
    """Connected MCP servers, started once per process. BLOCKING, for up to 50 s: a
    handshake and a list of tools from programs somebody else wrote. Never on the event loop.

    Servers are long-lived subprocesses, so they are NOT restarted per run —
    a filesystem server respawned on every command would spend more time
    starting than serving. One that has ended is started again. `None` when nothing
    is configured, which is the normal state.
    """
    global _mcp, _mcp_not_before
    if config_path is not None:
        return _connect_mcp(config_path)
    with _mcp_lock:                 # two runs at once must not start everything twice
        if _mcp is not None:
            _mcp.revive()
        elif time.monotonic() >= _mcp_not_before:
            _mcp_not_before = time.monotonic() + MCP_RETRY_S
            _mcp = _connect_mcp(None)
            if _mcp is not None:
                atexit.register(close_mcp)
        return _mcp


def close_mcp() -> None:
    """J.A.R.V.I.S. stops: every server, and whatever it has started, is ended."""
    global _mcp
    if _mcp_lock.acquire(timeout=2.0):          # a connect in progress ends with the process
        try:
            registry, _mcp = _mcp, None
        finally:
            _mcp_lock.release()
        if registry is not None:
            registry.close()


def _connect_mcp(config_path):
    global _mcp_not_before
    from pathlib import Path

    from modules import mcp_bridge
    path = Path(config_path) if config_path else \
        Path(__file__).resolve().parent.parent / "mcp_servers.json"
    config = mcp_bridge.load_config(path)
    if not config:
        _mcp_not_before = float("-inf")         # nothing was tried, so nothing is held back
        return None
    registry = mcp_bridge.McpRegistry()
    # `connect_all` SPAWNS SUBPROCESSES. A raise partway through used to leave
    # whatever had already started running with no handle to close them, and
    # took the whole agent run down with it — for an optional feature. Review
    # batch 6, 2026-08-16: an external server being unreachable is information,
    # not a fault. Degrade to "no external tools" and say so.
    try:
        registry.connect_all(config)
    except Exception as exc:  # noqa: BLE001 — MCP is optional; the run is not
        print(f"[AGENT] mcp: connect failed ({redact_foreign(exc)}) — continuing with local "
              f"tools only.", flush=True)
        try:
            registry.close()
        except Exception:  # noqa: BLE001 — best effort on a half-built registry
            pass
        return None
    if not registry.names():
        registry.close()
        return None
    return registry


def skills_enabled(env: dict | None = None) -> bool:
    """Are the playbooks in force? Default ON, like the shelf.

    `JARVIS_AGENT_SKILLS=0` returns the loop to a prompt with no index and no
    loader — useful for telling "the model ignored the playbook" apart from
    "the playbook made it worse", which are different problems with different
    fixes.
    """
    env = os.environ if env is None else env
    return str(env.get(SKILLS_ENV, "1")).strip().lower() not in \
        ("0", "false", "no", "off")


def flag_enabled(env: dict | None = None) -> bool:
    env = os.environ if env is None else env
    return str(env.get(FLAG_ENV, "0")).strip().lower() in ("1", "true", "yes", "on")


def shelf_enabled(env: dict | None = None) -> bool:
    """Is the deferred-schema shelf in force? Default ON, inside a loop that is
    itself opt-in (`JARVIS_AGENT_LOOP`).

    Defaults the opposite way to `flag_enabled` on purpose. The loop's flag
    guards a behaviour change at the microphone; this one guards only WHICH
    tools a run that is already agentic can reach — and with it off, the tool
    catalogue §6.8.2 exists to fill is unreachable, which is the state this
    wave found and fixed. `JARVIS_AGENT_SHELF=0` restores the fixed per-intent
    list exactly.
    """
    env = os.environ if env is None else env
    return str(env.get(SHELF_ENV, "1")).strip().lower() not in \
        ("0", "false", "no", "off")


def limits_from_env(env: dict | None = None) -> AgentLimits:
    """Default caps, with the two that need tuning against a live rate limit.

    `JARVIS_AGENT_TRANSCRIPT_CHARS` is the compaction threshold and
    `JARVIS_AGENT_MAX_STEPS` the step ceiling. Both are here because the right
    value depends on the provider's tokens-per-minute allowance on the day, not on
    anything the code can know — and turning compaction down is how you verify it
    engages at all without a filesystem big enough to trigger it naturally.
    A junk value is ignored rather than crashing a run.
    """
    env = os.environ if env is None else env
    limits = AgentLimits()
    for key, field in (("JARVIS_AGENT_TRANSCRIPT_CHARS", "max_transcript_chars"),
                       ("JARVIS_AGENT_MAX_STEPS", "max_steps")):
        raw = str(env.get(key, "")).strip()
        if not raw:
            continue
        try:
            value = int(raw)
        except ValueError:
            print(f"[AGENT] ignoring {key}={raw!r} — not an integer", flush=True)
            continue
        if value < 0:
            continue
        setattr(limits, field, value)
    return limits


def should_use_agent(text: str, env: dict | None = None) -> bool:
    """True for a wired intent OR an explicit trigger, when the flag is on.

    One function, so both doors -- the desk and the remote channel -- inherit the
    same answer. Root cause #4 is what happens when a gate like this is decided
    in two places.
    """
    if not text or not flag_enabled(env):
        return False
    if explicit_trigger(text):
        # He asked for it by name. The only thing left to check is that he asked
        # for something: the trigger alone is not a task.
        return len(agent_goal(text)) >= _MIN_EXPLICIT_GOAL
    t = f" {text.lower().strip()} "
    if len(t) < 15:
        return False
    return _is_read_intent(t) or _is_write_intent(t)


def _presence() -> str:
    """Fused Track B verdict, defaulting to 'unknown' if presence is unavailable."""
    try:
        from modules import presence_probe
        return presence_probe.snapshot().get("presence") or "unknown"
    except Exception:  # noqa: BLE001 — presence must never break a run
        return "unknown"


def make_narrator(send, goal: str):
    """Turn loop events into HUD frames.

    `send(payload)` is `socket_manager.send_ui_update` (or a fake in tests). Each
    frame carries BOTH the additive `agent_step` type and the `status`/`message`
    pair the current HUD already renders, so the trace is visible today without
    any frontend change and a dedicated panel can be added later.
    """
    async def on_event(kind: str, data: dict):
        text = None
        # A sub-agent's events arrive with their kind prefixed `sub:`. They are
        # narrated with the same wording under a "Helper:" label rather than
        # silently, so a long delegation doesn't look like a hang — and the frame
        # keeps the prefixed `event` so the HUD can nest them.
        event = kind
        label, kind = ("Helper: ", kind[4:]) if kind.startswith("sub:") else ("", kind)
        if kind == "model_turn":
            text = f"Thinking… (step {data.get('step')})"
        elif kind == "tool_start":
            args = data.get("arguments") or {}
            detail = next((str(v) for v in args.values() if v), "")
            text = f"Using {data.get('tool')}" + (f" → {detail}" if detail else "")
        elif kind == "tool_ok":
            out = (data.get("output") or "").strip().replace("\n", " ")
            text = f"Got {len(out)} chars back" if len(out) > 80 else f"Result: {out}"
        elif kind == "tool_error":
            text = f"{data.get('tool')} failed: {data.get('error')}"
        elif kind == "denied":
            text = f"{data.get('tool')} refused: {data.get('reason')}"
        elif kind == "repair":
            text = f"Correcting a malformed call: {data.get('problem')}"
        elif kind == "cap":
            text = f"Stopping — {data.get('reason')}"
        elif kind == "answer":
            text = data.get("text") or "Done."
        elif kind == "provider_failed":
            text = f"Reasoning core unreachable: {data.get('error')}"
        elif kind == "compacted":
            text = (f"Trimming context — dropped {data.get('groups')} earlier "
                    f"step(s) to stay inside the token budget")
        await send({
            "type": FRAME, "event": event, "goal": goal, "detail": data,
            # Mirrored into the fields today's HUD already displays. Only the
            # PARENT's answer is "complete" — a helper finishing mid-run must not
            # tell the HUD the whole task is done.
            "status": "complete" if event == "answer" else "processing_llm",
            "message": (label + text) if text else event,
        })

    return on_event


def make_desk_authorizer(registry, send, confirms=None, timeout: float | None = None):
    """AT_DESK governance: AUTO runs, CONFIRM asks the HUD and waits.

    The wait happens here — inside `authorize`, which `agent_core` calls with the
    engine lock NOT held — so a paused run never blocks the rest of JARVIS.
    """
    confirms = confirms or agent_confirm.confirms
    base = registry.authorizer(allow_confirm=False)

    async def authorize(call: ToolCall) -> Decision:
        entry = registry.get(call.name)
        decision = base(call)
        # Only a CONFIRM-tier refusal is worth asking about. A missing argument
        # or an unregistered tool is the model's problem, not the owner's.
        if decision.allowed or entry is None or entry.tier != "CONFIRM":
            return decision

        target = str(registry.to_payload(call).get("target", ""))
        question = agent_confirm.question_for(entry.action_type, target)
        pending = confirms.open(entry.action_type, target, question)
        await send({
            "type": CONFIRM_FRAME, "confirmation_id": pending.id,
            "tool": entry.action_type, "target": target, "question": question,
            # WHAT he is actually approving. `question` is capped at 120
            # characters, and the HUD rendered nothing else — so a `gmail_send`
            # prompt showed the recipient and about forty characters of the body,
            # with APPROVE autofocused and bound to `Y`. See
            # `agent_confirm.describe_arguments`.
            "details": agent_confirm.describe_arguments(call.arguments),
            "status": "awaiting_confirmation", "message": question,
        })
        outcome = await confirms.wait(pending, timeout)
        await send({
            "type": CONFIRM_FRAME, "confirmation_id": pending.id,
            "resolved": outcome, "status": "processing_llm",
            "message": f"Authorisation {outcome}.",
        })
        if outcome == agent_confirm.APPROVED:
            return Decision(True, "approved at the desk")
        if outcome == agent_confirm.EXPIRED:
            return Decision(False, "the authorisation prompt timed out unanswered")
        return Decision(False, "the owner declined that action")

    return authorize


def make_dry_authorizer(registry, engine):
    """DRY governance: every check runs, and a CONFIRM-tier call that passes them
    is let through WITHOUT asking anyone - because nothing will execute it.

    Why it exists (2026-12-19): `run_evals.py --dry` measures which tool the model
    NAMES. A CONFIRM tool could never be counted - at the desk the authorizer
    waited 120 s for an approval nobody gives and the call was denied before the
    DryEngine saw it; away, the call was PARKED, which writes a real task to the
    durable queue and pings the owner's phone from what is meant to be a
    side-effect-free run.

    Missing arguments, a schema problem, a refused precondition and a BLOCK tier
    are still refused exactly as live: `allow_confirm=True` lifts only the
    CONFIRM wait. Refuses outright for anything but a DryEngine, so a live engine
    cannot be handed an authorizer that approves on its own.
    """
    from modules.dry_engine import DryEngine
    if not isinstance(engine, DryEngine):
        raise TypeError("make_dry_authorizer approves CONFIRM-tier calls unasked; "
                        "it is for a DryEngine only")
    base = registry.authorizer(allow_confirm=True)

    async def authorize(call: ToolCall) -> Decision:
        decision = base(call)
        entry = registry.get(call.name)
        if decision.allowed and entry is not None and entry.tier == "CONFIRM":
            engine.confirmed.append(call.name)
            return Decision(True, "CONFIRM (dry run: approved without asking - "
                                  "nothing executes)")
        return decision

    return authorize


def make_away_authorizer(registry, send, goal: str, *, parked: list,
                         notes: list, queue=None, notify=None,
                         max_parks: int = MAX_PARKS_PER_RUN):
    """AWAY governance: AUTO runs, CONFIRM is PARKED for the owner's phone.

    Phase 5. The refusal handed back to the loop names the task id and says NOT
    DONE, so the model can neither retry it nor narrate it as finished. `parked`
    and `notes` are the caller's lists — `run_agent_command` copies the notes onto
    the result so the reply tells the owner his next move ("approve task ab12cd34")
    even though the run itself failed.
    """
    base = registry.authorizer(allow_confirm=False)

    async def authorize(call: ToolCall) -> Decision:
        entry = registry.get(call.name)
        decision = base(call)
        if decision.allowed or entry is None or entry.tier != "CONFIRM":
            return decision
        # A tool of an external server cannot be parked: the queue runs J.A.R.V.I.S.'s own
        # actions and nothing else. The refusal says that he has to be there.
        if getattr(entry, "server", None):
            return decision
        # A CONFIRM tool called with arguments missing is the model's mistake, not
        # something to wake the owner about — let the base refusal stand so the
        # loop spends its repair on the real problem.
        if registry.missing_required(call):
            return decision
        if len(parked) >= max_parks:
            return Decision(False, (
                f"an action is already waiting for the owner's authorisation "
                f"(task {parked[-1].short}); do not queue another — finish with "
                f"what you have or stop"))

        payload = registry.to_payload(call)
        target = str(payload.get("target", ""))
        question = agent_confirm.question_for(entry.action_type, target)
        park = await agent_yield.park_for_approval(
            payload, goal=goal, question=question, queue=queue, notify=notify,
            # The frame below carries these too, but the away owner is not
            # looking at a HUD — that is what "away" means. The ping itself has
            # to hold what he is approving.
            arguments=call.arguments)
        parked.append(park)
        notes.append(park.message)
        await send({
            "type": PARKED_FRAME, "task_id": park.id, "short": park.short,
            "tool": entry.action_type, "target": target,
            # Same reason as the desk path: approving from the phone must show
            # what is being approved, not the first 120 characters of it.
            "details": agent_confirm.describe_arguments(call.arguments),
            "status": "awaiting_confirmation", "message": park.message,
        })
        return Decision(False, agent_yield.refusal_reason(park, entry.action_type))

    return authorize


async def run_agent_command(
    goal: str,
    engine,
    *,
    registry=None,
    tool_set: str = "files",
    lock=None,
    send=None,
    presence: str | None = None,
    limits: AgentLimits | None = None,
    confirms=None,
    call_model=None,
    confirm_timeout: float | None = None,
    delegate: bool = False,
    delegate_set: str = "research",
    queue=None,
    notify=None,
):
    """Run one goal through the tool loop, narrating to the HUD as it goes.

    Returns an `agent_core.AgentResult`. The caller decides what to do with a
    failure — the wiring in main.py falls back to the one-shot pipeline, so a
    loop that cannot finish costs the user nothing but a little time.
    """
    if registry is None:
        from modules.agent_tools import default_registry
        registry = default_registry()
    if send is None:
        from socket_manager import send_ui_update as send

    limits = limits or limits_from_env()
    # The caps decide whether a run finishes, and two of them are env-tunable, so
    # say which ones were actually in force. Diagnosing "did compaction engage?"
    # from the outside is otherwise impossible: it is a HUD event, not a log line.
    print(f"[AGENT] limits: steps={limits.max_steps} "
          f"transcript={limits.max_transcript_chars} "
          f"keep_groups={limits.keep_recent_groups} tools={limits.max_tools}",
          flush=True)
    presence = presence or _presence()
    at_desk = presence == "at_desk"
    parked: list = []
    notes: list[str] = []

    # §6.8.3. External servers join the SAME catalogue the shelf searches and
    # the SAME authorizer gates, so a foreign tool is found, ranked, promoted,
    # evicted and governed by the code that already does it for local ones.
    # That is the constraint that does not move: an MCP server is not a trusted
    # caller, so it does not get a softer check than `action_engine` gets.
    # In a thread: a server may take 20 s to say hello and 30 s to list its tools, and
    # his voice and /health live on this loop.
    mcp = await asyncio.to_thread(mcp_registry) if mcp_enabled() else None
    searchable = registry if mcp is None else CompositeRegistry(registry, mcp)
    if mcp is not None:
        print(f"[AGENT] mcp: {len(mcp.names())} external tool(s) from "
              f"{len(mcp.servers)} server(s)", flush=True)

    # A dry run is decided by the ENGINE'S type and nothing else - no flag, no
    # env var - so no live engine can ever reach the authorizer that approves
    # on its own, or the fixture replies that only a DryEngine carries.
    from modules.dry_engine import DryEngine
    dry = isinstance(engine, DryEngine)
    # One expression per side rather than elif: test_agent_governed proves every
    # `if` assigns `authorize` directly on BOTH sides, and an elif is an else
    # holding only another if. Away, nobody can be asked in the moment, so the
    # call is parked durably and the phone pinged (phase 5); the loop still gets
    # a refusal, because parked is not done.
    if dry:
        authorize = make_dry_authorizer(searchable, engine)
    else:
        authorize = (
            make_desk_authorizer(searchable, send, confirms, confirm_timeout)
            if at_desk else
            make_away_authorizer(searchable, send, goal, parked=parked,
                                 notes=notes, queue=queue, notify=notify))

    # Two-tier CONFIRM execution: an approved tool must run with
    # governance_bypass=True, or the engine would re-pend it and hand back a
    # GOVERNANCE_CONFIRM sentinel that the loop (correctly) treats as a refusal.
    # `payload_sink` is the same broadcast the one-shot path uses for a result
    # whose effect IS a HUD frame (`play_music`). Without it such a tool fails
    # honestly instead of reporting playback nobody can hear.
    auto_exec = registry.executor(engine, payload_sink=send)
    approved_exec = registry.executor(engine, governance_bypass=True,
                                      payload_sink=send)
    # §6.8.4. Measurement rides the SAME event stream the HUD narration reads —
    # no second hooks, and no second version of the truth about a run. It
    # records counts, names, lengths and timings; never an argument value and
    # never a character of the goal.
    run_metrics = agent_metrics.RunMetrics(
        tool_set=tool_set, presence=presence, goal_chars=len(str(goal or "")))
    narrate = agent_metrics.collector(run_metrics, make_narrator(send, goal))

    tools = registry.defs(tool_set)
    extra_defs: list[dict] = []
    delegate_run = None
    delegate_name = None
    if delegate:
        # One extra tool that is itself a read-only agent run. Counted against the
        # same max_tools cap, so a set of 8 + delegate is refused by agent_core
        # rather than silently degrading the model.
        delegate_def, delegate_run = agent_subagents.make_delegate(
            registry, engine, tool_set=delegate_set, lock=lock,
            call_model=call_model, on_event=narrate)
        delegate_name = delegate_def["name"]
        tools = tools + [delegate_def]
        extra_defs.append(delegate_def)

        inner_authorize = authorize

        async def authorize(call: ToolCall) -> Decision:  # noqa: F811 — wraps it
            if call.name == delegate_name:
                # The delegate touches no action_type of its own; its governance
                # is the sub-agent's per-call check over a read-only set.
                if not str((call.arguments or {}).get("question") or "").strip():
                    return Decision(False, "missing required argument(s): question")
                return Decision(True, "delegation to a read-only helper")
            return await agent_core._maybe_await(inner_authorize, call)

    mcp_exec = mcp.executor() if mcp is not None else None
    if dry and mcp_exec is not None:
        # An external server is not the DryEngine: in a dry run its tools are
        # recorded like any other and run nowhere.
        async def mcp_exec(call: ToolCall):  # noqa: F811
            return await engine.execute_with_retry(
                {"action_type": call.name, "target": ""}, False, None)

    async def execute(call: ToolCall):
        if delegate_run is not None and call.name == delegate_name:
            return await delegate_run(call)
        entry = registry.get(call.name)
        if entry is None and mcp_exec is not None and \
                mcp.get(call.name) is not None:
            # A foreign tool: no action_engine payload, no governance_bypass to
            # thread — it was already authorised above, and the server does the
            # work. Errors come back as TEXT the model reads, because a server
            # being down is information rather than a crash.
            return await mcp_exec(call)
        runner = approved_exec if (entry and entry.tier == "CONFIRM") else auto_exec
        return await runner(call)

    # §6.8.2 rule 13, and the hole this wave found: `ToolShelf` shipped with
    # `run_agent_loop` able to take one, and NOTHING ever built one. So every
    # tool outside the wired intent's six — both catalogue waves — was
    # registered and unreachable. The shelf is what makes the catalogue mean
    # anything at the microphone.
    #
    # `allow_confirm` follows presence, not the park machinery. Away, a CONFIRM
    # in the WIRED set still parks as it always did; what stays hidden is a
    # CONFIRM the model went LOOKING for, because parking is capped at one per
    # run and it should be spent on the task he asked for.
    # §6.8.2 rule 18. The library is built BEFORE the shelf so its loader can be
    # counted as an `extra`: it occupies a tool slot for the whole run, and a
    # shelf that did not know that would promote one tool too many and have the
    # loop refuse the list it just built.
    skills = None
    if skills_enabled():
        skills = skill_library()
        loader = skills.tool_def()
        if loader is not None:
            extra_defs.append(loader)
            print(f"[AGENT] skills: {len(skills.names())} playbook(s) — "
                  f"{', '.join(skills.names())}", flush=True)
        else:
            skills = None      # nothing on disk: no index, no loader, no slot

    shelf = None
    if shelf_enabled():
        shelf = ToolShelf(searchable, base=registry.set_names(tool_set),
                          max_tools=limits.max_tools, allow_confirm=at_desk,
                          extra=extra_defs)
        # ── Pre-seed the free slots from the GOAL ─────────────────────────────
        # Tier 2.1. The live eval scored 19/34, and the cause was not
        # findability: the offline retrieval eval is 40/40, so the catalogue
        # surfaces the right tool for every one of these requests. The cause was
        # that `tool_set_for` can only return `files` or `authoring`, and NOT ONE
        # of the fifteen missed tools is in either set — so the model was handed
        # five file tools and asked to book a dentist appointment. Its only route
        # to `check_calendar` was to decide, unprompted, that nothing it could see
        # fit and to call `search_tools`. Sometimes it did (tv scored 5/5);
        # for calendar and misc it never did, and reached for `find_file` three
        # times instead.
        #
        # So the search the model might have made is made FOR it, once, with the
        # goal as the query. This is the same ranking the offline eval measures at
        # 40/40 — the retrieval was always right, nothing was asking it. The
        # ceiling is untouched: `room()` already accounts for `search_tools` and
        # the base set, so this fills free slots and evicts nothing, and
        # `search_tools` remains available for the turns where one hint is not
        # enough.
        _room = shelf.room()
        if _room > 0:
            _seed = [h.name for h in shelf.search(goal)[:_room]]
            if _seed:
                _got, _ = shelf.promote(_seed)
                if _got:
                    print(f"[AGENT] shelf preload for this goal: "
                          f"{', '.join(_got)}", flush=True)
        print(f"[AGENT] shelf: {len(shelf.resident())} resident of "
              f"{len(registry.names())} catalogued, {shelf.room()} free slot(s)",
              flush=True)

    result = await agent_core.run_agent_loop(
        goal,
        tools,
        execute,
        shelf=shelf,
        skills=skills,
        system=system_prompt(skills),
        authorize=authorize,
        call_model=call_model,
        limits=limits,
        lock=lock,
        # The delegate is exempt from the engine lock: the sub-agent takes it
        # around each of its OWN tool calls, and asyncio locks aren't reentrant.
        unlocked_tools={delegate_name} if delegate_name else None,
        on_event=narrate,
    )
    # The two fields the event stream cannot see, because they are the loop's
    # verdict rather than something it announced along the way.
    run_metrics.ok = bool(result.ok)
    run_metrics.stop_reason = str(result.stop_reason or "")
    run_metrics.parked += len(parked)
    agent_metrics.record_run(run_metrics)

    # Anything the OWNER has to be told regardless of how the run ended — today
    # that is "I parked it as task ab12cd34". The caller speaks these even when
    # `ok` is False, instead of falling back to a path that would re-stage the
    # same confirmation nobody is there to answer.
    result.notes.extend(notes)
    return result
