"""ws_commands.py -- WP-1.5: the client->server half of /ws, kept importable without main.py.

`hud.command` frames arrive as text on the HUD socket. This module owns the pure
parts (parse, rate limit, priority) and the reader loop itself; main.py's
`_ws_reader` is a thin wrapper that injects the real bus / socket_manager /
speaker. Nothing here touches a socket except through the injected `send`.
"""
from __future__ import annotations

import json
import time
from typing import Any, Callable, Optional

from modules import absence_lock
from modules.contracts import Ev, HudCommandPayload, Priority, Source, make_event
from modules.jlog import get_logger

_log = get_logger("WS")

RATE_LIMIT = 20
RATE_WINDOW_S = 1.0
SCHEMA = 1


def parse_command(text: Any) -> Optional[HudCommandPayload]:
    """`{"ev":"hud.command","p":{"cmd":..,"args":{..}}}` -> payload, else None. Never raises."""
    try:
        data = json.loads(text)
        if not isinstance(data, dict) or data.get("ev") != "hud.command":
            return None
        p = data.get("p")
        if not isinstance(p, dict):
            return None
        return HudCommandPayload(**p)
    except Exception:  # noqa: BLE001 -- malformed input is simply ignored
        return None


def priority_for(cmd: str) -> Priority:
    return Priority.SAFETY if cmd == "stop" else Priority.USER


class RateLimiter:
    """At most `limit` allowed calls in any rolling `window` seconds."""

    def __init__(self, limit: int = RATE_LIMIT, window: float = RATE_WINDOW_S,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.limit = limit
        self.window = window
        self._clock = clock
        self._stamps: list[float] = []

    def allow(self) -> bool:
        now = self._clock()
        cutoff = now - self.window
        self._stamps = [t for t in self._stamps if t > cutoff]
        if len(self._stamps) >= self.limit:
            return False
        self._stamps.append(now)
        return True


def build_hello(bus_getter: Callable[[], Any]) -> dict[str, Any]:
    """The first frame a client receives. No bus -> empty snapshot, seq 0."""
    snapshot: dict[str, Any] = {}
    server_seq = 0
    try:
        bus = bus_getter()
        snapshot = bus.snapshot()
        server_seq = bus.last_seq()
    except Exception:  # noqa: BLE001
        snapshot, server_seq = {}, 0
    p: dict[str, Any] = {"snapshot": snapshot, "server_seq": server_seq, "schema": SCHEMA}
    # A HUD that opens or reconnects while he is away starts locked. One that comes back
    # to a restarted server is not left behind a lock nobody holds any more.
    if absence_lock.LOCK.up:
        p["absence_lock"] = True
    return {"ev": "sys.hello", "p": p}


class Deps:
    """Everything the reader needs from the outside world, injectable."""

    def __init__(self, *, bus_getter: Callable[[], Any],
                 send: Callable[[Any, dict], None],
                 stop_audio: Callable[[], Any] = lambda: None,
                 set_captions: Callable[[Any, bool], None] = lambda ws, on: None,
                 clock: Callable[[], float] = time.time) -> None:
        self.bus_getter = bus_getter
        self.send = send
        self.stop_audio = stop_audio
        self.set_captions = set_captions
        self.clock = clock


def handle_command(websocket: Any, cmd: HudCommandPayload, deps: Deps) -> None:
    """Local handling + publish. Never raises."""
    try:
        args = cmd.args or {}
        if cmd.cmd == "ping":
            deps.send(websocket, {"ev": "sys.pong",
                                  "p": {"t": args.get("t"), "server_ts": deps.clock()}})
        elif cmd.cmd == "snapshot":
            if "captions" in args:
                deps.set_captions(websocket, bool(args.get("captions")))
            deps.send(websocket, build_hello(deps.bus_getter))
        elif cmd.cmd == "stop":
            try:
                deps.stop_audio()
            except Exception as exc:  # noqa: BLE001
                _log.warn("stop_audio failed", error=f"{type(exc).__name__}: {exc}")
        elif cmd.cmd == "ambient.dismiss" and absence_lock.desk_locked():
            return                           # behind the lock there is no chip to click
        # ping/snapshot are answered locally only; everything else goes to the bus
        if cmd.cmd in ("ping", "snapshot"):
            return
        try:
            bus = deps.bus_getter()
        except Exception:  # noqa: BLE001 -- no bus: degrade, command not published
            return
        bus.publish(make_event(Ev.HUD_COMMAND, Source.HUD, cmd,
                               priority=priority_for(cmd.cmd)))
    except Exception as exc:  # noqa: BLE001
        _log.warn("command handling failed", error=f"{type(exc).__name__}: {exc}")


async def reader_loop(websocket: Any, gone: Any, *, origin_ok: bool, deps: Deps,
                      on_close: Callable[[], None]) -> None:
    """The one reader on this socket. Disconnect duty + hud.command intake."""
    limiter = RateLimiter()
    bad = dropped = 0
    warned_origin = False
    try:
        while True:
            message = await websocket.receive()
            mtype = message.get("type")
            if mtype == "websocket.disconnect":
                break
            text = message.get("text")
            if text is None:
                continue
            if not origin_ok:
                if not warned_origin:
                    warned_origin = True
                    _log.warn("hud.command ignored: origin not accepted")
                continue
            if not limiter.allow():
                dropped += 1
                if dropped == 1 or dropped % 100 == 0:
                    _log.warn("hud.command rate limit hit", dropped=dropped)
                continue
            cmd = parse_command(text)
            if cmd is None:
                bad += 1
                if bad == 1 or bad % 100 == 0:
                    _log.warn("invalid hud.command ignored", bad=bad)
                continue
            handle_command(websocket, cmd, deps)
    except Exception:  # noqa: BLE001
        # A closed socket, a cancelled task, a receive after disconnect.
        pass
    finally:
        try:
            gone.set()
        finally:
            on_close()
