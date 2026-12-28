"""event_bus.py -- the in-process event bus (blueprint section 2.3 and 3.4).

Decisions
---------
D1  COALESCED event types (cursor, levels, telemetry...) are held in one slot per
    (type, source) and sequenced at FLUSH time, so `seq` is gap-free and strictly
    increasing in delivery order. `publish()` therefore returns a coalesced event
    unsequenced (seq 0).
D2  The stimulus queue is bounded. When it is full the INCOMING event is dropped
    and counted in `stimulus_dropped`; events already queued are never evicted.
D3  `subscribe` rejects a pattern that cannot match any known event type with
    ValueError, so a typo fails at wiring time instead of silently never firing.

Every subscriber owns a bounded queue and a worker task, so a slow handler can
never stall a publisher or a peer subscriber.
"""
from __future__ import annotations

import asyncio
import inspect
import itertools
import threading
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Literal, Optional, Union

from modules.contracts import COALESCED, Ev, JarvisEvent, Priority
from modules.jlog import get_logger

STATE_TYPES = frozenset({Ev.VOICE_STATE, Ev.GESTURE_STATE, Ev.SYS_TELEMETRY,
                         Ev.SCREEN_CONTEXT, Ev.VISION_PRESENCE, Ev.AMBIENT_STATE})
STIMULUS_TYPES = frozenset({Ev.VOICE_FINAL, Ev.VOICE_WAKE, Ev.HUD_COMMAND, Ev.GESTURE_INTENT,
                            Ev.VISION_PRESENCE, Ev.VISION_STRANGER, Ev.STIMULUS, Ev.SYS_ALERT,
                            Ev.TOOL_RESULT})
COALESCE_S = 0.033
STIMULUS_MAX = 1024
_EV_VALUES = frozenset(e.value for e in Ev)
_SEQ = itertools.count(1)      # process-wide
_log = get_logger("BUS")

Handler = Callable[[JarvisEvent], Union[None, Awaitable[None]]]
Overflow = Literal["drop_oldest", "drop_new"]


@dataclass(eq=False)
class _Sub:
    name: str
    pattern: str
    handler: Handler
    overflow: str
    queue: "asyncio.Queue[JarvisEvent]"
    exact: Optional[str] = None
    prefix: Optional[str] = None
    all: bool = False
    task: Optional["asyncio.Task[None]"] = None
    delivered: int = 0
    dropped: int = 0
    errors: int = 0

    def matches(self, value: str) -> bool:
        if self.all:
            return True
        if self.exact is not None:
            return value == self.exact
        return self.prefix is not None and value.startswith(self.prefix)


