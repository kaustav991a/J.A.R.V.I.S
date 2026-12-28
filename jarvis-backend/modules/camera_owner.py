"""camera_owner.py -- an on-demand camera owner, so the HUD feed has frames to show.

Desk, 2026-11-15 03:38. "Open the camera" put the Camera Feed widget on the HUD
and the widget asked for the stream twice:

    GET /api/camera/stream?fps=12&n=0  503 Service Unavailable
    GET /api/camera/stream?fps=12&n=1  503 Service Unavailable

`/api/camera/stream` never opens a camera (modules/camera_stream.py, rule 1): it
re-serves what an OWNER published to `frame_bus`. The owners are the gesture
daemon and ambient vision, and this desk runs with JARVIS_GESTURE=0 and
JARVIS_AMBIENT_VISION=0, so after the login scan released the webcam nobody was
publishing and the widget could only ever say CAMERA OFFLINE.

This module is the missing owner. It is NOT a second capture:

  * it opens the camera only when the bus is cold, i.e. when no one else owns it;
  * it resolves the source exactly like vision.py and the gesture stack do
    (JARVIS_CAM_SOURCES, then JARVIS_CAM, else index 0), so there is no second
    opinion about which camera is "the" camera;
  * it PUBLISHES every frame, so a face scan that starts while the widget is open
    reads the bus instead of fighting for the device (vision.scan_for_faces
    already prefers the bus);
  * it releases the device a few seconds after the last viewer goes away, so a
    closed widget does not hold the webcam (or its LED) on.

`capture_factory`, `clock` and `sleep` are injectable; the tests use no cv2.
"""
from __future__ import annotations

import os
import threading
import time
from contextlib import contextmanager
from typing import Any, Callable, Optional

from modules import frame_bus

#: seconds without a viewer before the device is released
IDLE_RELEASE_S = 8.0
#: consecutive failed reads before the camera is declared gone
MAX_READ_FAILURES = 30
TARGET_FPS = 15.0

#: Held by ANYONE while they open the camera (this owner, vision.scan_for_faces).
#: A USB webcam serves one open at a time: two simultaneous opens both fail with
#: "no device present", which is how the 12:19 face scan was lost.
OPEN_LOCK = threading.Lock()

#: The longest anyone waits for OPEN_LOCK. An open is sources x 1.5 s probe plus
#: a first frame; a holder past this is treated as stuck (a wedged cv2 open), and
#: the waiter gives up rather than blocking a login scan without limit. A guess
#: sized for two sources - to be measured on the desk.
OPEN_LOCK_TIMEOUT_S = 8.0


#: fresh_frame() never returns a picture older than this.
FRESH_S = 0.4
#: A webcam that was just opened has not found its exposure yet. A guess, to be seen live.
SETTLE_S = 0.5

#: Slice of a stop-aware wait: how often a waiter re-checks its stop event.
_STOP_POLL_S = 0.02


def _acquire(timeout_s: float, stop: Optional[threading.Event]) -> bool:
    if stop is None:
        return OPEN_LOCK.acquire(timeout=max(0.0, timeout_s))
    deadline = time.monotonic() + max(0.0, timeout_s)
    while not stop.is_set():
        left = deadline - time.monotonic()
        if left <= 0:
            return False
        if OPEN_LOCK.acquire(timeout=min(_STOP_POLL_S, left)):
            return True
    return False


@contextmanager
def open_lock(timeout_s: Optional[float] = None, stop: Optional[threading.Event] = None):
    """`with open_lock() as acquired:` - OPEN_LOCK with a bounded wait.

    Yields False (and holds nothing) when the lock was not free within
    `timeout_s` (default: OPEN_LOCK_TIMEOUT_S, read at call time), or - when a
    `stop` event is given - as soon as that event is set. The stop-aware form is
    what lets `release()` be called by someone HOLDING the lock: the owner thread
    it joins is never stuck in a lock wait it cannot leave."""
    wait = OPEN_LOCK_TIMEOUT_S if timeout_s is None else timeout_s
    acquired = _acquire(wait, stop)
    try:
        yield acquired
    finally:
        if acquired:
            OPEN_LOCK.release()


