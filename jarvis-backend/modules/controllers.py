"""WP-3.6 -- typed controller over the existing ActionEngine.

`EngineController` is a *wrapper*: the engine's string contract and sentinels are
untouched for every existing caller (nothing is rerouted through here). What the
controller adds is the typed envelope the HUD and the agent loop want:

  TOOL_START -> await engine.execute_with_retry -> ActionResult.from_engine_output
  -> (optional) observe the effect -> TOOL_RESULT

Honesty rule (`ActionResult.verified`): it is True ONLY when an observer actually
saw the effect (file exists, window resolved, TV answered a state readback).
No observer for the action, an observer that says no, or an observer that raises
all mean ``verified=False``. A handler's say-so is never evidence.

Observers are injectable: ``observer(arguments, output_text) -> (bool, evidence)``
or None for "cannot observe". They are blocking by nature and always run under
``asyncio.to_thread``.
"""
from __future__ import annotations

import asyncio
import os
import time
from typing import Any, Callable, Optional

from modules.contracts import (ActionController, ActionResult, Ev, Priority, Source,
                               ToolDefinition, make_event)
from modules.jlog import get_logger

_log = get_logger("CONTROLLERS")

Observation = Optional[tuple[bool, Any]]
Observer = Callable[[dict, str], Observation]

_TV_ACTIONS = ("tv_control", "tv_volume", "tv_launch_app", "tv_play_media",
               "tv_type", "tv_search")


def _evidence_list(evidence: Any) -> list[str]:
    if evidence is None or evidence == "":
        return []
    if isinstance(evidence, (list, tuple)):
        return [str(e) for e in evidence]
    return [str(evidence)]