class EventBus:
    def __init__(self, loop: asyncio.AbstractEventLoop, *, coalesce_s: float = COALESCE_S,
                 stimulus_max: int = STIMULUS_MAX) -> None:
        self._loop = loop
        self._thread_id = threading.get_ident()
        self._coalesce_s = coalesce_s
        self._subs: list[_Sub] = []
        self._tasks: set["asyncio.Task[Any]"] = set()
        self._slots: dict[tuple[Ev, Any], JarvisEvent] = {}
        self._state: dict[str, JarvisEvent] = {}
        self._stimulus: "asyncio.PriorityQueue[tuple[int, int, JarvisEvent]]" = \
            asyncio.PriorityQueue(maxsize=stimulus_max)
        self._closed = False
        self._last_seq = 0
        self._warned_offloop = False
        self._published = 0
        self._delivered = 0
        self._dropped = 0
        self._superseded = 0
        self._handler_errors = 0
        self._stimulus_queued = 0
        self._stimulus_dropped = 0
        self._threadsafe_dropped = 0
        self._track(loop.create_task(self._coalesce_loop(), name="bus:coalesce"))

    # ── internals ───────────────────────────────────────────────────────────
    def _track(self, task: "asyncio.Task[Any]") -> "asyncio.Task[Any]":
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def _stamp(self, evt: JarvisEvent) -> JarvisEvent:
        seq = next(_SEQ)
        self._last_seq = seq
        return evt.model_copy(update={"seq": seq})

    def _dispatch(self, evt: JarvisEvent) -> None:
        value = evt.type.value
        for sub in list(self._subs):
            if sub.matches(value):
                self._offer(sub, evt)

    def _offer(self, sub: _Sub, evt: JarvisEvent) -> None:
        if sub.queue.full():
            if sub.overflow == "drop_new":
                self._count_drop(sub)
                return
            try:
                sub.queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
            self._count_drop(sub)
        try:
            sub.queue.put_nowait(evt)
        except asyncio.QueueFull:
            self._count_drop(sub)
            return
        sub.delivered += 1
        self._delivered += 1

    def _count_drop(self, sub: _Sub) -> None:
        sub.dropped += 1
        self._dropped += 1
        if sub.dropped == 1 or sub.dropped % 1000 == 0:
            _log.warn("subscriber queue overflow", sub=sub.name, dropped=sub.dropped,
                      policy=sub.overflow)

    async def _coalesce_loop(self) -> None:
        while True:
            await asyncio.sleep(self._coalesce_s)
            try:
                self._flush()
            except Exception as exc:  # noqa: BLE001 -- the ticker must outlive a bad flush
                _log.error("coalesce flush failed", error=f"{type(exc).__name__}: {exc}")

    def _flush(self) -> None:
        if not self._slots:
            return
        pending, self._slots = self._slots, {}
        for evt in pending.values():
            stamped = self._stamp(evt)
            if stamped.type in STATE_TYPES:
                self._state[stamped.type.value] = stamped
            self._dispatch(stamped)

    async def _worker(self, sub: _Sub) -> None:
        while True:
            evt = await sub.queue.get()
            try:
                result = sub.handler(evt)
                if inspect.isawaitable(result):
                    await result
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 -- a handler must not kill its worker
                sub.errors += 1
                self._handler_errors += 1
                if sub.errors == 1 or sub.errors % 100 == 0:
                    _log.error("handler raised", sub=sub.name, errors=sub.errors,
                               error=f"{type(exc).__name__}: {exc}")

    def _remove(self, sub: _Sub) -> None:
        if sub in self._subs:
            self._subs.remove(sub)
        if sub.task is not None and not sub.task.done():
            sub.task.cancel()

    # ── publishing ──────────────────────────────────────────────────────────
    def publish(self, evt: JarvisEvent) -> JarvisEvent:
        if not isinstance(evt, JarvisEvent):
            raise TypeError(f"publish() needs a JarvisEvent, got {type(evt).__name__}")
        if self._closed:
            return evt
        if threading.get_ident() != self._thread_id:
            if not self._warned_offloop:
                self._warned_offloop = True
                _log.warn("publish() called off the loop thread; routed via publish_threadsafe")
            self.publish_threadsafe(evt)
            return evt
        self._published += 1
        if evt.type in COALESCED and evt.priority == Priority.SAFETY:
            # "He was stopped" does not wait for the next flush, and an older level that
            # does must not come out after it.
            if self._slots.pop((evt.type, evt.source), None) is not None:
                self._superseded += 1
        elif evt.type in COALESCED:
            key = (evt.type, evt.source)
            if key in self._slots:
                self._superseded += 1
            self._slots[key] = evt
            return evt
        stamped = self._stamp(evt)
        if stamped.type in STATE_TYPES:
            self._state[stamped.type.value] = stamped
        self._dispatch(stamped)
        if stamped.priority <= Priority.PROACTIVE and stamped.type in STIMULUS_TYPES:
            try:
                self._stimulus.put_nowait((int(stamped.priority), stamped.seq, stamped))
                self._stimulus_queued += 1
            except asyncio.QueueFull:
                self._stimulus_dropped += 1
                n = self._stimulus_dropped
                if n == 1 or n % 100 == 0:
                    _log.warn("stimulus queue full, incoming dropped", dropped=n)
        return stamped

    def publish_threadsafe(self, evt: JarvisEvent) -> None:
        if not isinstance(evt, JarvisEvent):
            raise TypeError(f"publish_threadsafe() needs a JarvisEvent, got {type(evt).__name__}")
        if self._closed:
            self._threadsafe_dropped += 1
            return
        try:
            self._loop.call_soon_threadsafe(self.publish, evt)
        except RuntimeError:           # the loop is closed; a sensor thread must not die of it
            self._threadsafe_dropped += 1

    # ── subscribing ─────────────────────────────────────────────────────────
    def subscribe(self, pattern: Union[str, Ev], handler: Handler, *, name: str,
                  maxsize: int = 256, overflow: Overflow = "drop_oldest") -> Callable[[], None]:
        if threading.get_ident() != self._thread_id:
            raise RuntimeError("subscribe() must be called on the loop thread")
        if self._closed:
            raise RuntimeError("event bus is closed")
        text = pattern.value if isinstance(pattern, Ev) else str(pattern)
        exact: Optional[str] = None
        prefix: Optional[str] = None
        is_all = False
        if text == "*":
            is_all = True
        elif text.endswith(".*"):
            prefix = text[:-1]
            if not any(v.startswith(prefix) for v in _EV_VALUES):
                raise ValueError(f"pattern {text!r} matches no event type")
        elif text in _EV_VALUES:
            exact = text
        else:
            raise ValueError(f"unknown event pattern {text!r}")
        if not name:
            raise ValueError("subscriber name must be non-empty")
        if any(s.name == name for s in self._subs):
            raise ValueError(f"duplicate subscriber name {name!r}")
        if maxsize < 1:
            raise ValueError("maxsize must be >= 1")
        if overflow not in ("drop_oldest", "drop_new"):
            raise ValueError(f"bad overflow policy {overflow!r}")
        sub = _Sub(name=name, pattern=text, handler=handler, overflow=overflow,
                   queue=asyncio.Queue(maxsize=maxsize), exact=exact, prefix=prefix, all=is_all)
        sub.task = self._loop.create_task(self._worker(sub), name=f"bus:sub:{name}")
        self._track(sub.task)
        self._subs.append(sub)

        def unsubscribe() -> None:
            if threading.get_ident() == self._thread_id:
                self._remove(sub)
                return
            try:
                self._loop.call_soon_threadsafe(self._remove, sub)
            except RuntimeError:
                pass

        return unsubscribe

    async def next_stimulus(self) -> JarvisEvent:
        """Highest-priority pending stimulus. For the Orchestrator only."""
        _pri, _seq, evt = await self._stimulus.get()
        return evt

    # ── introspection ───────────────────────────────────────────────────────
    def snapshot(self) -> dict[str, dict[str, Any]]:
        return {key: evt.to_wire() for key, evt in self._state.items()}

    def stats(self) -> dict[str, int]:
        return {
            "published": self._published,
            "delivered": self._delivered,
            "dropped": self._dropped,
            "superseded": self._superseded,
            "handler_errors": self._handler_errors,
            "stimulus_queued": self._stimulus_queued,
            "stimulus_dropped": self._stimulus_dropped,
            "stimulus_pending": self._stimulus.qsize(),
            "threadsafe_dropped": self._threadsafe_dropped,
            "subscribers": len(self._subs),
            "last_seq": self._last_seq,
        }

    def last_seq(self) -> int:
        return self._last_seq

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        current = asyncio.current_task()
        tasks = [t for t in self._tasks if not t.done() and t is not current]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._subs.clear()
        self._slots.clear()


_BUS: Optional[EventBus] = None


def set_bus(bus: Optional[EventBus]) -> None:
    global _BUS
    _BUS = bus


def get_bus() -> EventBus:
    if _BUS is None:
        raise RuntimeError("event bus not initialised")
    return _BUS
