"""
WebSocket hub for the React HUD (blueprint 2.3 / 2.7 / 3.4, WP-1.4).

Every client owns a bounded frame deque and a dedicated writer task, so one stalled
socket can never delay a healthy one and a publisher never awaits a socket.

Sequence numbers -- READ THIS before writing gap detection
----------------------------------------------------------
* `seq`  is the bus sequence: process-global. A client legitimately skips seqs
         (VOICE_PARTIAL filtered for caption-off clients, coalesced frames dropped
         under backpressure), so `seq` has gaps BY DESIGN.
* `cseq` is per-client and stamped by the writer at SEND time, immediately before the
         frame goes out. It is therefore gap-free within one connection by
         construction. WP-1.5's HUD gap detection MUST use `cseq`, never `seq`.

Backpressure: capacity 256 frames per client. On overflow the oldest coalescable
frame is dropped; if none is coalescable the client is closed with code 1013.

Legacy callers (`send_ui_update` / `schedule_ui_update` with plain dicts) are wrapped
into JarvisEvents; `to_wire()` flattens the original keys back to the top level.
"""

from __future__ import annotations

import asyncio
import collections
import time
from typing import Any, Callable, Optional

from modules.contracts import COALESCED, Ev, JarvisEvent, Source, make_event
from modules.jlog import get_logger

_log = get_logger("WS")

CAPACITY = 256
BUS_SUB_NAME = "ws_hub"
BUS_SUB_MAXSIZE = 4096
_COALESCED_VALUES = frozenset(e.value for e in COALESCED)
_LEGACY_AGENT = {"agent_step": Ev.AGENT_STEP, "agent_confirm": Ev.AGENT_CONFIRM,
                 "agent_parked": Ev.AGENT_PARKED}


class _Client:
    __slots__ = ("ws", "frames", "wake", "cseq", "captions", "task")

    def __init__(self, ws: Any) -> None:
        self.ws = ws
        self.frames: collections.deque = collections.deque()
        self.wake: Optional[asyncio.Event] = None   # created on the loop that runs the writer
        self.cseq = 0
        self.captions = False
        self.task: Optional["asyncio.Task[None]"] = None


_clients: dict[Any, _Client] = {}
_app_loop: Optional[asyncio.AbstractEventLoop] = None
_bus: Any = None
_unsub: Optional[Callable[[], None]] = None
_writers: set["asyncio.Task[Any]"] = set()
_closers: set["asyncio.Task[Any]"] = set()
_frames_sent = 0
_coalesced_dropped = 0
_closed_slow = 0
_last_log: dict[str, float] = {}


def _warn(key: str, msg: str, **kv: Any) -> None:
    """Rate-limited (1 per 5 s per key) so a flapping socket cannot flood the log."""
    try:
        now = time.monotonic()
        if now - _last_log.get(key, -1e9) >= 5.0:
            _last_log[key] = now
            _log.warn(msg, **kv)
    except Exception:  # noqa: BLE001
        pass


# ── lifecycle ───────────────────────────────────────────────────────────────
def set_app_loop(loop: asyncio.AbstractEventLoop) -> None:
    global _app_loop
    _app_loop = loop


def _start_writer(client: _Client) -> None:
    """Must run on the loop that owns the socket. Idempotent."""
    if client.task is not None or _clients.get(client.ws) is not client:
        return
    client.wake = asyncio.Event()
    if client.frames:
        client.wake.set()
    task = asyncio.get_running_loop().create_task(_writer(client), name="ws:writer")
    client.task = task
    _writers.add(task)
    task.add_done_callback(_writers.discard)


def register_client(ws: Any) -> None:
    try:
        if ws in _clients:
            return
        client = _Client(ws)
        _clients[ws] = client
        try:
            asyncio.get_running_loop()
            on_loop = _app_loop is None or asyncio.get_running_loop() is _app_loop
        except RuntimeError:
            on_loop = False
        if on_loop:
            _start_writer(client)
        elif _app_loop is not None and _app_loop.is_running():
            _app_loop.call_soon_threadsafe(_start_writer, client)
        # else: no loop at all -- the writer starts lazily on first broadcast
    except Exception as exc:  # noqa: BLE001
        _warn("register", "register_client failed", error=f"{type(exc).__name__}: {exc}")