class EngineController(ActionController):
    name = "engine"

    def __init__(self, engine: Any, *, bus: Any = None,
                 observers: Optional[dict[str, Observer]] = None,
                 tool_defs: Optional[list[ToolDefinition]] = None,
                 window_resolver: Optional[Callable[[str], Optional[dict]]] = None,
                 tv_readback: Optional[Callable[[], Optional[dict]]] = None,
                 permission_tier: Optional[str] = None) -> None:
        self._engine = engine
        self._bus = bus
        self._tool_defs = list(tool_defs or [])
        self._window_resolver = window_resolver
        self._tv_readback = tv_readback
        self._tier = permission_tier
        self._observers: dict[str, Observer] = {
            "workspace_write": self._observe_file_write,
            "launch_app": self._observe_app_launch,
        }
        for action in _TV_ACTIONS:
            self._observers[action] = self._observe_tv
        if observers:
            self._observers.update(observers)

    # ── ActionController ────────────────────────────────────────────────────
    def tools(self) -> list[ToolDefinition]:
        return list(self._tool_defs)

    async def execute(self, tool: str, arguments: dict[str, Any], *,
                      trace_id: str, user: str) -> ActionResult:
        arguments = dict(arguments or {})
        action_type = tool
        for d in self._tool_defs:
            if d.name == tool:
                action_type = d.action_type
                break
        self._emit(Ev.TOOL_START, trace_id, {
            "tool": tool, "action_type": action_type, "arguments": arguments,
            "user": user, "trace_id": trace_id})

        started = time.monotonic()
        try:
            result = await self._run(tool, action_type, arguments, trace_id, started)
        except Exception as exc:                      # never raises; the HUD must see an end
            _log.warn("controller failed", tool=tool, error=repr(exc))
            result = ActionResult(
                ok=False, tool=tool, action_type=action_type,
                output=f"{tool} failed: {exc}", error=f"{type(exc).__name__}: {exc}",
                duration_ms=(time.monotonic() - started) * 1000.0, trace_id=trace_id)
        self._emit(Ev.TOOL_RESULT, trace_id, {
            "tool": tool, "action_type": action_type, "ok": result.ok,
            "verified": result.verified, "evidence": list(result.evidence),
            "sentinel": result.sentinel, "denied": result.denied,
            "error": result.error, "duration_ms": result.duration_ms,
            "trace_id": trace_id})
        return result

    # ── internals ───────────────────────────────────────────────────────────
    async def _run(self, tool: str, action_type: str, arguments: dict,
                   trace_id: str, started: float) -> ActionResult:
        payload = {"action_type": action_type, **arguments}
        kwargs: dict[str, Any] = {"trace_id": trace_id}
        if self._tier is not None:
            kwargs["permission_tier"] = self._tier
        raw = await self._engine.execute_with_retry(payload, **kwargs)
        duration_ms = (time.monotonic() - started) * 1000.0
        result = ActionResult.from_engine_output(
            raw, tool=tool, action_type=action_type,
            duration_ms=duration_ms, trace_id=trace_id)
        updates: dict[str, Any] = {}
        if isinstance(raw, dict):
            updates["data"] = dict(raw)
            if raw.get("success") is False and result.ok:
                err = str(raw.get("error") or "action reported failure")
                updates.update(ok=False, error=err)
        elif result.ok:
            flagged = getattr(self._engine, "_is_failure", None)
            try:
                if callable(flagged) and flagged(raw, action_type):
                    updates.update(ok=False, error=result.output)
            except Exception:
                pass
        if updates:
            result = result.model_copy(update=updates)
        if result.ok:
            result = await self._observe(result, action_type, arguments)
        return result

    async def _observe(self, result: ActionResult, action_type: str,
                       arguments: dict) -> ActionResult:
        observer = self._observers.get(action_type)
        if observer is None:
            return result                              # unobserved: verified stays False
        try:
            seen = await asyncio.to_thread(observer, arguments, result.output)
        except Exception as exc:
            return result.model_copy(update={"evidence": [f"observation failed: {exc!r}"]})
        if not seen:
            return result
        ok, evidence = seen
        if not ok:
            return result.model_copy(update={"evidence": _evidence_list(evidence)})
        return result.model_copy(update={"verified": True,
                                         "evidence": _evidence_list(evidence)})

    def _emit(self, ev: Ev, trace_id: str, payload: dict) -> None:
        try:
            bus = self._bus
            if bus is None:
                from modules.event_bus import get_bus
                bus = get_bus()
            bus.publish(make_event(ev, Source.TOOL, payload, priority=Priority.TASK,
                                   corr=trace_id))
        except Exception as exc:                       # no bus (headless) is not a tool failure
            _log.info("event not published", event=ev.value, error=repr(exc))

    # ── default observers (blocking; always run via to_thread) ──────────────
    @staticmethod
    def _observe_file_write(arguments: dict, _output: str) -> Observation:
        target = arguments.get("target")
        if not isinstance(target, str) or "|" not in target:
            return None
        path = os.path.expanduser(target.partition("|")[0].strip())
        if not path:
            return None
        if os.path.exists(path):
            return True, f"os.path.exists({path}) -> True"
        return False, f"os.path.exists({path}) -> False"

    def _observe_app_launch(self, arguments: dict, _output: str) -> Observation:
        name = arguments.get("target")
        if not isinstance(name, str) or not name.strip():
            return None
        resolver = self._window_resolver
        if resolver is None:
            gui = getattr(self._engine, "human_gui_agent", None)
            resolver = getattr(gui, "resolve_window", None)
        if resolver is None:
            return None
        found = resolver(name.strip())
        if found:
            return True, f"window resolved: hwnd={found.get('hwnd')} pid={found.get('pid')}"
        return False, f"no window resolved for {name.strip()!r}"

    def _observe_tv(self, _arguments: dict, _output: str) -> Observation:
        readback = self._tv_readback
        if readback is None:
            readback = getattr(self._engine, "get_tv_status", None)
        if readback is None:
            return None
        state = readback()
        if not isinstance(state, dict):
            return None
        text = (f"tv readback: status={state.get('status')} power={state.get('power')} "
                f"app={state.get('app')}")
        # The readback proves the TV is up and answering AFTER the command. That is
        # evidence for a command that leaves it on (mute, volume, launch, type). It
        # is NOT evidence for a power command: the key is a toggle, so "on" could
        # equally mean a power-off that never landed. Those stay unverified, with
        # the readback kept as evidence of what was seen.
        command = str(_arguments.get("target") or "").lower()
        if any(word in command for word in ("power", "sleep", "wake", "turn off",
                                            "turn on", "switch off", "switch on")):
            return False, text + " (power toggle: direction not observable)"
        return (state.get("status") == "online" and state.get("power") == "on"), text
