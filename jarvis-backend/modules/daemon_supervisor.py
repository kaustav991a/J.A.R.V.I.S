"""
daemon_supervisor.py — In-Process Daemon Health-Restart (Roadmap §3.1, WP-1.7)
==============================================================================

The standalone watchdog.py keeps the whole *server* alive. This supervisor is the
finer-grained complement: it keeps the long-running *background daemons* alive
WITHOUT a full server bounce. Three kinds are watched:

- asyncio-task daemons (proactive agent, overwatch, routines, worker, governor):
  a task found `done()` (crashed / returned) is re-spawned from its factory.
  A cancelled task (graceful shutdown) is NOT restarted.
- `SensorDaemon`s (WP-1.1): unhealthy when the thread died or the heartbeat is
  older than 3 x BEAT_EVERY_S; restarted with stop() + start() off the loop.
- plain thread daemons (`adopt_thread`): unhealthy when `is_alive()` is False or
  the optional beat age is older than 3 x beat_every_s.

Every health TRANSITION is published once as `Ev.SYS_DAEMON` (DaemonHealth).
A per-daemon restart cap stops a hard-failing daemon spinning forever; hitting
it alerts the owner exactly once.
"""

from __future__ import annotations

import asyncio
import time
from typing import Callable, Optional

from modules.contracts import DaemonHealth, Ev, JarvisEvent, Source, make_event
from modules.jlog import get_logger

_log = get_logger("SUPERVISOR")


def _default_publish(evt: JarvisEvent) -> None:
    try:
        from modules.event_bus import get_bus
        get_bus().publish(evt)
    except Exception:  # noqa: BLE001 — no bus (yet/any more) is not the supervisor's problem
        pass