def unregister_client(ws: Any) -> None:
    try:
        client = _clients.pop(ws, None)
        if client is None:
            return
        client.frames.clear()
        task = client.task
        if task is not None and not task.done():
            try:
                if task is not asyncio.current_task():
                    task.cancel()
            except RuntimeError:       # no running loop in this thread
                task.cancel()
    except Exception as exc:  # noqa: BLE001
        _warn("unregister", "unregister_client failed", error=f"{type(exc).__name__}: {exc}")


def set_captions(ws: Any, enabled: bool) -> None:
    client = _clients.get(ws)
    if client is not None:
        client.captions = bool(enabled)


def hub_stats() -> dict[str, int]:
    return {"clients": len(_clients), "frames_sent": _frames_sent,
            "coalesced_dropped": _coalesced_dropped, "closed_slow": _closed_slow}


# ── the writer: the only code that talks to a socket ────────────────────────
async def _writer(client: _Client) -> None:
    global _frames_sent
    ws = client.ws
    wake = client.wake
    assert wake is not None
    try:
        while True:
            await wake.wait()
            wake.clear()
            while client.frames:
                frame = client.frames.popleft()
                state = getattr(ws, "client_state", None)
                if state is not None and getattr(state, "value", None) != 1:
                    unregister_client(ws)
                    return
                out = dict(frame)                  # never mutate a frame shared between clients
                client.cseq += 1
                out["cseq"] = client.cseq
                await ws.send_json(out)
                _frames_sent += 1
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 -- a dead socket just leaves
        _warn("send", "client send failed; dropping client", error=f"{type(exc).__name__}: {exc}")
        unregister_client(ws)


async def _close_slow(ws: Any) -> None:
    try:
        await ws.close(code=1013)
    except Exception:  # noqa: BLE001
        pass


def _is_coalescable(frame: dict[str, Any]) -> bool:
    if frame.get("ev") in _COALESCED_VALUES:
        return True
    return frame.get("type") == "telemetry" and frame.get("status") == "sync"


def _enqueue(client: _Client, frame: dict[str, Any]) -> None:
    global _coalesced_dropped, _closed_slow
    if len(client.frames) >= CAPACITY:
        victim = None
        for idx, queued in enumerate(client.frames):
            if _is_coalescable(queued):
                victim = idx
                break
        if victim is None:
            _closed_slow += 1
            _warn("slow", "client too slow, closing 1013")
            ws = client.ws
            unregister_client(ws)
            try:
                task = asyncio.get_running_loop().create_task(_close_slow(ws))
                _closers.add(task)
                task.add_done_callback(_closers.discard)
            except RuntimeError:
                pass
            return
        del client.frames[victim]
        _coalesced_dropped += 1
    client.frames.append(frame)
    if client.wake is not None:
        client.wake.set()


def send_to_client(ws: Any, payload: dict[str, Any]) -> bool:
    """Enqueue one frame for ONE client (writer stamps cseq). Loop thread. Never raises."""
    try:
        client = _clients.get(ws)
        if client is None or not isinstance(payload, dict):
            return False
        if client.task is None:
            try:
                asyncio.get_running_loop()
                _start_writer(client)
            except RuntimeError:
                pass
        _enqueue(client, dict(payload))
        return True
    except Exception as exc:  # noqa: BLE001
        _warn("send_to", "send_to_client failed", error=f"{type(exc).__name__}: {exc}")
        return False


def schedule_to_client(ws: Any, payload: dict[str, Any]) -> None:
    """Thread-safe variant of send_to_client. Never raises."""
    loop = _app_loop
    if loop is None or not loop.is_running():
        return
    try:
        loop.call_soon_threadsafe(send_to_client, ws, payload)
    except Exception as exc:  # noqa: BLE001
        _warn("sched_to", "schedule_to_client failed", error=f"{type(exc).__name__}: {exc}")