# ── an owner in ANOTHER process (P2, perception_worker) ──────────────────────
# OPEN_LOCK is a threading lock: it serialises opens inside this process only. A
# camera opened by the perception process cannot take it, so while P2 runs it is
# the designated owner and nothing in this process opens the device - readers
# take its frames off the bus (shared memory). The registration is a liveness
# probe, not a flag, so a P2 that crashed or was stopped stops counting at once.
_external_alive: Optional[Callable[[], bool]] = None


def set_external_owner(alive: Optional[Callable[[], bool]]) -> None:
    """Register (or with None, clear) the probe that says another process owns
    the camera right now."""
    global _external_alive
    _external_alive = alive


def external_owner() -> bool:
    """True only while a registered external owner reports itself alive. A probe
    that answers False or raises is dropped, so a dead P2 cannot block a reopen."""
    global _external_alive
    probe = _external_alive
    if probe is None:
        return False
    try:
        alive = bool(probe())
    except Exception:  # noqa: BLE001
        alive = False
    if not alive and _external_alive == probe:
        _external_alive = None
    return alive


# ── the ONE holder of the device in this process ─────────────────────────────
# Run 011449 (2026-12-26): the gesture daemon had the webcam open, but it put one
# frame on the bus and then loaded models for two and a half minutes. The bus went
# cold after 1.5 s, the HUD feed took a cold bus for a free camera and opened a
# SECOND capture on the same webcam, and the first one starved. A cold bus only
# says that no picture is coming. Whether the device is free is asked here.
#
# Whoever opens the camera registers under OPEN_LOCK, with a probe that stays True
# until the capture has really been released. Like the external owner above it is
# a probe and not a flag, so a holder that let go stops counting at once.
_held: Optional[tuple] = None        # (name, probe)


def hold(name: str, held: Callable[[], bool]) -> None:
    """Register the opener that has the device now. Call it holding OPEN_LOCK."""
    global _held
    _held = (name, held)


def holder() -> Optional[str]:
    """Who has the camera open right now, or None when it is free to open."""
    global _held
    if external_owner():
        return "the perception process"
    current = _held
    if current is None:
        return None
    try:
        held = bool(current[1]())
    except Exception:  # noqa: BLE001
        held = False
    if not held:
        if _held is current:
            _held = None
        return None
    return current[0]


_lock = threading.Lock()
_thread: Optional[threading.Thread] = None
_stop = threading.Event()
_last_viewer_t = 0.0
_last_error: Optional[str] = None
_owning = False


def _default_open():
    """-> (capture, source). Same resolution order as vision.py."""
    from modules.gesture_camera import open_first_available, parse_sources
    sources = parse_sources(os.getenv("JARVIS_CAM_SOURCES"), os.getenv("JARVIS_CAM"))
    return open_first_available(sources, probe_timeout=1.5)


def touch(now: Optional[float] = None) -> None:
    """A viewer is still watching. Called for every frame the stream serves."""
    global _last_viewer_t
    _last_viewer_t = time.monotonic() if now is None else now


def owning() -> bool:
    return _owning


def last_error() -> Optional[str]:
    return _last_error


