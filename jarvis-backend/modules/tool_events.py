"""
tool_events.py -- what a running tool tells the HUD: tool.start, tool.progress, tool.result (M4A)
================================================================================================

The queued steps (modules/worker_loop.py) and the long tools publish here, and nowhere else.
Three rules, and they are kept in this file so that no caller has to remember them:

1. NO CONTENT. Every HUD client gets these events. They carry the name of the tool, the step,
   a stage from STAGES, a percentage and the time. Not the arguments, not the result, not the
   text of an error: a tool's argument is his mail or his message, word for word. A tool name
   comes from a model, so a name that does not look like one is "unknown".
2. NOT MORE THAN TWO A SECOND. tool.progress is held back here and not on the bus: the bus
   coalesces by event type, so two tools would overwrite each other. tool.start and tool.result
   are always sent, and nothing follows a result.
3. FROM ANY THREAD. Most tools work in a thread. A tool does not get handed its feed; it asks
   for the one it runs under: `report("writing the code", 40)`, and `stop_requested()` for a
   loop in a thread, which nothing else can stop.

All of it is AMBIENT: it is there to be seen, and the Orchestrator does not hear of it.
"""
from __future__ import annotations

import contextlib
import re
import threading
import time
import uuid
from contextvars import ContextVar
from typing import Any, Callable, Iterator, Optional

from modules.contracts import (Ev, Priority, Source, ToolProgressPayload, ToolResultPayload,
                               make_event)

MIN_GAP_S = 0.5
WORKING = "working"

#: The only words a stage can be. Anything else is shown as "working".
STAGES = frozenset({
    WORKING, "waiting for the desk", "finding another way",
    "reading the design", "reading the standards", "writing the code", "checking the code",
    "saving the files", "writing the proposal", "applying the change", "running the tests",
    "opening the pull request", "looking at the screen",
})

_SUMMARY = {"done": "completed", "failed": "did not succeed", "timed_out": "timed out",
            "cancelled": "cancelled", "refused": "not permitted"}
_NAME = re.compile(r"[a-z][a-z0-9_]{0,39}")

_current: ContextVar[Optional["ToolFeed"]] = ContextVar("jarvis_tool_feed", default=None)


def tool_name(raw: Any) -> str:
    name = str(raw or "").strip().lower()
    return name if _NAME.fullmatch(name) else "unknown"


class ToolFeed:
    """One card on the HUD. Never raises: a tool does not fail because nobody is watching."""

    def __init__(self, tool: Any, *, task_id: str = "", step: int = 1, steps: int = 1,
                 trace_id: str = "", bus: Any = None, gap_s: float = MIN_GAP_S,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.tool = tool_name(tool)
        self.task_id, self.step, self.steps = task_id, max(1, step), max(1, step, steps)
        self.trace_id = trace_id or uuid.uuid4().hex[:12]
        self.stop = threading.Event()              # asked to stop; the tool looks when it can
        self._bus, self._gap_s, self._clock = bus, gap_s, clock
        self._lock = threading.Lock()
        self._t0 = self._last = clock()
        self._stage, self._percent, self._over = WORKING, None, False

    def start(self) -> "ToolFeed":
        self._t0 = self._last = self._clock()
        self._send(Ev.TOOL_START, ToolProgressPayload(**self._body("running")))
        return self

    def progress(self, stage: Optional[str] = None, percent: Optional[float] = None) -> bool:
        """What it is doing now. Kept, and sent if the last one was long enough ago; the next
        call sends what this one could not. True = sent."""
        with self._lock:
            if stage is not None:
                self._stage = stage if stage in STAGES else WORKING
            if percent is not None:
                self._percent = min(100, max(0, int(percent)))
            now = self._clock()
            if self._over or now - self._last < self._gap_s:
                return False
            self._last = now
            self._send(Ev.TOOL_PROGRESS, ToolProgressPayload(**self._body("running")))
            return True

    def result(self, status: str, *, verified: bool = False) -> None:
        with self._lock:
            if self._over:
                return
            self._over = True
            ok = status == "done"
            body = self._body(status)
            if ok:
                body["percent"] = 100
            self._send(Ev.TOOL_RESULT, ToolResultPayload(
                **body, ok=ok, verified=ok and verified, denied=status == "refused",
                error=None if ok else body["summary"], duration_ms=body["elapsed_ms"]))

    def _body(self, status: str) -> dict:
        return {"trace_id": self.trace_id, "task_id": self.task_id, "tool": self.tool,
                "tool_name": self.tool, "step_index": self.step, "step_total": self.steps,
                "label": self.tool.replace("_", " "), "stage": self._stage,
                "percent": self._percent, "status": status, "summary": _SUMMARY.get(status, ""),
                "elapsed_ms": max(0, int((self._clock() - self._t0) * 1000))}

    def _send(self, ev: Ev, payload: ToolProgressPayload) -> None:
        try:
            bus = self._bus
            if bus is None:
                from modules.event_bus import get_bus
                bus = get_bus()
            bus.publish_threadsafe(make_event(ev, Source.TOOL, payload, corr=self.trace_id,
                                              priority=Priority.AMBIENT))
        except Exception:  # noqa: BLE001 -- no bus (a test, a boot without one), or a closed one
            pass


@contextlib.contextmanager
def carrying(feed: ToolFeed) -> Iterator[ToolFeed]:
    """What runs inside, in this task and in the threads it starts, reports to `feed`."""
    token = _current.set(feed)
    try:
        yield feed
    finally:
        _current.reset(token)


def current() -> Optional[ToolFeed]:
    return _current.get()


def report(stage: Optional[str] = None, percent: Optional[float] = None) -> None:
    feed = _current.get()
    if feed is not None:
        feed.progress(stage, percent)


def stop_requested() -> bool:
    feed = _current.get()
    return feed is not None and feed.stop.is_set()