def _fanout(evt: JarvisEvent) -> None:
    """Synchronous fan-out onto client queues. Loop thread only."""
    frame = evt.to_wire()
    is_partial = evt.type is Ev.VOICE_PARTIAL
    for client in list(_clients.values()):
        if is_partial and not client.captions:
            continue
        if client.task is None:
            _start_writer(client)
        _enqueue(client, frame)


async def broadcast(evt: JarvisEvent) -> None:
    try:
        _fanout(evt)
    except Exception as exc:  # noqa: BLE001
        _warn("broadcast", "broadcast failed", error=f"{type(exc).__name__}: {exc}")


def attach_bus(bus: Any) -> Callable[[], None]:
    global _bus, _unsub
    detach_prev = _unsub
    if detach_prev is not None:
        try:
            detach_prev()
        except Exception:  # noqa: BLE001
            pass
    _unsub = bus.subscribe("*", _fanout, name=BUS_SUB_NAME, maxsize=BUS_SUB_MAXSIZE)
    _bus = bus
    unsub = _unsub

    def detach() -> None:
        global _bus, _unsub
        try:
            unsub()
        finally:
            if _unsub is unsub:
                _unsub = None
                _bus = None

    return detach


# ── legacy dict wrapping ────────────────────────────────────────────────────
def _to_event(payload: Any) -> Optional[JarvisEvent]:
    if not isinstance(payload, dict):
        return None
    kind = payload.get("type")
    body = {k: v for k, v in payload.items() if k != "type"}
    if kind == "gesture_state":
        return make_event(Ev.GESTURE_STATE, Source.GESTURE, body)
    if kind in _LEGACY_AGENT:
        return make_event(_LEGACY_AGENT[kind], Source.BRAIN, body)
    if kind == "ui_state":
        return make_event(Ev.HUD_STATE, Source.HUD, body)
    if "status" in payload:
        return make_event(Ev.VOICE_STATE, Source.SYSTEM, {"legacy": dict(payload)})
    return make_event(Ev.HUD_STATE, Source.SYSTEM, {"legacy": dict(payload)})


async def send_ui_update(payload: dict[str, Any]) -> None:
    """Legacy entry point. Never raises, never waits on a socket."""
    try:
        evt = _to_event(payload)
        if evt is None:
            return
        if _bus is not None:
            _bus.publish(evt)
        else:
            await broadcast(evt)
    except Exception as exc:  # noqa: BLE001
        _warn("send_ui", "send_ui_update failed", error=f"{type(exc).__name__}: {exc}")


def schedule_ui_update(payload: dict[str, Any]) -> None:
    """Thread-safe: hand a legacy dict to the hub from any thread (e.g. MacroAgent)."""
    loop = _app_loop
    if loop is None or not loop.is_running():
        return
    try:
        evt = _to_event(payload)
        if evt is None:
            return
        if _bus is not None:
            _bus.publish_threadsafe(evt)
        else:
            loop.call_soon_threadsafe(_fanout_safe, evt)
    except Exception as exc:  # noqa: BLE001
        _warn("sched_ui", "schedule_ui_update failed", error=f"{type(exc).__name__}: {exc}")


def _fanout_safe(evt: JarvisEvent) -> None:
    try:
        _fanout(evt)
    except Exception as exc:  # noqa: BLE001
        _warn("broadcast", "fan-out failed", error=f"{type(exc).__name__}: {exc}")


def _reset_for_tests() -> None:
    global _app_loop, _bus, _unsub, _frames_sent, _coalesced_dropped, _closed_slow
    if _unsub is not None:
        try:
            _unsub()
        except Exception:  # noqa: BLE001
            pass
    for task in list(_writers) + list(_closers):
        try:
            task.cancel()
        except Exception:  # noqa: BLE001
            pass
    _writers.clear()
    _closers.clear()
    _clients.clear()
    _app_loop = None
    _bus = None
    _unsub = None
    _frames_sent = _coalesced_dropped = _closed_slow = 0
    _last_log.clear()