def _run(open_fn: Callable[[], Any], clock: Callable[[], float],
         sleep: Callable[[float], None], ready: threading.Event) -> None:
    global _owning, _last_error, _thread
    cap = None
    try:
        with open_lock(stop=_stop) as acquired:
            if not acquired:
                if _stop.is_set():
                    return              # released while waiting: nothing to open
                _last_error = "camera busy (another opener held the open lock too long)"
            elif frame_bus.active():
                return                  # someone opened it while we waited: read theirs
            elif (other := holder()) is not None:
                _last_error = f"{other} owns the camera"
            else:
                try:
                    cap, source = open_fn()
                    ok, frame = cap.read()
                    if ok and frame is not None:
                        # publish before releasing the lock: the next opener must
                        # find an owner, not an empty bus
                        frame_bus.publish(frame, source=str(source))
                        ready.set()
                    _last_error = None
                    _owning = True
                    hold("the HUD feed", owning)
                except Exception as exc:  # noqa: BLE001 -- CameraError, cv2 faults
                    _last_error = f"{type(exc).__name__}: {exc}"
        if not _owning:
            print(f"[CAMERA] HUD feed: no camera could be opened ({_last_error}).", flush=True)
            return
        print(f"[CAMERA] HUD feed owner started on source {source} "
              f"(shared via frame_bus; released {IDLE_RELEASE_S:.0f}s after the last viewer).",
              flush=True)
        failures = 0
        interval = 1.0 / TARGET_FPS
        while not _stop.is_set():
            if clock() - _last_viewer_t > IDLE_RELEASE_S:
                print("[CAMERA] HUD feed: no viewer, releasing the camera.", flush=True)
                break
            ok, frame = cap.read()
            if not ok or frame is None:
                failures += 1
                if failures >= MAX_READ_FAILURES:
                    _last_error = "camera stopped delivering frames"
                    print(f"[CAMERA] HUD feed: {_last_error}.", flush=True)
                    break
                sleep(0.05)
                continue
            failures = 0
            frame_bus.publish(frame, source=str(source))
            ready.set()
            sleep(interval)
    finally:
        ready.set()
        if cap is not None:
            try:
                cap.release()
            except Exception:  # noqa: BLE001
                pass
        if _owning:
            _owning = False
            frame_bus.clear()       # do not leave readers believing a camera is live
        with _lock:
            _thread = None


def ensure(wait_s: float = 8.0, *, open_fn: Optional[Callable[[], Any]] = None,
           clock: Callable[[], float] = time.monotonic,
           sleep: Callable[[float], None] = time.sleep) -> bool:
    """Make sure SOMEONE is feeding the bus; start our own owner only if nobody is.

    Blocking (camera open can take seconds): call it off the event loop. Returns
    True once frames are flowing, False if no camera could be opened in `wait_s`.
    """
    global _thread, _last_error
    touch(clock())
    if frame_bus.active():
        return True                     # another owner (or ours) is already publishing
    other = holder()
    if other is not None and not _owning:
        # Someone else has the device: never open it from here, wait for frames.
        deadline = time.monotonic() + wait_s
        while time.monotonic() < deadline and not frame_bus.active():
            time.sleep(0.02)
        if frame_bus.active():
            return True
        _last_error = f"{other} owns the camera, but no picture is coming from it"
        return False
    ready = threading.Event()
    with _lock:
        if _thread is None or not _thread.is_alive():
            _stop.clear()
            _thread = threading.Thread(
                target=_run, args=(open_fn or _default_open, clock, sleep, ready),
                name="camera-owner", daemon=True)
            _thread.start()
            started = _thread
        else:
            started = None
    if started is not None:
        ready.wait(wait_s)
    else:
        deadline = time.monotonic() + wait_s   # ours is still opening: wait for it
        while time.monotonic() < deadline and not frame_bus.active():
            time.sleep(0.05)
    return frame_bus.active()


def fresh_frame(wait_s: float = 8.0):
    """A picture taken after this call, or None: last_error() says why. Blocking.

    "Look at this" used to get whatever the bus held, up to 3 s old: the desk before he
    lifted the thing. The bus says how old a picture is, whoever took it, so one that is
    younger than this call is new. It opens nothing itself: ensure() does, and only when
    nobody has the camera."""
    global _last_error
    start = time.monotonic()
    deadline = start + wait_s
    touch()
    while (now := time.monotonic()) < deadline:
        if not frame_bus.active():
            opened_for_this = holder() is None
            if not ensure(wait_s=deadline - now):
                return None
            if opened_for_this:                 # the first pictures are dark
                start = time.monotonic() + SETTLE_S
        got = frame_bus.latest(max_age_s=min(FRESH_S, time.monotonic() - start))
        if got is not None:
            return got[0]
        time.sleep(0.01)
    _last_error = "it delivers no new picture"
    return None


def release(join_s: float = 2.0) -> None:
    """Hand the camera back now (shutdown, or a daemon that needs the device)."""
    _stop.set()
    t = _thread
    if t is not None and t is not threading.current_thread():
        t.join(join_s)
