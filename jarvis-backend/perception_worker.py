r"""
perception_worker.py - P2, the perception process (blueprint 2.1 / 2.7, WP-3.2)
==============================================================================

Spawned by `gesture_daemon.PerceptionProxy` via `multiprocessing.get_context("spawn")`.
It owns the camera and runs the gesture session loop (`GestureDaemon._session`)
off the main process's event loop:

    events   P2 -> P1   `evt_q`  plain dicts {"ev", "p"}; when the queue is full the
                                 OLDEST event is dropped - the frame loop never blocks
    frames   P2 -> P1   shared memory (`SharedFrameWriter.write` is the daemon's
                                 `frame_sink`)
    control  P1 -> P2   `ctl_q`  {"cmd": ..., "value": ...}; applied by this
                                 process's main thread while the session thread
                                 keeps reading frames
    arbiter  P1 -> P2   `suspend_until` / `suspend_reason` mp.Values (shared backend
                                 of modules/gesture_arbiter.py)

Exits cleanly on a `shutdown`/`stop` control message or when the parent dies; the
frame writer is closed (and the segment unlinked) in `finally`.
"""
import modules.utf8_stdout  # noqa: F401  (must stay the first import)

import importlib
import queue
import threading
import time

from modules.jlog import get_logger

log = get_logger("PERCEPTION")

CTL_POLL_S = 0.05
PARENT_CHECK_S = 1.0
_STOP_CMDS = ("shutdown", "stop")


def _lower_priority() -> None:
    """Below-normal priority so the camera loop never starves P1 (fail soft)."""
    try:
        import psutil
        proc = psutil.Process()
        import sys
        if sys.platform == "win32":
            proc.nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
        else:
            proc.nice(10)
    except Exception as e:  # noqa: BLE001
        log.warn(f"could not lower process priority: {e!r}")


def make_emit(evt_q, counters: dict | None = None):
    """emit(evt) -> put on evt_q; drop-oldest when full, never block, never raise."""
    counters = counters if counters is not None else {}
    counters.setdefault("dropped", 0)

    def emit(evt: dict) -> None:
        try:
            evt_q.put_nowait(evt)
            return
        except queue.Full:
            pass
        except Exception:  # noqa: BLE001 — queue torn down; parent is going away
            return
        counters["dropped"] += 1
        try:
            evt_q.get_nowait()          # drop the oldest
        except Exception:  # noqa: BLE001
            pass
        try:
            evt_q.put_nowait(evt)
        except Exception:  # noqa: BLE001
            counters["dropped"] += 1

    emit.counters = counters
    return emit


def apply_control(daemon, msg) -> bool:
    """Apply one control message. Returns True when the worker should stop."""
    if not isinstance(msg, dict):
        return False
    cmd = msg.get("cmd")
    value = msg.get("value")
    if cmd in _STOP_CMDS:
        return True
    try:
        if cmd in ("set_gestures_enabled", "set_gestures"):
            daemon.set_gestures_enabled(bool(value))
        elif cmd == "set_auto_lock":
            daemon.set_auto_lock(bool(value))
        elif cmd == "unlock":
            # The soft-lock exit (`clear_soft_lock`) has to reach the process that
            # holds the lock, or process mode would be a desk he cannot unlock.
            daemon._unlock()
        else:
            fn = getattr(daemon, cmd, None) if isinstance(cmd, str) else None
            if (callable(fn) and cmd.startswith("set_") and not cmd.startswith("_")):
                fn(value)
            else:
                log.warn(f"unknown control message ignored: {cmd!r}")
    except Exception as e:  # noqa: BLE001 — a bad control message must not kill P2
        log.error(f"control {cmd!r} failed: {e!r}")
    return False


def _resolve(path: str):
    mod, _, attr = path.partition(":")
    return getattr(importlib.import_module(mod), attr)


def _parent_alive() -> bool:
    import multiprocessing as mp
    p = mp.parent_process()
    return True if p is None else p.is_alive()


def main(evt_q, ctl_q, suspend_until, suspend_reason, options: dict | None = None) -> None:
    """Child entrypoint (spawn). `options`: {"shm_name": str, "daemon_factory": "mod:attr"}
    - the factory is a test hook (called as factory(emit=..., frame_sink=...))."""
    options = options or {}
    _lower_priority()
    from modules import gesture_arbiter, shm_frame
    gesture_arbiter.use_shared_backend(suspend_until, suspend_reason, writer=False)

    emit = make_emit(evt_q)
    writer = None
    daemon = None
    try:
        writer = shm_frame.SharedFrameWriter(
            name=options.get("shm_name") or shm_frame.DEFAULT_NAME)
        if options.get("daemon_factory"):
            factory = _resolve(options["daemon_factory"])
        else:
            from gesture_daemon import GestureDaemon as factory
        daemon = factory(emit=emit, frame_sink=writer.write)
        daemon.start()
        log.info("perception process up")
        next_parent_check = time.monotonic() + PARENT_CHECK_S
        while True:
            try:
                msg = ctl_q.get(timeout=CTL_POLL_S)
            except queue.Empty:
                msg = None
            except Exception:  # noqa: BLE001 — control queue gone => parent gone
                break
            if msg is not None and apply_control(daemon, msg):
                break
            now = time.monotonic()
            if now >= next_parent_check:
                next_parent_check = now + PARENT_CHECK_S
                if not _parent_alive():
                    log.warn("parent died - exiting")
                    break
            if daemon.thread is not None and not daemon.thread.is_alive() and not daemon.running:
                break
    finally:
        if daemon is not None:
            try:
                daemon.stop()
            except Exception as e:  # noqa: BLE001
                log.error(f"daemon stop failed: {e!r}")
        if writer is not None:
            writer.close()


if __name__ == "__main__":  # pragma: no cover - always spawned, never run by hand
    raise SystemExit("perception_worker is spawned by gesture_daemon.PerceptionProxy")