class DaemonSupervisor:
    # Phase 4 item 8: a daemon that stays healthy this long earns one restart
    # credit back, so transient crash storms (network flap, provider outage)
    # can't permanently exhaust the cap and disable a daemon forever.
    RESTART_DECAY_SECS = 600.0
    RESTART_TIMEOUT_S = 10.0

    def __init__(self, check_interval: float = 5.0, max_restarts: int = 10,
                 should_continue=None,
                 publish: Optional[Callable[[JarvisEvent], None]] = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.check_interval = check_interval
        self.max_restarts = max_restarts
        # Optional () -> bool guard; when it returns False (e.g. during shutdown)
        # the supervisor stops and never restarts a cleanly-exited daemon.
        self.should_continue = should_continue or (lambda: True)
        self.is_running = True
        self._publish = publish or _default_publish
        self._clock = clock
        # name -> entry dict. Common keys: kind, restarts, last_restart, state,
        # error. task: factory/task. sensor: daemon. thread: is_alive/restart/
        # beat_age/beat_every_s/stop.
        self._daemons: dict[str, dict] = {}

    # ---- adoption -----------------------------------------------------------
    def adopt(self, name: str, factory, task: asyncio.Task) -> None:
        """Track an already-spawned daemon task plus a factory to recreate it.

        `factory` is a zero-arg callable returning the daemon's coroutine
        (e.g. `lambda: proactive_agent.start()`).
        """
        self._daemons[name] = {"kind": "task", "factory": factory, "task": task,
                               "restarts": 0, "last_restart": None,
                               "state": "running", "error": None}

    def adopt_sensor(self, daemon) -> None:
        """Watch a `SensorDaemon`; restart it when its thread dies or beats stall."""
        self._daemons[daemon.name] = {"kind": "sensor", "daemon": daemon,
                                      "restarts": 0, "last_restart": None,
                                      "state": "running", "error": None}

    def adopt_thread(self, name: str, is_alive: Callable[[], bool],
                     restart: Callable[[], None],
                     beat_age: Callable[[], Optional[float]] = lambda: None,
                     beat_every_s: float = 2.0,
                     stop: Optional[Callable[[], None]] = None) -> None:
        """Watch a plain thread daemon via liveness callbacks."""
        self._daemons[name] = {"kind": "thread", "is_alive": is_alive, "restart": restart,
                               "beat_age": beat_age, "beat_every_s": beat_every_s,
                               "stop": stop, "restarts": 0, "last_restart": None,
                               "state": "running", "error": None}

    # ---- helpers ------------------------------------------------------------
    def _respawn(self, name: str) -> None:
        d = self._daemons[name]
        d["task"] = asyncio.create_task(d["factory"](), name=f"daemon:{name}")
        d["last_restart"] = self._clock()

    def _transition(self, name: str, state: str, error: Optional[str] = None) -> None:
        """Publish SYS_DAEMON only when the state actually changes."""
        d = self._daemons[name]
        if d["state"] == state and d["error"] == error:
            return
        d["state"], d["error"] = state, error
        try:
            self._publish(make_event(
                Ev.SYS_DAEMON, Source.SYSTEM,
                DaemonHealth(name=name, state=state, restarts=d["restarts"], error=error)))
        except Exception as exc:  # noqa: BLE001
            _log.error("publish failed", daemon=name, error=repr(exc))

    async def _alert_owner(self, name: str) -> None:
        """Phase 4 item 8: a daemon left down is a silent capability loss —
        tell the owner wherever he is instead of only logging it."""
        try:
            from modules.owner_notify import notify_owner
            await notify_owner(
                f"Sir, my '{name}' background daemon kept crashing and has hit "
                f"its restart cap — I've left it offline. Its duties are "
                f"suspended until the next system restart.",
            )
        except Exception as e:  # noqa: BLE001
            _log.error(f"owner alert failed: {e}")

    def _decay(self, name: str, d: dict) -> None:
        """One restart credit back per healthy stretch."""
        if (d["restarts"] > 0 and d.get("last_restart") is not None
                and self._clock() - d["last_restart"] > self.RESTART_DECAY_SECS):
            d["restarts"] -= 1
            d["last_restart"] = self._clock()
            _log.info(f"Daemon '{name}' healthy for {int(self.RESTART_DECAY_SECS)}s — "
                      f"restart credit restored ({d['restarts']}/{self.max_restarts} used).")

    async def _give_up(self, name: str, d: dict, reason: str) -> None:
        _log.warn(f"Daemon '{name}' hit the restart cap ({self.max_restarts}) — leaving it down.")
        d["given_up"] = True
        if d["kind"] == "task":
            d["task"] = None
        self._transition(name, "failed", reason)
        await self._alert_owner(name)

    # ---- probes (return reason string when unhealthy, else None) ------------
    def _probe_sensor(self, d: dict) -> Optional[str]:
        daemon = d["daemon"]
        thread = getattr(daemon, "_thread", None)
        if thread is None:
            return None  # never started — not ours to start
        if not thread.is_alive():
            return "thread died"
        if self._in_grace(d, 3 * daemon.BEAT_EVERY_S):
            return None
        age = daemon.health().last_beat_age_s
        if age is not None and age > 3 * daemon.BEAT_EVERY_S:
            return f"heartbeat stalled ({age:.1f}s)"
        return None

    def _probe_thread(self, d: dict) -> Optional[str]:
        if not d["is_alive"]():
            return "thread died"
        if self._in_grace(d, 3 * d["beat_every_s"]):
            return None
        age = d["beat_age"]()
        if age is not None and age > 3 * d["beat_every_s"]:
            return f"heartbeat stalled ({age:.1f}s)"
        return None

    def _in_grace(self, d: dict, window: float) -> bool:
        lr = d.get("last_restart")
        return lr is not None and (self._clock() - lr) <= window

    def _probe_task(self, d: dict) -> Optional[str]:
        task = d["task"]
        if task is None or not task.done() or task.cancelled():
            return None
        try:
            exc = task.exception()
        except Exception:  # noqa: BLE001
            exc = None
        return f"crashed: {type(exc).__name__}: {exc}" if exc else "exited unexpectedly"

    # ---- one poll -----------------------------------------------------------
    async def check_once(self) -> None:
        for name, d in list(self._daemons.items()):
            if d.get("given_up"):
                continue
            try:
                kind = d["kind"]
                if kind == "task":
                    reason = self._probe_task(d)
                elif kind == "sensor":
                    reason = self._probe_sensor(d)
                else:
                    reason = self._probe_thread(d)
                if reason is None:
                    if kind != "task" or d["task"] is not None:
                        self._decay(name, d)
                    continue
                if d["restarts"] >= self.max_restarts:
                    await self._give_up(name, d, reason)
                    continue
                d["restarts"] += 1
                _log.warn(f"⚠️ Daemon '{name}' {reason}. Restarting (#{d['restarts']}).")
                try:
                    await self._restart(name, d)
                    d["last_restart"] = self._clock()
                    self._transition(name, "running", reason)
                except Exception as e:  # noqa: BLE001
                    _log.error(f"Failed to restart '{name}': {e}")
                    d["last_restart"] = self._clock()
                    self._transition(name, "degraded", f"restart failed: {e}")
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 — one bad daemon must not blind the rest
                _log.error(f"check of '{name}' failed (continuing): {e}")

    async def _restart(self, name: str, d: dict) -> None:
        kind = d["kind"]
        if kind == "task":
            self._respawn(name)
        elif kind == "sensor":
            daemon = d["daemon"]

            def _bounce() -> None:
                daemon.stop(timeout=3.0)
                daemon.start()
            await asyncio.wait_for(asyncio.to_thread(_bounce), self.RESTART_TIMEOUT_S)
        else:
            await asyncio.wait_for(asyncio.to_thread(d["restart"]), self.RESTART_TIMEOUT_S)

    async def start(self) -> None:
        _log.info(f"Daemon health-monitor online — watching {len(self._daemons)} daemon(s).")
        while self.is_running:
            try:
                await asyncio.sleep(self.check_interval)
                if not self.should_continue():
                    break  # shutting down — stop monitoring, restart nothing
                await self.check_once()
            except asyncio.CancelledError:
                break
            except Exception as e:  # noqa: BLE001
                # The supervisor itself must never die.
                _log.error(f"monitor-loop error (continuing): {e}")
        _log.info("Daemon health-monitor stopped.")

    # ---- reporting / shutdown ----------------------------------------------
    def health_summary(self) -> dict:
        return {n: {"kind": d["kind"], "state": d["state"], "restarts": d["restarts"],
                    "error": d["error"]} for n, d in self._daemons.items()}

    async def stop_all(self, timeout_s: float = 3.0) -> None:
        """Stop monitoring, cancel adopted tasks (bounded), stop sensors/threads off-loop."""
        self.is_running = False
        tasks = [d["task"] for d in self._daemons.values()
                 if d["kind"] == "task" and d.get("task") is not None and not d["task"].done()]
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=timeout_s)  # wait() never cancels on timeout
        stoppers = []
        for d in self._daemons.values():
            if d["kind"] == "sensor":
                stoppers.append(lambda dm=d["daemon"]: dm.stop(timeout=timeout_s))
            elif d["kind"] == "thread" and d.get("stop"):
                stoppers.append(d["stop"])
        for fn in stoppers:
            try:
                await asyncio.wait_for(asyncio.to_thread(fn), timeout_s)
            except Exception as e:  # noqa: BLE001 — incl. timeout; shutdown must proceed
                _log.error(f"stop failed: {e!r}")
