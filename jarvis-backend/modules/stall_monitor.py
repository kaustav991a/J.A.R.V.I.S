"""Stall monitor and boot-phase markers - diagnostics only, no behaviour change.

Desk run 2026-12-21 22:45-22:55 (desk-20261221-224514.log): the watchdog killed
the server three times because /health stopped answering at all
(watchdog.log:750, :754, :758). The log showed where each wedge began - a face
scan, an index rebuild, a boot right after the pygame import - but never which
call it was stuck in.

Two tools close that gap:

* `StallMonitor` - a heartbeat on the event loop that keeps re-arming
  `faulthandler.dump_traceback_later`. faulthandler's timer is a C thread that
  dumps every Python thread's stack WITHOUT taking the GIL, so it still fires
  when native code (cv2, ONNX, Chroma, torch) holds the interpreter. While the
  loop beats, the timer never expires; when it stops beating for `timeout`
  seconds, the stacks land on stderr, which is the desk log.
* `mark(phase)` - one timestamped line per slow step, so a hang is pinned to
  the step that never printed its successor.

Run 170819 (2026-12-25) was the case neither covers: three missed probes and a
kill, with the loop alive, so nothing was dumped. The heartbeat now also dumps

* when a pool of worker threads is full with work waiting for two beats, and
* when `/health`, asked regularly until then, has gone unasked or unanswered for
  longer than two probes (`note_health`), which is before the watchdog kills.

`arm_boot_guard` covers the stretch before the event loop exists (module-level
imports), which is where Start 3 hung. The heartbeat replaces it once running.

faulthandler keeps ONE process-wide timer: arming again replaces it, and
`cancel()` clears it. That is what makes the heartbeat cheap.
"""

from __future__ import annotations

import asyncio
import faulthandler
import sys
import time

#: Process start, as near as this module can see it: main.py imports it first.
_T0 = time.monotonic()

#: Seconds without a heartbeat before the stacks are dumped. The watchdog kills
#: after three failed 5 s probes, so 8 s lands well inside that window.
STALL_TIMEOUT_S = 8.0
HEARTBEAT_S = 2.0
#: A normal boot reaches the event loop in about 5 s; the watchdog probes from
#: 30 s. 25 s dumps a hung import before the kill erases it.
BOOT_GUARD_S = 25.0
#: The watchdog asks /health every 5 s and kills on the third miss, 15 s or more
#: after the last answer. Dumping at 12 s leaves the stacks in the log first.
HEALTH_SILENCE_S = 12.0
#: This many answers in a row, none later than the limit, mean a watchdog is asking.
#: A browser or a launcher that looks once and leaves is not one.
HEALTH_REGULAR = 5
#: At most one worker-pool dump a minute: the first one holds the evidence.
POOL_DUMP_EVERY_S = 60.0


def format_phase(name: str, elapsed_s: float, wall: str | None = None) -> str:
    """`[PHASE +   4.21s 22:51:14] speaker / pygame mixer`."""
    if wall is None:
        wall = time.strftime("%H:%M:%S")
    return f"[PHASE +{elapsed_s:7.2f}s {wall}] {name}"


def mark(name: str, out=None) -> str:
    """Print one phase line, flushed. Never raises: a log stream must not be
    able to stop a boot. -> the line."""
    line = format_phase(name, time.monotonic() - _T0)
    try:
        stream = out if out is not None else sys.stdout
        print(line, file=stream, flush=True)
    except Exception:  # noqa: BLE001 - diagnostics only
        pass
    return line


def _has_fd(file) -> bool:
    try:
        file.fileno()
        return True
    except Exception:  # noqa: BLE001 - StringIO, closed, replaced streams
        return False


def arm(timeout: float, file=None) -> bool:
    """(Re)arm the one process-wide dump timer. -> False, and nothing armed,
    when `file` has no file descriptor (faulthandler writes to the fd directly)."""
    stream = file if file is not None else sys.stderr
    if not _has_fd(stream):
        return False
    try:
        faulthandler.dump_traceback_later(timeout, repeat=False, file=stream)
        return True
    except Exception:  # noqa: BLE001
        return False


def cancel() -> None:
    try:
        faulthandler.cancel_dump_traceback_later()
    except Exception:  # noqa: BLE001
        pass


def is_server_process() -> bool:
    """True when main.py is being imported to SERVE (`python -m uvicorn main:app`
    imports uvicorn first), not by a harness that imports main for its helpers.
    A boot guard armed in a harness would dump stacks into its output later."""
    return "uvicorn" in sys.modules


