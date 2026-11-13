"""governor.py -- sensor governor and live telemetry (blueprint 2.6, WP-1.6).

Samples system telemetry and event-loop lag, publishes SYS_TELEMETRY, and throttles
every registered sensor daemon when the machine stays hot (restores when it cools).
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, Callable, Optional

import sensors
from modules.config import get_settings
from modules.contracts import (AlertPayload, Ev, Priority, Source, SystemTelemetry,
                               make_event)
from modules.jlog import get_logger

_log = get_logger("GOVERNOR")

HOT_TICKS = 3
CLEAN_TICKS = 10
LAG_PROBE_S = 0.1


class Governor:
    def __init__(self, bus, *, sample: Callable[[], dict] = sensors.get_system_telemetry,
                 period_s: float = 1.0, settings=None, clock: Callable[[], float] = time.monotonic) -> None:
        self._bus = bus
        self._sample = sample
        self._period_s = period_s
        self._settings = settings
        self._clock = clock
        self._daemons: dict[str, Any] = {}
        self._hot = 0
        self._clean = 0
        self._throttled = False
        self._lag_ms = 0.0
        self._latest: dict = {}
        self._task: Optional["asyncio.Task[None]"] = None

    # -- registry ------------------------------------------------------------
    def register(self, daemon) -> None:
        self._daemons[daemon.name] = daemon

    def unregister(self, name: str) -> None:
        self._daemons.pop(name, None)

    # -- state ---------------------------------------------------------------
    def latest(self) -> dict:
        return dict(self._latest)

    @property
    def loop_lag_ms(self) -> float:
        return self._lag_ms

    @property
    def throttled(self) -> bool:
        return self._throttled

    def _cfg(self):
        return self._settings if self._settings is not None else get_settings()

    # -- loop ----------------------------------------------------------------
    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            try:
                t = loop.time()
                await asyncio.sleep(LAG_PROBE_S)
                lag_ms = max(0.0, (loop.time() - t - LAG_PROBE_S) * 1000)
                sample = await asyncio.to_thread(self._sample)
                await self.step(sample, lag_ms)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 -- the governor must outlive a bad tick
                _log.error("governor tick failed", error=f"{type(exc).__name__}: {exc}")
            await asyncio.sleep(self._period_s)

    def start(self) -> "asyncio.Task[None]":
        if self._task is None or self._task.done():
            self._task = asyncio.get_running_loop().create_task(self.run(), name="governor")
        return self._task

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    # -- decision step -------------------------------------------------------
    def _health(self) -> dict:
        out = {}
        for name, d in list(self._daemons.items()):
            try:
                out[name] = d.health()
            except Exception as exc:  # noqa: BLE001
                _log.error("daemon health failed", daemon=name, error=f"{type(exc).__name__}: {exc}")
        return out

    async def step(self, sample: dict, lag_ms: float) -> None:
        self._lag_ms = float(lag_ms)
        known = {k: v for k, v in sample.items() if k in SystemTelemetry.model_fields
                 and k not in ("loop_lag_ms", "daemons")}
        tele = SystemTelemetry(**known, loop_lag_ms=lag_ms, daemons=self._health())
        self._latest = tele.model_dump(mode="json")
        self._bus.publish(make_event(Ev.SYS_TELEMETRY, Source.SYSTEM, tele, priority=Priority.AMBIENT))

        cfg = self._cfg()
        cpu = float(sample.get("cpu_percent", 0) or 0)
        hot = cpu >= cfg.jarvis_cpu_high or lag_ms >= cfg.jarvis_loop_lag_high_ms
        if hot:
            self._hot += 1
            self._clean = 0
        else:
            self._clean += 1
            self._hot = 0

        if not self._throttled and self._hot >= HOT_TICKS:
            self._apply(0.5)
            self._throttled = True
            _log.warn("throttling vision", cpu=cpu, lag_ms=lag_ms)
            self._alert("warn", "Throttling sensors", f"cpu={cpu} lag={lag_ms}ms")
        elif self._throttled and self._clean >= CLEAN_TICKS:
            self._apply(1.0)
            self._throttled = False
            self._alert("info", "Sensors restored", "")

    def _apply(self, factor: float) -> None:
        for name, d in list(self._daemons.items()):
            try:
                d.throttle(factor)
            except Exception as exc:  # noqa: BLE001
                _log.error("daemon throttle failed", daemon=name, error=f"{type(exc).__name__}: {exc}")

    def _alert(self, level: str, title: str, message: str) -> None:
        self._bus.publish(make_event(Ev.SYS_ALERT, Source.SYSTEM,
                                     AlertPayload(level=level, title=title, message=message),
                                     priority=Priority.AMBIENT))