def arm_boot_guard(timeout: float = BOOT_GUARD_S, file=None) -> bool:
    """Arm once at the top of main.py, before the heavy imports. Replaced by the
    heartbeat when it starts; dumps only if the boot never gets that far."""
    return arm(timeout, file)


def dump_now(why: str, file=None) -> bool:
    """One line of why, then every thread's stack. -> False if there is no stream
    to write to. Never raises."""
    stream = file if file is not None else sys.stderr
    if not _has_fd(stream):
        return False
    try:
        print(f"[STALL {time.strftime('%H:%M:%S')}] {why}. Every thread follows.",
              file=stream, flush=True)
        faulthandler.dump_traceback(file=stream, all_threads=True)
        return True
    except Exception:  # noqa: BLE001 - diagnostics only
        return False


def pool_load(loop) -> list[tuple[str, int, int, int]]:
    """(name, busy, size, waiting) for the two pools blocking work runs in: AnyIO's
    (sync routes, the HUD's files) and asyncio's own (`asyncio.to_thread`: the voice
    loop, the brain). The second has no public counters, so a Python that renames
    them costs this reading and nothing else."""
    out = []
    try:
        import anyio.to_thread
        s = anyio.to_thread.current_default_thread_limiter().statistics()
        out.append(("AnyIO", int(s.borrowed_tokens), int(s.total_tokens), int(s.tasks_waiting)))
    except Exception:  # noqa: BLE001
        pass
    try:
        pool = getattr(loop, "_default_executor", None)
        if pool is not None:
            busy = len(pool._threads) - pool._idle_semaphore._value
            out.append(("asyncio", busy, pool._max_workers, pool._work_queue.qsize()))
    except Exception:  # noqa: BLE001
        pass
    return out


_health_t: float | None = None      # when /health last answered
_health_streak = 0                  # answers in a row without a long gap


def note_health() -> None:
    """Called by the /health route on every answer."""
    global _health_t, _health_streak
    now = time.monotonic()
    regular = _health_t is not None and now - _health_t < HEALTH_SILENCE_S
    _health_streak = _health_streak + 1 if regular else 1
    _health_t = now


class StallMonitor:
    """Heartbeat that keeps the dump timer from expiring while the loop is alive."""

    def __init__(self, timeout: float = STALL_TIMEOUT_S, interval: float = HEARTBEAT_S,
                 file=None, silence: float = HEALTH_SILENCE_S):
        self.timeout = timeout
        self.interval = interval
        self.file = file
        self.silence = silence
        self.beats = 0
        self._full: dict[str, int] = {}              # pool -> beats in a row it was full
        self._pool_dump_t = float("-inf")
        self._task: asyncio.Task | None = None

    async def _run(self) -> None:
        try:
            while True:
                if not arm(self.timeout, self.file):
                    return          # no usable stream: stay out of the way
                self.beats += 1
                self._check_pools()
                self._check_health()
                await asyncio.sleep(self.interval)
        finally:
            cancel()

    def _check_pools(self) -> None:
        """Full with work waiting, two beats running: say so once, with the stacks."""
        for name, busy, size, waiting in pool_load(asyncio.get_running_loop()):
            full = busy >= size and waiting > 0
            self._full[name] = self._full.get(name, 0) + 1 if full else 0
            now = time.monotonic()
            if self._full[name] >= 2 and now - self._pool_dump_t >= POOL_DUMP_EVERY_S:
                self._pool_dump_t = now
                dump_now(f"worker threads exhausted: {name} {busy}/{size} busy, "
                         f"{waiting} waiting", self.file)

    def _check_health(self) -> None:
        """The probes stopped getting answers and the loop is alive to notice."""
        global _health_streak
        if _health_t is None or _health_streak < HEALTH_REGULAR:
            return
        quiet = time.monotonic() - _health_t
        if quiet >= self.silence:
            _health_streak = 0                       # once, until it is asked regularly again
            dump_now(f"/health has not answered anyone for {quiet:.0f} s, "
                     f"and the event loop is alive", self.file)

    def start(self) -> None:
        """Start beating on the running loop. Call from inside it."""
        if self._task is None or self._task.done():
            self._task = asyncio.get_running_loop().create_task(
                self._run(), name="stall-monitor")

    async def stop(self) -> None:
        """Stop beating and clear the timer, so nothing fires after shutdown."""
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except BaseException:  # noqa: BLE001 - CancelledError is the point
                pass
        cancel()
