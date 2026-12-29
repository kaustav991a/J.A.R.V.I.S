r"""
gesture_daemon.py — Phase G3 always-on gesture + presence daemon
================================================================

One camera loop, three jobs, tiered so the 17 GB CPU-only box never sweats:

    LOCKED  (~2 fps)   face gate only — owner's face unlocks; strangers alert
    IDLE    (~9 fps)   watch for the owner's index-up START gesture; presence
    ACTIVE  (~30 fps)  full gesture control (engine + SendInput pointer)

Security model (owner = enrolled face, models/owner_embeddings.npz):
    * gestures execute ONLY while the owner's face was verified in the last
      few seconds — anyone else's hands are ignored (deny + HUD toast +
      rate-limited Telegram snapshot alert)
    * owner away (no face AND no motion for JARVIS_LOCK_AFTER seconds) ->
      soft lock: fullscreen lock_overlay.py subprocess + monitor power-off
    * owner back -> overlay killed, monitor woken, HUD unlocked — hands-free

Env:
    JARVIS_GESTURE      0 disables the whole daemon (default 1)
    JARVIS_AUTO_LOCK    0 disables the away-lock (default 1)
    JARVIS_LOCK_AFTER   seconds of no-face+no-motion before locking (default 60)
    JARVIS_CAM / JARVIS_CAM_RES / JARVIS_CAM_MIRROR /
    JARVIS_PALM_FACING / JARVIS_PALM_SIGN — same as gesture_spike.py
    JARVIS_UNLOCK_CODE  blind-typed overlay escape hatch (optional)
    JARVIS_GESTURE_OVERLAY  0 disables the G5.3 cursor-halo overlay (default 1, win32)
    JARVIS_GESTURE_ROI      0 disables the G5.4 distance ROI crop (default 1)
    JARVIS_CAM_RES          capture/stream WxH, e.g. 1280x720 for reach (default 640x480)
    JARVIS_HAND_DET_CONF / JARVIS_HAND_PRESENCE_CONF / JARVIS_HAND_TRACK_CONF
                            MediaPipe confidence floors (default 0.5; lower = farther reach)
    JARVIS_ROI_EXPAND / JARVIS_ROI_MIN_FRAC / JARVIS_ROI_FOLLOW /
    JARVIS_ROI_WIDEN_AFTER / JARVIS_ROI_RESET_AFTER — ROI crop tuning (see gesture_roi.py)

Voice fast-path: "hand control on/off" -> set_gestures_enabled() (fast_path.py).
HUD: broadcasts {"type": "gesture_state", ...} via socket_manager (thread-safe)
and GET /api/gesture/state mirrors the same dict (main.py).

Cursor arbiter (G4): when JARVIS's own GUI agents (execute_autonomous_task /
ghost_type / ghost_save_file, or any move/click/type/press/scroll) drive the
cursor, modules/gesture_arbiter.py auto-suspends gesture output for the duration
plus a short self-healing tail, then resumes — no need to say "hand control off"
first. That suspend is independent of the user's gestures_enabled switch (an
automation suspend is not a manual off), and the HUD/notch reports it as
state="suspended" via gesture_state["suspended"/"suspend_reason"].
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from typing import Callable

from modules import gesture_arbiter  # G4: hand vs JARVIS-GUI cursor referee
from modules import gesture_calibration  # G4: persisted live-tuned gesture knobs
from modules import gesture_roi  # G5.4: crop-around-hand distance ROI
from modules.log_limiter import LogLimiter

MODEL_PATH = os.path.join("models", "hand_landmarker.task")
FRAME_W, FRAME_H = 640, 480   # legacy default; per-session res now via _cam_res()


def _cam_res() -> tuple[int, int, str]:
    """(width, height, raw) from JARVIS_CAM_RES (e.g. '1280x720'); default 640x480.
    720p gives the G5.4 ROI crop real pixels for across-the-room control."""
    raw = os.getenv("JARVIS_CAM_RES", "640x480") or "640x480"
    try:
        w, h = raw.lower().split("x")
        return int(w), int(h), raw
    except Exception:  # noqa: BLE001
        return 640, 480, "640x480"


def _envf(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, ""))
    except (TypeError, ValueError):
        return default


def roi_face_box(face_box, frame_w: float, mirror: bool):
    """The face gate's box, in the pixels of the frame the hand ROI crops.

    The gate reads the UNMIRRORED frame, as the login scan, ambient vision and
    enrol_face do: SFace is not mirror-invariant, so all four must see one
    orientation (WP-4.8 run 214046). The hands read the mirrored frame, so with
    the mirror on the box's x is reflected: x' = W - x - w. None stays None."""
    if face_box is None:
        return None
    x, y, w, h = (float(v) for v in face_box)
    if mirror:
        x = float(frame_w) - x - w
    return (x, y, w, h)


#: How long the hand may leave the tracker before OwnerHold lets go. Its own
#: tolerance, not the engine's lost_grace_s (0.25 s): that one decides whether
#: a dropout is the same GESTURE, and at 0.25 s a hand that blurred for half a
#: second lost the owner verdict as well (WP-4.8 run 000541, Step 7).
HOLD_GAP_S = 1.0


def hold_gap_s() -> float:
    """`JARVIS_GESTURE_HOLD_GAP_S`, else `HOLD_GAP_S`. A non-positive value
    would make every frame a break, so it falls back to the default."""
    gap = _envf("JARVIS_GESTURE_HOLD_GAP_S", HOLD_GAP_S)
    return gap if gap > 0 else HOLD_GAP_S


class OwnerHold:
    """The owner check HOLDS mid-gesture while the hand is tracked continuously.

    Kaustav's decision, 2026-12-23, knowing it trades some security for
    smoother control. In WP-4.8 run 214046 SFace lost his face whenever he
    looked down at his hand. The 3.5 s `OWNER_GRACE_S` ran out, and the gate
    dropped his hand partway through a two-finger scroll.

    The hold arms only on a frame where the raw owner verdict is good, the
    hand is in view and the engine is engaged. After that, the hands keep the
    owner verdict for as long as all of these stay true:
      * the hand stays tracked, with no gap longer than `gap_s` (its own
        tolerance, `HOLD_GAP_S`; see `hold_gap_s`);
      * the engine stays engaged;
      * no stranger is CONFIRMED at the desk. That one ends the hold on the
        frame it is confirmed, whatever the gap.
    Any break disarms it, and only a fresh owner sighting re-arms it. Each
    time an armed hold ends, one line names why: gap, disengaged or
    stranger_confirmed. It never applies to unlocking the soft lock (the
    daemon passes it only to the hands). `JARVIS_GESTURE_OWNER_HOLD=0` turns
    it off.
    """

    def __init__(self, gap_s: float | None = None, enabled: bool = True, emit=None):
        self.gap_s = float(HOLD_GAP_S if gap_s is None else gap_s)
        self.enabled = bool(enabled)
        self._armed = False
        self._last_hand_t = None
        self._carrying = False             # the last verdict rested on the hold
        self.last_release: str | None = None
        self._emit = emit or (lambda line: print(line, flush=True))

    @property
    def armed(self) -> bool:
        return self._armed

    def update(self, *, owner_ok: bool, hand: bool, engaged: bool,
               stranger: bool, now: float) -> bool:
        """The owner verdict the hands use on this frame."""
        last = self._last_hand_t
        gap = None if last is None else now - last
        if hand:
            self._last_hand_t = now
        if not self.enabled:
            reason = "disabled"
        elif stranger:
            reason = "stranger_confirmed"
        elif not engaged:
            reason = "disengaged"
        elif gap is None or gap > self.gap_s:
            reason = "gap"
        else:
            reason = None
        if reason is not None:
            if self._armed:
                self._release(reason, gap)
            self._armed = False
        if self.enabled and owner_ok and hand and engaged and not stranger:
            self._armed = True
        self._carrying = self._armed and not owner_ok
        return bool(owner_ok) or self._armed

    def _release(self, reason: str, gap: float | None) -> None:
        self.last_release = reason
        detail = (f" gap={gap:.2f}s limit={self.gap_s:.2f}s"
                  if reason == "gap" and gap is not None else "")
        self._emit(f"[GESTURE] owner hold released: reason={reason}{detail} "
                   f"holding={'yes' if self._carrying else 'no'}")


def pointer_config_line(cfg, glide: float) -> str:
    """The startup line naming how the hand maps to the OS pointer.

    WP-4.8 run 214046 left no trace of the mapping mode or the sensitivity
    actually in force (the calibration file says 3.0, the engine caps it at
    MAX_SENSITIVITY), so a Step-7 log could not say what the cursor was doing."""
    from modules.gesture_engine import MAX_SENSITIVITY
    sens = float(cfg.sensitivity)
    eff = min(max(sens, 0.1), MAX_SENSITIVITY)
    box = 2.0 * max(0.35 / eff, 0.05)
    capped = " (capped)" if eff != sens else ""
    if cfg.mapping_mode == "relative":
        mode = f"mapping=relative gain={cfg.base_gain:g} accel={cfg.accel_slow:g}-{cfg.accel_fast:g}"
    else:
        mode = f"mapping=absolute box={box:.0%} of the frame"
    return (f"[GESTURE] pointer {mode} sensitivity={sens:g} effective={eff:g}{capped}"
            f" smooth(min_cutoff={cfg.min_cutoff:g} beta={cfg.beta:g})"
            f" deadzone={cfg.deadzone:g}"
            f" precision={'on' if cfg.precision else 'off'} glide={glide:g}")


class EngagedLog:
    """Concise log lines for what goes wrong WHILE the hand is engaged.

    WP-4.8 run 214046: Step 7 (OS pointer) left no log evidence, so a pointer
    that stopped or jumped could not be told apart from one that was denied.
    Two kinds of line, one per event, never one per frame:
      * a dropout: the hand left the tracker while engaged. Logged when the
        hand comes back (with the gap) or when the engine disengages without it;
        gaps shorter than `min_gap_s` are tracker noise and are not logged.
      * a denial: the owner gate took control away from an engaged hand.
    """

    def __init__(self, min_gap_s: float = 0.1, emit=None):
        self.min_gap_s = float(min_gap_s)
        self._emit = emit or (lambda line: print(line, flush=True))
        self._lost_t: float | None = None
        self._palm_t = -1e9

    def frame(self, *, hand: bool, engaged_before: bool, engaged_after: bool,
              now: float) -> None:
        if not hand and engaged_before and self._lost_t is None:
            self._lost_t = now
        lost = self._lost_t
        if lost is None:
            return
        gap = now - lost
        if hand:
            self._lost_t = None
            if gap >= self.min_gap_s:
                self._emit(f"[GESTURE] dropout: hand back after {gap:.2f} s "
                           f"(engaged={'yes' if engaged_after else 'no'})")
        elif not engaged_after:
            self._lost_t = None
            self._emit(f"[GESTURE] dropout: hand lost {gap:.2f} s - disengaged")

    def denied(self, *, was_engaged: bool, owner_age_s: float | None) -> None:
        if not was_engaged:
            return
        age = "never" if owner_age_s is None else f"{owner_age_s:.1f} s ago"
        self._emit(f"[GESTURE] DENIED while engaged: owner not verified "
                   f"(last owner sighting {age}) - control released")

    def palm_not_a_stop(self) -> None:
        """One line a minute at most. The perception process cannot tell whether he is
        speaking (speaking_probe), so there every resting palm gets here."""
        now = time.monotonic()
        if now - self._palm_t >= 60.0:
            self._palm_t = now
            self._emit("[GESTURE] open palm while steering the pointer: not a stop")

# Live state mirror for GET /api/gesture/state (single-writer: daemon thread).
gesture_state: dict = {
    "enabled": True,        # gesture control switch (voice-toggleable)
    "auto_lock": True,      # presence-lock switch
    "state": "starting",    # starting|locked|idle|active|disabled|camera_error|no_signal
    "pose": "none",
    "engaged": False,
    "owner": False,
    "stranger": False,
    "denied": False,
    "locked": False,
    "suspended": False,      # JARVIS's own GUI automation is driving the cursor
    "suspend_reason": None,
    "start_progress": 0.0,
    "stop_progress": 0.0,
    "camera": None,
    # G6.2: last discrete action (click/right_click/double_click/grab/drop) +
    # wall-clock ts, so the HUD chip + cursor overlay can pulse when one fires —
    # makes the click/right-click/grab bug diagnosable live.
    "last_action": None,
    "last_action_ts": 0.0,
    "ts": 0.0,
}

#: Back-off when the camera is busy with another opener (a face scan holds it for
#: seconds), as opposed to absent (30 s).
BUSY_RETRY_S = 2.0


def open_gesture_camera(sources, cam_w: int, cam_h: int, cam_res, *, make=None,
                        sink=None):
    """Open the gesture daemon's camera as ONE of the openers that share it.
    -> (FrameSource, seq of the first frame, or 0).

    Review 2026-12-19: this daemon opened its capture with no lock and no look
    at the bus, so it raced the login scan and the HUD's on-demand owner for a
    one-open USB webcam - the 12:19 failure again, through a third door. Now,
    under `camera_owner.open_lock()`:
      * the HUD feed's own owner is asked to hand the device over (this daemon is
        the long-lived owner, and its publishes keep the HUD fed). If it cannot,
        the camera is busy: never a second capture next to it;
      * any OTHER live owner (a face scan) is left alone: CameraError("busy"),
        and the caller retries in BUSY_RETRY_S;
      * this daemon is registered as the holder until its capture is released, so
        a cold bus is not taken for a free camera (run 011449);
      * one frame is read and published BEFORE the lock is let go, so the next
        opener finds an owner rather than an empty bus. From then on the READER
        thread feeds the bus (and `sink`, the perception process's frame writer):
        the caller's loop starts only after its models have loaded;
      * a fault after the open releases the capture (and its reader thread)
        before re-raising.
    """
    from modules import camera_owner, frame_bus
    from modules.gesture_camera import CameraError, make_frame_source
    make = make or make_frame_source
    with camera_owner.open_lock() as acquired:
        if not acquired:
            raise CameraError("busy", "another opener held the camera open lock too long")
        if camera_owner.owning():
            # stop-aware on both sides: its thread never waits on this lock
            # in a way release() cannot end, so the join cannot stall us
            camera_owner.release()
            if camera_owner.owning():
                raise CameraError("busy", "the HUD feed has not let go of the camera yet")
        elif frame_bus.active():
            raise CameraError("busy", f"the camera is in use by {frame_bus.source()}")
        elif (other := camera_owner.holder()) is not None:
            raise CameraError("busy", f"{other} still has the camera open")
        fs = make(sources, cam_w, cam_h, url_res=cam_res)
        try:
            held = getattr(fs, "holds_device", None)
            if held is not None:
                camera_owner.hold("the gesture daemon", held)

            def feed(frame) -> None:
                frame_bus.publish(frame, source=str(fs.source))
                if sink is not None:
                    sink(frame)

            fs.on_frame = feed
            seq, frame = fs.read_new(0, timeout=1.0)
            if frame is not None:
                feed(frame)
        except BaseException:
            try:
                fs.release()
            except Exception:  # noqa: BLE001
                pass
            raise
    return fs, (seq or 0)


# discrete gesture intents -> a short label for the HUD/overlay action pulse.
# Scroll is deliberately excluded (fires every frame — would spam broadcasts).
_ACTION_LABEL = {
    "click": "click", "double_click": "double", "right_click": "right",
    "drag_start": "grab", "drag_end": "drop",
}
#: The log also says when a long pinch was NOT a right click. The HUD does not.
_LOG_LABEL = {**_ACTION_LABEL, "pinch_cancelled": "hold cancelled (fingers came apart)"}


def _monitor_power(off: bool) -> None:
    if sys.platform != "win32":
        return
    if off:
        from modules.lock_policy import never_lock
        if never_lock():
            print("[GESTURE] monitor-off SUPPRESSED — JARVIS_NEVER_LOCK is set.",
                  flush=True)
            return
    try:
        import ctypes
        if off:
            # WM_SYSCOMMAND / SC_MONITORPOWER 2 = off, broadcast
            ctypes.windll.user32.SendMessageW(0xFFFF, 0x0112, 0xF170, 2)
        else:
            # a tiny relative mouse jiggle wakes the panel
            ctypes.windll.user32.mouse_event(0x0001, 1, 0, 0, 0)
            ctypes.windll.user32.mouse_event(0x0001, -1, 0, 0, 0)
    except Exception as e:  # noqa: BLE001
        print(f"[GESTURE] monitor power fault: {e}", flush=True)

# --------------------------------------------------------------------------- #
# WP-3.2 - perception events. The daemon never touches socket_manager,
# Telegram or presence_probe directly: it EMITs plain dicts
#     {"ev": "gesture.state" | "vision.stranger" | "vision.presence", "p": {...}}
# and ONE function (`dispatch_perception_event`) performs the side effects. In
# THREAD mode the daemon's default emit calls it inline; in PROCESS mode the
# PerceptionProxy event pump calls it in P1. One copy of each side effect.
# --------------------------------------------------------------------------- #

EV_GESTURE_STATE = "gesture.state"
EV_VISION_STRANGER = "vision.stranger"
EV_VISION_PRESENCE = "vision.presence"
# WP-3.3: published on the in-process event bus by the dispatcher (never by the daemon)
EV_GESTURE_INTENT = "gesture.intent"
EV_GESTURE_CURSOR = "gesture.cursor"

# Intents that are ALWAYS published (command gestures); the pointer intents below
# are published only when the target is the HUD (target="os" is unchanged).
_COMMAND_INTENTS = frozenset({"stop", "swipe_left", "swipe_right", "swipe_up",
                              "swipe_down", "dismiss", "summon"})
_POINTER_INTENTS = frozenset({"click", "double_click", "right_click",
                              "drag_start", "drag_end", "scroll"})
CURSOR_MAX_HZ = 30.0
_CURSOR_POSE = {"palm": "open_palm", "fist": "fist", "index_only": "point",
                "two_finger": "two_finger"}


def _publish_bus(kind: str, p: dict, pri=None) -> None:
    """Publish one gesture event on the event bus, thread-safely. A silent no-op
    when no bus is running (thread-mode harnesses, early boot)."""
    try:
        from modules import event_bus
        from modules.contracts import (
            Ev, GestureCursorPayload, GestureIntentPayload, Priority, Source,
            make_event)
        bus = event_bus.get_bus()
        if kind == EV_GESTURE_INTENT:
            evt = make_event(
                Ev.GESTURE_INTENT, Source.GESTURE, GestureIntentPayload(**p),
                priority=Priority(pri if pri is not None else Priority.USER),
                ttl_s=2.0)
        else:
            evt = make_event(Ev.GESTURE_CURSOR, Source.GESTURE,
                             GestureCursorPayload(**p), priority=Priority.AMBIENT)
        bus.publish_threadsafe(evt)
    except RuntimeError:
        return                                   # no bus running
    except Exception as e:  # noqa: BLE001 - a bad gesture event must not kill the pump
        print(f"[GESTURE] bus publish fault ({kind}): {e}", flush=True)


def dispatch_perception_event(evt: dict, loop=None) -> None:
    """P1-side effects for one perception event (runs on a worker thread)."""
    kind = evt.get("ev")
    p = evt.get("p") or {}
    if kind in (EV_GESTURE_INTENT, EV_GESTURE_CURSOR):
        _publish_bus(kind, p, evt.get("pri"))
    elif kind == EV_GESTURE_STATE:
        from socket_manager import schedule_ui_update
        schedule_ui_update(p)
    elif kind == EV_VISION_PRESENCE:
        # Track B: hand the desk verdict to presence_probe (push, not pull - that
        # module must never import the camera stack) so owner_notify can route
        # "he's right here" vs "he's home".
        from modules import presence_probe
        presence_probe.note_desk_presence(bool(p.get("owner")))
    elif kind == EV_VISION_STRANGER:
        context = p.get("context", "")
        msg = p.get("msg", "")
        snap_path = None
        jpeg = p.get("jpeg")
        if jpeg:
            try:
                os.makedirs("captures", exist_ok=True)
                snap_path = os.path.join(
                    "captures", f"stranger_{time.strftime('%Y%m%d_%H%M%S')}.jpg")
                with open(snap_path, "wb") as fh:
                    fh.write(jpeg)
            except Exception:
                snap_path = None
        if loop is not None:
            import asyncio

            async def _send():
                sent = False
                try:
                    if snap_path:
                        from modules.telegram_bot import send_document_to_owner
                        sent = await send_document_to_owner(snap_path, caption=msg)
                except Exception:
                    sent = False
                if not sent:
                    from modules import owner_notify
                    await owner_notify.send_to_phone(msg)

            try:
                asyncio.run_coroutine_threadsafe(_send(), loop)
            except Exception as e:  # noqa: BLE001
                print(f"[GESTURE] alert dispatch fault: {e}", flush=True)
        print(f"[GESTURE] STRANGER: {context} (alert sent, snap={snap_path})", flush=True)


class GestureDaemon:
    """Thread daemon (ambient_vision Pattern B) — start() in lifespan, stop() on shutdown."""

    OWNER_GRACE_S = 3.5      # gestures allowed this long after the last owner sighting
    # F-25. How long a face verdict stays usable. The gate is checked every
    # 0.5s while locked and every 1.0-1.5s otherwise, so this is more than an
    # order of magnitude of slack: if nothing real has come back in this long,
    # the camera is not answering, whatever `available` says.
    GATE_STALE_S = float(os.getenv("JARVIS_GATE_STALE_S", "8"))
    ALERT_COOLDOWN_S = 60.0  # min gap between stranger Telegram alerts
    # How recently the owner must have been RECOGNISED for a stranger alert to be
    # suppressed. Live-gate session 4, with the phone camera finally live:
    #
    #   [GESTURE]         STRANGER: tried to use gesture control (alert sent, snap=…)
    #   [PROACTIVE AGENT] F-19: intruder reading held — streak 1/2.
    #
    # Two doors, the same room, opposite conclusions — and the trigger-happy one
    # is the one that messages his phone. The snapshot it sent was the OWNER.
    #
    # Both doors were guarded, so this is not F-19 reopening: it is the guards
    # disagreeing. `OWNER_GRACE_S` is 3.5s, which is the right patience for
    # deciding whether to let hands drive the cursor — you do not want a stranger
    # inheriting an engaged session. It is the wrong patience for accusing someone
    # of being an intruder, and both decisions were reading the same timestamp.
    #
    # F-19 settled the principle already: "a recognised owner 60 seconds ago is
    # much stronger evidence than one failed resolve now". So control stays twitchy
    # and the accusation gets patient.
    ALERT_OWNER_GRACE_S = float(os.getenv("JARVIS_ALERT_OWNER_GRACE_S", "90"))
    CURSOR_GRACE_S = 0.30    # hold the last reticle through a detector dropout
    DENY_TOAST_S = 8.0       # min gap between UNAUTHORIZED HUD toasts
    HUD_HEARTBEAT_S = 2.0    # re-send gesture_state even if unchanged, so the HUD can
                             # tell "state is stable" apart from "daemon is dead" (silence)

    def __init__(self, loop=None, emit: Callable[[dict], None] | None = None,
                 frame_sink: Callable | None = None):
        self.loop = loop                    # asyncio loop for the phone-alert leg
        # WP-3.2: every outward side effect leaves through `emit` (default: the
        # in-process dispatcher, i.e. exactly today's behaviour); each raw camera
        # frame also goes to `frame_sink` when set (P2: SharedFrameWriter.write).
        self.emit: Callable[[dict], None] = emit or self._default_emit
        self.frame_sink = frame_sink
        self.running = False
        self.thread: threading.Thread | None = None
        self.gestures_enabled = os.getenv("JARVIS_GESTURE", "1") == "1"
        self.auto_lock = os.getenv("JARVIS_AUTO_LOCK", "1") == "1"
        # Mirror both switches into the published state. Live-gate session 4:
        # the daemon was launched with JARVIS_AUTO_LOCK=0 and honoured it
        # internally, while GET /api/gesture/state kept answering
        # `"auto_lock": true` — the dict literal's default, which only the
        # voice-toggle setters ever corrected. The HUD and the phone read this
        # endpoint, so an operator who turned a switch OFF at boot was shown it
        # ON, which is the same "the barrier said one thing and did another"
        # class as F-19/F-21/F-25. Env-configured OFF is a real state, not a
        # default to be overwritten by one.
        gesture_state["enabled"] = self.gestures_enabled
        gesture_state["auto_lock"] = self.auto_lock
        # 60s, NOT 6s: at 6 a glance away from the camera blanked the monitor
        # (_lock spawns the lock overlay AND powers the display off), and a fresh
        # setup gets this default the moment face enrollment makes the gate
        # available. Kaustav's .env runs 120.
        self.absent_after = float(os.getenv("JARVIS_LOCK_AFTER", "60"))
        # F-25. The typed escape hatch defaulted to DISABLED on a barrier whose
        # only other exit was biometric — `lock_overlay.py` returns "break" for
        # every key when no code is set, so the hatch the docstring advertised
        # did not exist on a default install. One is generated when none is
        # configured, and printed here rather than only at lock time, because by
        # then the monitor is off.
        _cfg_code = (os.getenv("JARVIS_UNLOCK_CODE") or "").strip()
        if _cfg_code:
            self._unlock_code = _cfg_code
            print("[GESTURE] soft-lock unlock code: taken from "
                  "JARVIS_UNLOCK_CODE (not printed).", flush=True)
        else:
            import secrets
            self._unlock_code = f"{secrets.randbelow(10**6):06d}"
            print(f"[GESTURE] soft-lock unlock code for this session: "
                  f"{self._unlock_code}  — type it blind at the lock screen and "
                  f"press Enter. Set JARVIS_UNLOCK_CODE to choose your own.",
                  flush=True)
        self._overlay: subprocess.Popen | None = None
        # G5.3 cursor-halo + edge-toast overlay (separate click-through process)
        self._cursor_overlay: subprocess.Popen | None = None
        self._cursor_overlay_enabled = (
            os.getenv("JARVIS_GESTURE_OVERLAY", "1") == "1" and sys.platform == "win32")
        self._cursor_overlay_next_try = 0.0
        self._locked = False
        self._last_owner_t = -1e9
        # F-25: when the gate last produced a verdict about the PRESENT, and the
        # counter that proves it did. Both start "never", so the lock cannot arm
        # until the camera has actually answered once — a barrier that arms
        # before its own sensor works is a barrier with no exit.
        self._last_verdict_t = -1e9
        self._last_checks_ok = -1
        self._last_alert_t = -1e9
        self._last_toast_t = -1e9
        self._engaged_log = EngagedLog()      # dropout / denial lines (run 214046)
        self._fs = None                       # the open FrameSource, while there is one
        self._blind_since: float | None = None      # when the camera picture was lost
        self._down_log = LogLimiter()
        self._last_hud: dict | None = None
        self._last_hud_beat = -1e9   # wall-clock of the last gesture_state frame sent
        self._last_face_t = -1e9
        # WP-3.3: HUD cursor stream + pointer target
        self.practice_mode = False          # show the reticle without engaging control
        self._last_cursor_t = -1e9
        self._target_cache: tuple[float, str] = (-1e9, "os")
        # Desk 2026-11-16: the cursor was live on the HUD before "wake up" and an
        # open palm cut speech while nobody was talking. Two probes, both optional:
        #   awake_probe    -> True once STAGE 0 login is done (main.py wires it to
        #                     is_system_online). None = no gate (harnesses, P2).
        #   speaking_probe -> True while JARVIS is talking. None = speaker.py's flag
        #                     in thread mode; always True in P2 (barge_in, which
        #                     lives in P1, is the real gate there).
        # "gestures on" by voice is a manual override of the login gate.
        self.awake_probe: Callable[[], bool] | None = None
        self.speaking_probe: Callable[[], bool] | None = None
        self._manual_on = False
        # reticle smoothing state (see _publish_cursor)
        self._cur_seen_t = -1e9
        self._cur_last_p: dict | None = None
        # HUD clicks: +1 per engine click while the target is the HUD. Never
        # reset -- the HUD clicks when it sees the number go UP, so a reset
        # could only ever lose or replay a click.
        self._click_seq = 0

    def _default_emit(self, evt: dict) -> None:
        dispatch_perception_event(evt, self.loop)

    def _desk_awake(self) -> bool:
        """False while the desk is in STAGE 0 standby (not logged in) and the owner
        has not said "gestures on". Fails OPEN: a broken probe must not brick control."""
        if self._manual_on or self.awake_probe is None:
            return True
        try:
            return bool(self.awake_probe())
        except Exception:  # noqa: BLE001
            return True

    def _is_speaking(self) -> bool:
        p = self.speaking_probe
        if p is not None:
            try:
                return bool(p())
            except Exception:  # noqa: BLE001
                return True
        if self.emit != self._default_emit:
            return True                      # P2: the speaker lives in P1
        try:
            import speaker
            return bool(speaker.is_system_speaking)
        except Exception:  # noqa: BLE001 - safety gesture fails open
            return True

    def _cursor_reset(self) -> None:
        self._cur_last_p = None
        self._cur_seen_t = -1e9

    # ---- WP-3.3: HUD target, intents and cursor (publish only) ------------ #

    @staticmethod
    def _hud_only() -> bool:
        """JARVIS_GESTURE_TARGET=hud: the hand drives the HUD reticle, never Windows."""
        from modules.config import get_settings
        return str(get_settings().jarvis_gesture_target).lower() == "hud"

    @staticmethod
    def _place(engine, pointer, hud_only: bool) -> str:
        """Where the click went: screen pixels, or for a HUD click fractions of the HUD."""
        try:
            if hud_only:
                return " at=(%.3f, %.3f)" % tuple(engine.hand_xy)
            return " at=(%d, %d)" % pointer.where()
        except Exception:  # noqa: BLE001 -- a log line never costs a click
            return ""

    def _log_clicks(self, engine, pointer, intents, target: str, hud_only: bool) -> None:
        """One line per click, grab and drop, with who received it, where, and how far
        apart the fingers were (in hand sizes: closest, median, and when it ended).
        Run 004205 had no click line, so a lost tap could not be told from one that
        became a drag; run 170819 had no gap and no place, so a stray right click could
        not be told from a meant one. Called after the pointer, so the glide has landed."""
        where = "hud" if hud_only else "windows"
        front = " (hud in front)" if target == "hud" and not hud_only else ""
        for it in intents:
            label = _LOG_LABEL.get(it[0])
            if label is None:
                continue
            held = (f" held={engine.last_pinch_held_s:.2f}s gap={engine.last_pinch_gap:.2f}"
                    f" typical={engine.last_pinch_typical:.2f}"
                    f" release={engine.last_pinch_release:.2f}"
                    if not it[0].startswith("drag") else "")
            print(f"[GESTURE] {label} target={where}{front}{held}"
                  f"{self._place(engine, pointer, hud_only)}", flush=True)

    def _target(self, now: float | None = None) -> str:
        """"hud" when the settings flag says so, or the foreground window is the
        HUD (needs a running ScreenContextDaemon; otherwise settings only)."""
        if self._hud_only():
            return "hud"
        now = time.monotonic() if now is None else now
        if now - self._target_cache[0] < 0.5:
            return self._target_cache[1]
        target = "os"
        try:
            from modules import screen_context
            snap = screen_context.current_context()
            if snap is not None and not snap.payload.excluded:
                title = (snap.payload.title or "").lower()
                if "j.a.r.v.i.s" in title:
                    target = "hud"
        except Exception:  # noqa: BLE001 - a context fault means "os", never a crash
            target = "os"
        self._target_cache = (now, target)
        return target

    def _publish_intents(self, intents, target: str, steering: bool = False) -> None:
        """`steering` = the hand is driving a pointer or the practice reticle. The open
        palm is that pointer's own pose, so resting it is not a stop. WP-4.8 run 004205:
        a palm resting on the cursor in Step 7 cut the midnight nudge after 1 character.
        A released hand, his voice and the HUD stop all still cut speech."""
        for it in intents:
            name = it[0]
            if name == "stop" and not self._is_speaking():
                # An open palm is only a STOP while JARVIS is talking; otherwise it
                # is just a hand (desk 2026-11-16: it fired at hands passing his face).
                continue
            if name == "stop" and steering:
                self._engaged_log.palm_not_a_stop()
                continue
            if name in _COMMAND_INTENTS or (target == "hud" and name in _POINTER_INTENTS):
                p = {"intent": name, "target": target}
                if name == "scroll":
                    p["value"] = float(it[1])
                self.emit({"ev": EV_GESTURE_INTENT, "p": p,
                           "pri": 0 if name == "stop" else 1})   # Priority.SAFETY / USER

    def _publish_cursor(self, engine, handedness: str, now: float) -> None:
        """GESTURE_CURSOR while engaged (or in practice mode), coalesced to 30 Hz."""
        if not (engine.engaged or self.practice_mode):
            self._cursor_reset()
            return
        xy = getattr(engine, "hand_xy", None)
        if xy is None:
            # Detector dropout (1-5 frames is normal; hand over the face is worse).
            # Hold the last reticle for CURSOR_GRACE_S so it does not blink out.
            last = self._cur_last_p
            if last is None:
                return
            if now - self._cur_seen_t > self.CURSOR_GRACE_S:
                self._cursor_reset()
                return
            if now - self._last_cursor_t >= 1.0 / CURSOR_MAX_HZ:
                self._last_cursor_t = now
                self.emit({"ev": EV_GESTURE_CURSOR,
                           "p": dict(last, click_seq=self._click_seq)})
            return
        # The engine's hand_xy is already One-Euro filtered, deadzoned and frozen
        # through a pinch (WP-4.8 step 7, 2026-12-22). The moving average that
        # used to sit here filtered it a second time: more lag, no less jitter.
        x, y = float(xy[0]), float(xy[1])
        self._cur_seen_t = now
        if now - self._last_cursor_t < 1.0 / CURSOR_MAX_HZ:
            return
        self._last_cursor_t = now
        # ONE pinch decision: the engine's (_left is already hysteresis +
        # debounce). The daemon's own 2-frame wait on top of it is gone, and the
        # HUD clicks on click_seq -- the engine's committed clicks -- not on its
        # own pinch_amount threshold (WP-4.8 step 7, 2026-12-22).
        pinched = getattr(engine, "_left", None) is not None and bool(engine._left.down)
        pose = "pinch" if pinched else _CURSOR_POSE.get(engine.pose, "none")
        payload = {
            "x": min(max(x, 0.0), 1.0),
            "y": min(max(y, 0.0), 1.0),
            "pose": pose,
            "pinch": min(max(float(getattr(engine, "pinch_amount", 0.0)), 0.0), 1.0),
            "click_seq": self._click_seq,
            "engaged": bool(engine.engaged),
            "hand": "Left" if handedness == "Left" else "Right"}
        self._cur_last_p = payload
        self.emit({"ev": EV_GESTURE_CURSOR, "p": payload})

    def _judge_stranger(self, stranger, same_pos, res, now: float, fresh: bool,
                        frame) -> None:
        """One face check -> gesture_state["stranger"]. The same-position grace may
        withhold it at an unlocked desk; it never touches the owner's side."""
        held = same_pos.update(res, now, fresh=fresh, locked=self._locked)
        if stranger.update(res.stranger_present, now, uncertain=res.uncertain, hold=held):
            gesture_state["stranger"] = True
            if self._locked:
                self._stranger_alert(
                    frame, "approached the desk while you were away")
        else:
            gesture_state["stranger"] = False

    def _handle_intents(self, engine, pointer, stranger, frame, pts, intents,
                        owner_ok: bool, handedness: str, now: float):
        """Owner gate -> publish -> pointer. Returns (intents, denied)."""
        denied = False
        if intents and not owner_ok:
            # hands moving but the verified owner isn't in front of the
            # camera -> deny. Never leave a stranger an engaged session.
            denied = True
            self._engaged_log.denied(
                was_engaged=bool(engine.engaged),
                owner_age_s=(None if self._last_owner_t <= -1e8
                             else now - self._last_owner_t))
            if engine.engaged:
                engine.engaged = False
                engine._reset_motion_state()
            pointer.release_all()
            intents = []
            if pts is not None and stranger.confirmed:
                self._stranger_alert(frame, "tried to use gesture control")
            if time.monotonic() - self._last_toast_t > self.DENY_TOAST_S:
                self._last_toast_t = time.monotonic()
                self._ui({
                    "type": "gesture_state", **gesture_state,
                    "state": "denied", "denied": True})
        target = self._target()
        # Run 004205: with the HUD window in front nothing reached Windows, so the
        # hand could neither press the taskbar nor leave the HUD. Now it drives the
        # Windows cursor there too. HUD buttons get that real click, so the reticle
        # stays away: it would be a second pointer, and a second click.
        hud_only = self._hud_only()
        if owner_ok:
            if hud_only:
                # the HUD clicks once per engine click (see _publish_cursor); on
                # the OS target the pointer below does, so it is never both
                self._click_seq += sum(1 for it in intents if it[0] == "click")
            self._publish_intents(intents, target,
                                  steering=bool(engine.engaged or self.practice_mode))
            if hud_only or target != "hud" or self.practice_mode:
                self._publish_cursor(engine, handedness, now)
        if not hud_only:
            pointer.execute(intents)
        if owner_ok:
            self._log_clicks(engine, pointer, intents, target, hud_only)
        return intents, denied

    def _ui(self, frame: dict, mirror: bool = False) -> None:
        """Emit one HUD socket frame (a GESTURE_STATE event)."""
        self.emit({"ev": EV_GESTURE_STATE, "p": frame, "mirror": mirror})

    # ---- public toggles (voice fast-path / API) ------------------------- #

    def set_gestures_enabled(self, on: bool) -> None:
        self.gestures_enabled = on
        gesture_state["enabled"] = on
        self._manual_on = bool(on)          # "gestures on" overrides the login gate

    def set_auto_lock(self, on: bool) -> None:
        self.auto_lock = on
        gesture_state["auto_lock"] = on
        if not on and self._locked:
            self._unlock()

    # ---- lifecycle ------------------------------------------------------ #

    def start(self) -> None:
        if self.running:
            return
        self.running = True
        self.thread = threading.Thread(target=self._run, daemon=True,
                                       name="gesture-daemon")
        self.thread.start()
        print("[GESTURE] G3 daemon started.", flush=True)

    def _halt(self) -> None:
        self.running = False
        if self.thread:
            self.thread.join(timeout=3.0)

    def stop(self) -> None:
        self._halt()
        self._kill_overlay()
        self._locked = gesture_state["locked"] = False   # nothing is on the screen any more
        self._kill_cursor_overlay()

    def restart(self) -> None:
        """For the supervisor: stop, THEN start. `start()` alone does nothing while
        `running` is set, which is how a daemon that had lost its camera stayed
        "alive" for the rest of run 011449.

        A soft lock survives this: its overlay is left up and `_locked` stays, so a
        camera fault is never a way past the lock. The new session decides as usual.
        """
        old = self.thread
        self._halt()
        if old is not None and old.is_alive():
            # `_mine()` ends it as soon as whatever it is stuck in returns
            print("[GESTURE] restart: the old session has not ended yet; it ends by "
                  "itself and keeps no camera from the new one.", flush=True)
        self.start()

    def _mine(self) -> bool:
        """May the calling thread go on? Not after `stop()`, and not when `restart()`
        has put a newer thread in its place."""
        return self.running and self.thread in (None, threading.current_thread())

    def frame_age(self) -> float | None:
        """Seconds since the camera last gave a frame, for the supervisor. None when
        no camera is open: the daemon knows that, says so, and tries again itself."""
        age = getattr(self._fs, "frame_age", None)
        return age() if callable(age) else None

    # ---- no picture ------------------------------------------------------ #

    #: No frame for this long is "no picture" on the HUD. Three empty reads, so a
    #: decoder hiccup on a phone stream does not flash the warning.
    NO_PICTURE_S = 3.0

    def _no_picture(self, engine, pointer) -> None:
        """One loop pass without a frame. Run 011449 skipped such passes without a
        word: no face check, no HUD state, no overlay frame and nothing in the log."""
        age = self.frame_age()
        if age is None or age < self.NO_PICTURE_S:
            return
        if self._blind_since is None:
            self._blind_since = time.monotonic() - age
            print(f"[GESTURE] no camera picture for {age:.0f}s: face checks, hand "
                  f"control and the absence lock are blind until it is back.", flush=True)
            pointer.release_all()            # never leave a button held down unseen
        self._hud(engine, "no_signal")

    def _picture_back(self) -> None:
        if self._blind_since is not None:
            print(f"[GESTURE] the camera picture is back after "
                  f"{time.monotonic() - self._blind_since:.0f}s.", flush=True)
            self._blind_since = None

    def _camera_down(self, seconds: float) -> None:
        """Wait before the next try, and keep telling the HUD that there is no
        camera. In short steps, so `stop()` does not have to outwait it. Silent
        while someone else (a face scan) feeds the bus: then there IS a picture."""
        from modules import frame_bus
        end = time.monotonic() + seconds
        while self._mine() and time.monotonic() < end:
            try:
                self._overlay_left()
                if not frame_bus.active():
                    self._hud(None, "camera_error")
            except Exception as e:  # noqa: BLE001 — this runs in the retry shell
                print(f"[GESTURE] camera state not sent: {e}", flush=True)
            time.sleep(min(0.25, max(0.0, end - time.monotonic())))

    def _say_down(self, line: str) -> None:
        """A missing camera is tried again for ever; its log lines are not."""
        held = self._down_log.take()
        if held is not None:
            more = f" ({held} more like this not shown)" if held else ""
            print(f"[GESTURE] {line}{more}", flush=True)

    # ---- cursor overlay (G5.3) ------------------------------------------ #

    def _ensure_cursor_overlay(self) -> None:
        """Lazily (re)spawn the click-through halo/toast process, rate-limited."""
        if not self._cursor_overlay_enabled:
            return
        if self._cursor_overlay is not None and self._cursor_overlay.poll() is None:
            return
        now = time.monotonic()
        if now < self._cursor_overlay_next_try:
            return
        self._cursor_overlay_next_try = now + 10.0
        try:
            self._cursor_overlay = subprocess.Popen(
                [sys.executable, "cursor_overlay.py"],
                cwd=os.path.dirname(os.path.abspath(__file__)),
                stdin=subprocess.PIPE,
                creationflags=0x08000000 if sys.platform == "win32" else 0)
        except Exception as e:  # noqa: BLE001
            print(f"[GESTURE] cursor overlay spawn failed: {e}", flush=True)
            self._cursor_overlay = None

    def _feed_cursor_overlay(self, frame: dict) -> None:
        """Push one gesture-state frame to the overlay's stdin (best-effort)."""
        if not self._cursor_overlay_enabled:
            return
        if frame.get("state") not in ("camera_error", "no_signal"):
            self._ensure_cursor_overlay()       # nothing to draw without a picture
        ov = self._cursor_overlay
        if ov is None or ov.stdin is None:
            return
        try:
            ov.stdin.write((json.dumps(frame) + "\n").encode("utf-8"))
            ov.stdin.flush()
        except Exception:
            # overlay died / pipe broke — drop it; _ensure respawns (rate-limited)
            try:
                ov.terminate()
            except Exception:
                pass
            self._cursor_overlay = None

    def _kill_cursor_overlay(self) -> None:
        if self._cursor_overlay is not None:
            try:
                self._cursor_overlay.terminate()
            except Exception:
                pass
            self._cursor_overlay = None

    # ---- HUD ------------------------------------------------------------ #

    def _hud(self, engine, state: str, denied: bool = False, force: bool = False) -> None:
        gate = gesture_state
        gate.update({
            "state": state,
            "pose": getattr(engine, "pose", "none") if engine else "none",
            "engaged": bool(engine and engine.engaged),
            "clutch": bool(engine and getattr(engine, "clutch", False)),
            "denied": denied,
            "locked": self._locked,
            "suspended": gesture_arbiter.is_suspended(),
            "suspend_reason": gesture_arbiter.active_reason(),
            "start_progress": round(getattr(engine, "start_progress", 0.0), 2) if engine else 0.0,
            "stop_progress": round(getattr(engine, "stop_progress", 0.0), 2) if engine else 0.0,
            "ts": time.time(),
        })
        key = {k: v for k, v in gate.items() if k not in ("ts", "last_action_ts")}
        now_wall = time.time()
        stale = (now_wall - self._last_hud_beat) >= self.HUD_HEARTBEAT_S
        if force or key != self._last_hud or stale:
            self._last_hud = key
            self._last_hud_beat = now_wall
            self._ui({"type": "gesture_state", **gate}, mirror=True)
            self._feed_cursor_overlay({
                "state": gate["state"], "engaged": gate["engaged"],
                "clutch": gate.get("clutch", False), "suspended": gate["suspended"],
                "denied": gate["denied"], "pose": gate["pose"],
                "locked": gate["locked"],
                "last_action": gate.get("last_action"),
                "last_action_ts": gate.get("last_action_ts", 0.0),
            })

    # ---- lock / unlock --------------------------------------------------- #

    def _lock(self, pointer) -> None:
        if self._locked:
            return
        from modules.lock_policy import never_lock
        if never_lock():
            # Said once per attempt rather than silently: a guard that hides the
            # thing it prevented is how nobody notices it is on.
            print("[GESTURE] soft lock SUPPRESSED — JARVIS_NEVER_LOCK is set.",
                  flush=True)
            return
        self._locked = True
        gesture_state["locked"] = True
        try:
            pointer.release_all()
        except Exception:
            pass
        try:
            # F-25: the overlay is a separate process, so the code has to travel
            # to it. Passed in the environment rather than on argv, which is
            # readable from any process list on the machine.
            _env = dict(os.environ)
            _env["JARVIS_UNLOCK_CODE"] = self._unlock_code
            self._overlay = subprocess.Popen(
                [sys.executable, "lock_overlay.py"],
                cwd=os.path.dirname(os.path.abspath(__file__)),
                stdin=subprocess.PIPE,
                env=_env,
                creationflags=0x08000000 if sys.platform == "win32" else 0)
        except Exception as e:  # noqa: BLE001
            print(f"[GESTURE] overlay spawn failed: {e}", flush=True)
            self._overlay = None
        _monitor_power(off=True)
        self._ui({"status": "security_locked",
                  "message": "USER ABSENT. DESK SOFT-LOCKED."})
        print("[GESTURE] desk soft-locked (owner away).", flush=True)

    def _kill_overlay(self) -> None:
        if self._overlay is not None:
            try:
                self._overlay.terminate()
            except Exception:
                pass
            self._overlay = None

    def _overlay_left(self) -> bool:
        """The overlay ended by itself: he typed the code or used a panic key. The desk
        is open, so the lock is over. Until 2026-12-27 `locked` stayed up until the
        camera knew him, and no voice is answered at a locked desk."""
        if not self._locked or self._overlay is None or self._overlay.poll() is None:
            return False
        print("[GESTURE] the lock screen was closed at the keyboard.", flush=True)
        self._unlock()
        return True

    def _unlock(self) -> None:
        if not self._locked:
            return
        self._locked = False
        gesture_state["locked"] = False
        self._kill_overlay()
        _monitor_power(off=False)
        self._ui({"status": "online",
                  "message": "OWNER VERIFIED. DESK UNLOCKED."})
        print("[GESTURE] owner back — desk unlocked.", flush=True)

    # ---- stranger alert --------------------------------------------------- #

    def _stranger_alert(self, frame, context: str) -> None:
        now = time.monotonic()
        if now - self._last_alert_t < self.ALERT_COOLDOWN_S:
            return
        # Suppressed here rather than at the two call sites, so a third door added
        # later inherits it — root cause #4 is that a class fixed one site at a
        # time stays open. See ALERT_OWNER_GRACE_S for what this costs and why.
        _since_owner = now - self._last_owner_t
        if _since_owner <= self.ALERT_OWNER_GRACE_S:
            # Logged, not silent: F-19's own lesson is that a suppressed alarm
            # leaving no trace is indistinguishable from a resolver that never
            # fired.
            print(f"[GESTURE] stranger alert SUPPRESSED ({context}) — the owner was "
                  f"recognised {_since_owner:.0f}s ago, inside the "
                  f"{self.ALERT_OWNER_GRACE_S:.0f}s alert grace.", flush=True)
            return
        self._last_alert_t = now
        jpeg = None
        try:
            import cv2
            ok, buf = cv2.imencode(".jpg", frame)
            if ok:
                jpeg = bytes(buf.tobytes())
        except Exception:
            jpeg = None
        msg = (f"Security notice, Sir: an unrecognised person {context}. "
               f"Gesture control stayed locked to you.")
        # The snapshot file + Telegram/owner-notify leg + log line happen in
        # dispatch_perception_event (P1 in process mode, inline in thread mode).
        self.emit({"ev": EV_VISION_STRANGER,
                   "p": {"context": context, "msg": msg, "jpeg": jpeg}})

    # ---- main loop -------------------------------------------------------- #

    def _run(self) -> None:
        while self._mine():  # outer retry shell — daemon never dies
            try:
                self._session()
            except Exception as e:  # noqa: BLE001
                if getattr(e, "kind", None) == "dead":
                    self._say_down(f"camera lost ({e}), opening it again in 10s")
                else:
                    import traceback
                    print(f"[GESTURE] session fault: {e}\n{traceback.format_exc()}", flush=True)
                gesture_state["state"] = "camera_error"
                self._camera_down(10.0)

    def _session(self) -> None:
        import cv2
        from modules.face_gate import (
            AbsenceTracker, FaceGate, MotionDetector, SamePosGrace, StrangerConfirmer)
        from modules.gesture_camera import CameraError, parse_sources
        from modules.gesture_engine import GestureConfig, GestureEngine
        from modules.gesture_pointer import PointerBackend
        from modules import frame_bus

        # G6.3 camera auto-select: probe a prioritized list (JARVIS_CAM_SOURCES,
        # comma-separated indices/URLs), use the first that opens + delivers a
        # frame; falls back to the single legacy JARVIS_CAM.
        sources = parse_sources(os.getenv("JARVIS_CAM_SOURCES"), os.getenv("JARVIS_CAM", "0"))
        cam_w, cam_h, cam_res = _cam_res()
        try:
            fs, first_seq = open_gesture_camera(sources, cam_w, cam_h, cam_res,
                                                sink=self.frame_sink)
        except CameraError as e:
            gesture_state["state"] = "camera_error"
            # "busy" is another opener holding the device (a face scan, a few
            # seconds), not a missing camera: come back quickly.
            wait_s = BUSY_RETRY_S if e.kind == "busy" else 30.0
            self._say_down(f"camera unavailable [{e.kind}] — retry in {wait_s:.0f}s\n{e}")
            self._camera_down(wait_s)
            return
        self._fs = fs
        # ── everything from here to the main loop must release the camera ────
        # `make_frame_source` has already opened a cv2.VideoCapture AND started a
        # reader thread, but the try/finally that releases it does not begin until
        # the loop below. Between the two sit model loads and file reads that can
        # raise — FaceGate pulls in face recognition, gesture_calibration.load()
        # touches disk. A raise in that window leaked the capture and left its
        # reader thread calling read() forever, so the NEXT session opened a second
        # capture on a device the first one still held. That degrades over
        # sessions, which is the shape F-08 kept presenting as and never
        # reproduced on demand.
        # `make_frame_source` has ALREADY opened a cv2.VideoCapture and started a
        # reader thread, but the try/finally that releases it does not begin until
        # the main loop below. Between the two sit a model load and a disk read
        # that can raise — FaceGate pulls in face recognition, and
        # gesture_calibration.load() touches a file. A raise anywhere in that
        # window leaked the capture and left its reader thread calling read()
        # forever, so the NEXT session opened a second capture on a device the
        # first one still held. That degrades across sessions rather than failing
        # once, which is the shape F-08 kept presenting as and was never
        # reproduced on demand.
        try:
            gesture_state["camera"] = str(fs.source)
            if len(sources) > 1:
                print(f"[GESTURE] camera auto-select: chose {fs.source} "
                      f"from {sources}", flush=True)

            landmarker = None
            try:
                from modules import boot_disk
                with boot_disk.turn("hand control"):
                    import mediapipe as mp
                    from mediapipe.tasks.python import BaseOptions, vision
                landmarker = vision.HandLandmarker.create_from_options(
                    vision.HandLandmarkerOptions(
                        base_options=BaseOptions(model_asset_path=MODEL_PATH),
                        running_mode=vision.RunningMode.VIDEO,
                        num_hands=1,
                        # G5.4: lower these (env) to lock onto a faint distant hand
                        min_hand_detection_confidence=_envf("JARVIS_HAND_DET_CONF", 0.5),
                        min_hand_presence_confidence=_envf("JARVIS_HAND_PRESENCE_CONF", 0.5),
                        # 0.45: skin-on-skin (hand over the face) dropped the
                        # track at 0.5 — desk 2026-11-16.
                        min_tracking_confidence=_envf("JARVIS_HAND_TRACK_CONF", 0.45)))
                mp_image_fmt = mp.ImageFormat.SRGB
                mp_image = mp.Image
            except Exception as e:  # noqa: BLE001
                print(f"[GESTURE] hand model unavailable ({e}) — presence-only mode", flush=True)

            engine = GestureEngine(GestureConfig.from_env())
            pointer = PointerBackend()
            print(pointer_config_line(engine.cfg, pointer.glide), flush=True)
            gate = FaceGate()
            motion = MotionDetector()
            absence = AbsenceTracker(absent_after_s=self.absent_after)
            # one off-axis check must not fire an intruder alert on the owner
            stranger = StrangerConfirmer(
                needed=_envf("JARVIS_STRANGER_CONFIRM", 3.0),
                window_s=_envf("JARVIS_STRANGER_WINDOW_S", 3.0))
            same_pos = SamePosGrace()        # Kaustav's Option A, 2026-12-25
            # ONE resolver, per camera: env > this camera's calibration > ON.
            # (The old read put the file's global flag before the env var and
            # let a phone-era "mirror": false un-flip webcam 0, WP-4.8 step 7.)
            mirror, mirror_from = gesture_calibration.resolve_mirror(fs.source)
            print(f"[GESTURE] mirror={'on' if mirror else 'off'} for camera "
                  f"{gesture_calibration.source_key(fs.source)} (from {mirror_from})",
                  flush=True)
            roi_enabled = os.getenv("JARVIS_GESTURE_ROI", "1") == "1"  # G5.4 distance ROI
            roi = gesture_roi.RoiTracker.from_env()
            # Kaustav's call: the owner check holds while the hand is tracked.
            hold = OwnerHold(hold_gap_s(),
                             enabled=os.getenv("JARVIS_GESTURE_OWNER_HOLD", "1") == "1")
            print(f"[GESTURE] owner hold {'on' if hold.enabled else 'off'}: "
                  f"gap={hold.gap_s:.2f}s (engine lost_grace={engine.cfg.lost_grace_s:.2f}s)",
                  flush=True)
            holding = False
        except BaseException:
            # Release and re-raise: the retry shell still sees the real fault, but
            # it no longer inherits a camera nobody owns.
            print("[GESTURE] session setup failed — releasing the camera before "
                  "the retry, so the next attempt is not fighting this one.",
                  flush=True)
            if self._fs is fs:
                self._fs = None
            try:
                fs.release()
            except Exception:  # noqa: BLE001
                pass
            raise

        seq = first_seq
        try:
            while self._mine():
                # ---- state-tiered pacing (the optimisation core) ----
                if self._overlay_left():
                    absence.reset(time.monotonic())
                if self._locked:
                    time.sleep(0.5)                    # ~2 fps
                elif gesture_arbiter.is_suspended() or not (engine.engaged and self.gestures_enabled):
                    time.sleep(0.11)                   # ~9 fps idle scan
                # ACTIVE: no sleep — read_new blocks on the camera (~30 fps)

                seq, frame = fs.read_new(seq, timeout=1.0)
                if frame is None:
                    engine.process(None, time.perf_counter())
                    self._no_picture(engine, pointer)
                    continue
                self._picture_back()
                # This daemon OWNS the camera; scan_for_faces and ambient_vision
                # read its frames off the bus instead of opening their own
                # capture, which used to kill this stream mid-session (an IP
                # Webcam MJPEG endpoint won't serve three readers). The reader
                # thread puts them there (see `open_gesture_camera`), so the bus
                # runs from the moment the device opens. PRE-mirror: that is the
                # orientation those two consumers saw from their own captures, so
                # sharing changes contention only, never what they recognise.
                # face_gate below reads that same unmirrored frame (WP-4.8 run
                # 214046): SFace is not mirror-invariant, and a flipped probe
                # against the unflipped enrolment dropped the owner while he sat
                # there.
                unmirrored = frame
                if mirror:
                    frame = cv2.flip(frame, 1)
                now = time.perf_counter()

                # ---- face + motion (cheap, cadenced) ----
                moving = motion.update(frame)
                face_every = 0.5 if self._locked else (1.5 if engine.engaged else 1.0)
                if now - self._last_face_t >= face_every and gate._ensure():
                    self._last_face_t = now
                    res = gate.check(unmirrored)
                    # F-25: `check()` hands back the PREVIOUS verdict on a fault,
                    # so the only way to know this one is about now is that the
                    # gate's completed-pass counter moved.
                    fresh = gate.checks_ok != self._last_checks_ok
                    if fresh:
                        self._last_checks_ok = gate.checks_ok
                        self._last_verdict_t = now
                    if res.owner_present:
                        self._last_owner_t = now
                    # HUD shows the GRACE-smoothed owner, not the raw check:
                    # SFace drops the owner for a check whenever he looks away
                    # from the lens, and the tick flickering off is a lie while
                    # control is still (correctly) allowed.
                    gesture_state["owner"] = (
                        (now - self._last_owner_t) <= self.OWNER_GRACE_S)
                    # Track B: hand the desk verdict to presence_probe (push, not
                    # pull — that module must never import the camera stack) so
                    # owner_notify can route "he's right here" vs "he's home".
                    self.emit({"ev": EV_VISION_PRESENCE,
                               "p": {"owner": bool(gesture_state["owner"])}})
                    self._judge_stranger(stranger, same_pos, res, now, fresh, frame)
                res = gate.last
                owner_ok = (now - self._last_owner_t) <= self.OWNER_GRACE_S
                if gate.available is False:
                    owner_ok = True   # gate unenrolled/broken -> don't brick control

                # F-25. The trap was an asymmetry: arming needed only a camera
                # that was REACHABLE, clearing needed a RECOGNISED FACE. A camera
                # that is reachable but blind — lens covered, pointed at a wall,
                # stream frozen mid-decode — satisfies the first and can never
                # satisfy the second. That is not a narrow window; it is most of
                # the ways a camera fails. The desk locked, the monitor powered
                # off on top of the overlay, keys and clicks were swallowed, and
                # the owner got out by closing VS Code.
                #
                # So the two conditions read the same evidence now: a verdict
                # about the present moment.
                _gate_fresh = (now - self._last_verdict_t) <= self.GATE_STALE_S

                # ---- locked: the owner, or a gate that has stopped answering --
                if self._locked:
                    if owner_ok:
                        self._unlock()
                        absence.reset(now)
                    elif not _gate_fresh:
                        # The subsystem whose failure raised the barrier is no
                        # longer able to make the decision that lifts it. A
                        # barrier that cannot decide must not hold the desk: the
                        # cost of releasing is a machine left unlocked while
                        # nobody can see the room, and the cost of holding is the
                        # owner physically shut out of his own desk with the
                        # monitor dark. Those are not close.
                        print(f"[GESTURE] F-25: no usable face verdict for "
                              f"{now - self._last_verdict_t:.0f}s — releasing the "
                              f"soft lock rather than holding it on a blind camera.",
                              flush=True)
                        self._unlock()
                        absence.reset(now)
                    self._hud(engine, "locked")
                    continue

                # ---- absence -> soft lock ----
                # `_gate_fresh` as well as `gate.available`: see the note above.
                if self.auto_lock and gate.available and _gate_fresh and absence.update(
                        res.owner_present, res.any_face, moving, now):
                    if engine.engaged:
                        engine.process(None, now + 10.0)  # force-release drag state
                        engine.engaged = False
                    self._lock(pointer)
                    self._hud(engine, "locked", force=True)
                    continue

                # ---- hands ----
                suspended = gesture_arbiter.is_suspended()
                standby = not self._desk_awake()   # STAGE 0: not logged in yet
                if (landmarker is None or not self.gestures_enabled or suspended
                        or standby):
                    if (suspended or standby) and engine.engaged:
                        # JARVIS's own GUI automation took the cursor — release
                        # any in-progress drag and disengage so the two never
                        # issue pointer input at the same time (G4 arbiter).
                        engine.process(None, now + 10.0)
                        engine.engaged = False
                        engine._reset_motion_state()
                        pointer.release_all()
                    if suspended:
                        state = "suspended"
                    elif not self.gestures_enabled:
                        state = "disabled"
                    else:
                        state = "idle"
                    self._hud(engine, state)
                    continue

                # G5.4 distance ROI: crop around the tracked hand (or, before a
                # hand is seen, around/below the owner's face) so a far hand fills
                # MediaPipe's ~192px model input. Landmarks are remapped back to
                # full-frame space so the cursor never jumps when the crop moves.
                fh_px, fw_px = frame.shape[0], frame.shape[1]
                crop = None
                if roi_enabled:
                    face_box_norm = None
                    roi_box = roi_face_box(res.face_box, fw_px, mirror)
                    if roi_box is not None:
                        bx, by, bw, bh = roi_box
                        face_box_norm = (bx / fw_px, by / fh_px, bw / fw_px, bh / fh_px)
                    crop = roi.next_crop(fw_px, fh_px, face_box_norm)

                if crop is not None:
                    rx, ry, rw, rh = crop
                    rgb = cv2.cvtColor(frame[ry:ry + rh, rx:rx + rw], cv2.COLOR_BGR2RGB)
                else:
                    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)

                result = landmarker.detect_for_video(
                    mp_image(image_format=mp_image_fmt, data=rgb), int(now * 1000))
                if result.hand_landmarks:
                    raw = [(p.x, p.y, p.z) for p in result.hand_landmarks[0]]
                    pts = (gesture_roi.remap_landmarks(raw, crop, fw_px, fh_px)
                           if crop is not None else raw)
                    handedness = (result.handedness[0][0].category_name
                                  if result.handedness else "Right")
                    if roi_enabled:
                        roi.update(gesture_roi.hand_box(pts))
                else:
                    pts, handedness = None, "Right"
                    if roi_enabled:
                        roi.miss()

                engaged_before = engine.engaged
                intents = engine.process(pts, now, handedness)
                self._engaged_log.frame(hand=pts is not None,
                                        engaged_before=engaged_before,
                                        engaged_after=engine.engaged, now=now)

                # The hands' owner verdict: the raw one, held while the hand
                # that an owner sighting armed stays tracked (see OwnerHold).
                hands_owner_ok = hold.update(
                    owner_ok=owner_ok, hand=pts is not None, engaged=engine.engaged,
                    stranger=bool(gesture_state.get("stranger")), now=now)
                if (hands_owner_ok and not owner_ok) != holding:
                    holding = not holding
                    if holding:
                        print("[GESTURE] owner check HELD: face out of grace, hand "
                              "tracked since the last owner sighting", flush=True)
                    elif owner_ok:
                        print("[GESTURE] owner check hold ended: face verified again",
                              flush=True)
                    # otherwise hold.update has just logged the release reason

                # owner gate -> publish (WP-3.3) -> pointer; see _handle_intents
                intents, denied = self._handle_intents(
                    engine, pointer, stranger, frame, pts, intents,
                    hands_owner_ok, handedness, now)
                action = next((_ACTION_LABEL[i[0]] for i in intents
                               if i[0] in _ACTION_LABEL), None)
                if action:
                    gesture_state["last_action"] = action
                    gesture_state["last_action_ts"] = time.time()
                self._hud(engine, "active" if engine.engaged else "idle", denied,
                          force=bool(action))
        finally:
            try:
                pointer.release_all()
            except Exception:
                pass
            if landmarker is not None:
                landmarker.close()
            if self._fs is fs:
                self._fs = None
            fs.release()
            # camera is gone — drop the shared frame so no reader treats the last
            # one as live and skips opening its own capture
            frame_bus.clear()


class PerceptionProxy:
    """P1-side handle on the perception process (WP-3.2).

    Same surface as `GestureDaemon` (start/stop/set_gestures_enabled/
    set_auto_lock) plus liveness + restart for `DaemonSupervisor.adopt_thread`.
    Owns the spawned child (P2), pumps its event queue on a thread through
    `dispatch_perception_event`, mirrors `gesture_state` from the events (so
    `/api/gesture/state` reads the same dict shape) and attaches a
    `SharedFrameReader` to `frame_bus`.
    """

    EVT_QUEUE_MAX = 256
    CTL_QUEUE_MAX = 32
    STOP_JOIN_S = 3.0

    def __init__(self, loop=None, shm_name: str | None = None,
                 options: dict | None = None):
        self.loop = loop
        self.shm_name = shm_name
        self.options = dict(options or {})
        self.running = False
        self.process = None
        self.restarts = 0
        self.gestures_enabled = os.getenv("JARVIS_GESTURE", "1") == "1"
        self.auto_lock = os.getenv("JARVIS_AUTO_LOCK", "1") == "1"
        gesture_state["enabled"] = self.gestures_enabled
        gesture_state["auto_lock"] = self.auto_lock
        self._ctx = None
        self._evt_q = None
        self._ctl_q = None
        self._until = None
        self._reason = None
        self._reader = None
        self._pump: threading.Thread | None = None
        self._pump_stop: threading.Event | None = None
        self._last_event_t: float | None = None
        self._lock = threading.RLock()
        self.crashes = 0                    # child failures since the last long healthy run
        self._started_t: float | None = None
        self._fallback = None               # the in-thread daemon, once process mode gave up

    #: Child crashes (or stalls the supervisor had to restart) tolerated before the
    #: proxy gives up on process mode and runs the in-thread daemon instead (§2.8).
    MAX_CRASH_RESPAWNS = 3
    #: A child that stayed up this long before dying starts the count afresh: three
    #: crashes over a week are not the crash loop this rule exists for.
    CRASH_RESET_AFTER_S = 120.0

    @property
    def thread(self):
        """The child process, under the name main.py's thread-daemon wiring reads
        (`.thread.is_alive()` is valid on a Process). After the fallback it is the
        in-thread daemon's thread, so the supervisor keeps watching the live one."""
        fb = self._fallback
        return fb.thread if fb is not None else self.process

    @property
    def fell_back(self) -> bool:
        return self._fallback is not None

    # ---- liveness (for DaemonSupervisor.adopt_thread) -------------------- #

    def is_alive(self) -> bool:
        p = self.thread
        return bool(p is not None and p.is_alive())

    def beat_age(self) -> float | None:
        t = self._last_event_t
        return None if t is None else time.monotonic() - t

    def frame_age(self) -> float | None:
        """Like `GestureDaemon.frame_age`, read off the child's shared frames. None
        before its first frame, and while it reports a missing camera itself."""
        fb = self._fallback
        if fb is not None:
            return fb.frame_age()
        reader = self._reader
        if reader is None or gesture_state.get("state") == "camera_error":
            return None
        return reader.age()

    def restart(self) -> None:
        """Tear down a dead/stalled child and spawn a fresh one (or, once the
        crash budget is spent, hand over to the in-thread daemon)."""
        with self._lock:
            self.restarts += 1
            fb = self._fallback
            if fb is not None:
                if fb.thread is not None and fb.thread.is_alive():
                    fb.restart()        # alive but blind: start() would do nothing
                else:
                    self._start_fallback()
                return
            if self.process is not None and self._count_crash():
                return
            self._teardown(graceful=False)
            self.start()

    def _count_crash(self) -> bool:
        """Book one child failure. True = the budget is spent and the proxy fell
        back to the in-thread daemon (the caller must not spawn again)."""
        started = self._started_t
        if started is not None and time.monotonic() - started >= self.CRASH_RESET_AFTER_S:
            self.crashes = 0
        self.crashes += 1
        print(f"[GESTURE] perception process (P2) died "
              f"({self.crashes}/{self.MAX_CRASH_RESPAWNS}).", flush=True)
        if self.crashes < self.MAX_CRASH_RESPAWNS:
            return False
        self._fall_back()
        return True

    def _fall_back(self) -> None:
        """Process mode has failed repeatedly: stop respawning it and run the same
        daemon in this process, as `JARVIS_PERCEPTION_PROC=0` would have."""
        self._teardown(graceful=False)
        self.running = False
        fb = self._thread_daemon_factory()
        fb.loop = self.loop
        try:
            fb.set_gestures_enabled(self.gestures_enabled)
            fb.set_auto_lock(self.auto_lock)
            fb._manual_on = False       # a boot-time sync is not a spoken "gestures on"
        except Exception as e:  # noqa: BLE001
            print(f"[GESTURE] fallback switch sync fault: {e}", flush=True)
        self._fallback = fb
        self._start_fallback()
        print(f"[GESTURE] perception process failed {self.crashes} times — "
              f"fell back to the in-thread daemon.", flush=True)
        try:
            from modules.contracts import AlertPayload, Ev, Source, make_event
            from modules.event_bus import get_bus
            get_bus().publish_threadsafe(make_event(
                Ev.SYS_ALERT, Source.SYSTEM, AlertPayload(
                    level="warn", title="Perception process fell back",
                    message=(f"The perception process crashed {self.crashes} times. "
                             "Gestures and presence now run inside the main process; "
                             "restart the backend to try process mode again."))))
        except Exception as e:  # noqa: BLE001 — no bus (headless) must not undo the fallback
            print(f"[GESTURE] fallback alert not published: {e}", flush=True)

    def _start_fallback(self) -> None:
        fb = self._fallback
        t = fb.thread
        if t is None or not t.is_alive():
            fb.running = False      # a thread that died leaves `running` True
        fb.start()

    @staticmethod
    def _thread_daemon_factory():
        return gesture_daemon       # the module singleton (defined below the class)

    # ---- public toggles --------------------------------------------------- #

    def set_gestures_enabled(self, on: bool) -> None:
        self.gestures_enabled = on
        if self._fallback is not None:
            self._fallback.set_gestures_enabled(on)
            return
        gesture_state["enabled"] = on
        self._send({"cmd": "set_gestures_enabled", "value": bool(on)})

    def set_auto_lock(self, on: bool) -> None:
        self.auto_lock = on
        if self._fallback is not None:
            self._fallback.set_auto_lock(on)
            return
        gesture_state["auto_lock"] = on
        self._send({"cmd": "set_auto_lock", "value": bool(on)})

    # The soft-lock exit (`action_engine` clear_soft_lock) reads `_locked` and calls
    # `_unlock()` on whatever `active_daemon()` returns. The lock lives in P2, so
    # both are forwarded — otherwise process mode is a desk he cannot unlock.
    @property
    def _locked(self) -> bool:
        if self._fallback is not None:
            return bool(getattr(self._fallback, "_locked", False))
        return bool(gesture_state.get("locked"))

    def _unlock(self) -> None:
        if self._fallback is not None:
            self._fallback._unlock()
            return
        self._send({"cmd": "unlock"})

    def _send(self, msg: dict) -> bool:
        q = self._ctl_q
        if q is None:
            return False
        try:
            q.put_nowait(msg)
            return True
        except Exception:  # noqa: BLE001 — a full control queue must not stall callers
            return False

    # ---- lifecycle -------------------------------------------------------- #

    def start(self) -> None:
        with self._lock:
            if self._fallback is not None:
                self._start_fallback()
                return
            if self.running and self.is_alive():
                return
            if self.process is not None:
                # A previous child that is gone without `stop()` crashed. main.py's
                # supervisor restart lands here (it calls `start()`), so this is
                # where the crash budget is counted.
                if not self.process.is_alive() and self._count_crash():
                    return
                self._teardown(graceful=False)
            import multiprocessing as mp
            import perception_worker
            from modules import camera_owner, frame_bus, shm_frame
            # P2 is about to open the camera from ANOTHER process, which this
            # process's open lock cannot serialise. So: hand back any device this
            # process holds for the HUD feed, then register P2 as the owner -
            # with a liveness probe, so a P2 that dies stops counting at once.
            try:
                camera_owner.release()
            except Exception as e:  # noqa: BLE001
                print(f"[GESTURE] camera hand-over before P2 failed: {e}", flush=True)
            self._ctx = mp.get_context("spawn")
            self._evt_q = self._ctx.Queue(maxsize=self.EVT_QUEUE_MAX)
            self._ctl_q = self._ctx.Queue(maxsize=self.CTL_QUEUE_MAX)
            self._until = self._ctx.Value("d", 0.0)
            self._reason = self._ctx.Value("i", 0)
            gesture_arbiter.use_shared_backend(self._until, self._reason, writer=True)
            opts = dict(self.options)
            if self.shm_name:
                opts.setdefault("shm_name", self.shm_name)
            self._reader = shm_frame.SharedFrameReader(
                self.shm_name or shm_frame.DEFAULT_NAME)
            # Drop whatever an in-process opener left on the bus (ambient vision
            # publishes and never clears; a HUD owner that outlived release()'s
            # join never reached its own clear). P2's frames must not start out
            # behind a leftover.
            frame_bus.clear()
            frame_bus.attach_reader(self._reader)
            self.process = self._ctx.Process(
                target=perception_worker.main,
                args=(self._evt_q, self._ctl_q, self._until, self._reason, opts),
                name="perception-p2", daemon=True)
            self.process.start()
            self.running = True
            # registered only now: the probe reads running + process, and asked
            # any earlier it would answer False and be dropped as dead
            camera_owner.set_external_owner(self._owns_camera)
            self._started_t = self._last_event_t = time.monotonic()
            self._pump_stop = threading.Event()
            self._pump = threading.Thread(
                target=self._pump_loop, args=(self._evt_q, self._pump_stop),
                daemon=True, name="p2-bridge")
            self._pump.start()
            # re-apply the switches the owner has already flipped
            if not self.gestures_enabled:
                self._send({"cmd": "set_gestures_enabled", "value": False})
            if not self.auto_lock:
                self._send({"cmd": "set_auto_lock", "value": False})
            print("[GESTURE] perception process (P2) started.", flush=True)

    def stop(self) -> None:
        with self._lock:
            self.running = False
            if self._fallback is not None:
                self._fallback.stop()
                return
            self._teardown(graceful=True)

    def _owns_camera(self) -> bool:
        """Liveness probe for `camera_owner.external_owner()`: P2 owns the camera
        only while it is running AND its process is alive."""
        p = self.process
        return bool(self.running and p is not None and p.is_alive())

    def _teardown(self, graceful: bool) -> None:
        from modules import camera_owner, frame_bus
        camera_owner.set_external_owner(None)       # P2 no longer owns the camera
        proc, self.process = self.process, None
        gesture_state["locked"] = False             # its overlay ends with it
        if proc is not None:
            if graceful and proc.is_alive():
                self._send({"cmd": "shutdown"})
                proc.join(self.STOP_JOIN_S)
            if proc.is_alive():
                try:
                    proc.terminate()
                except Exception:  # noqa: BLE001
                    pass
                proc.join(self.STOP_JOIN_S)
            if proc.is_alive():
                try:
                    proc.kill()
                except Exception:  # noqa: BLE001
                    pass
                proc.join(self.STOP_JOIN_S)
        if self._pump_stop is not None:
            self._pump_stop.set()
        pump, self._pump = self._pump, None
        if pump is not None and pump is not threading.current_thread():
            pump.join(timeout=1.0)
        frame_bus.attach_reader(None)
        reader, self._reader = self._reader, None
        if reader is not None:
            try:
                reader.close()
            except Exception:  # noqa: BLE001
                pass
        self._unlink_segment()
        gesture_arbiter.use_local_backend()
        for q in (self._evt_q, self._ctl_q):
            if q is not None:
                try:
                    q.close()
                    q.cancel_join_thread()
                except Exception:  # noqa: BLE001
                    pass
        self._evt_q = self._ctl_q = None

    def _unlink_segment(self) -> None:
        """Reclaim the segment if the child died before it could (best-effort)."""
        try:
            from modules import shm_frame
            shm = shm_frame._open(self.shm_name or shm_frame.DEFAULT_NAME)
        except Exception:  # noqa: BLE001 — already gone
            return
        try:
            shm.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            shm.unlink()
        except Exception:  # noqa: BLE001
            pass

    # ---- event pump -------------------------------------------------------- #

    def _pump_loop(self, q, stop: threading.Event) -> None:
        import queue as _queue
        while not stop.is_set():
            try:
                evt = q.get(timeout=0.2)
            except _queue.Empty:
                continue
            except Exception:  # noqa: BLE001 — queue torn down under us
                break
            try:
                self.handle_event(evt)
            except Exception as e:  # noqa: BLE001 — one bad event must not kill the pump
                print(f"[GESTURE] perception event fault: {e}", flush=True)

    def handle_event(self, evt: dict) -> None:
        """Mirror state, then run the single P1 dispatcher for the event."""
        self._last_event_t = time.monotonic()
        if evt.get("ev") == EV_GESTURE_STATE and evt.get("mirror"):
            p = evt.get("p") or {}
            if p.get("type") == "gesture_state":
                gesture_state.update({k: v for k, v in p.items()
                                  if k not in ("type", "enabled", "auto_lock")})  # P1 owns the switches
        dispatch_perception_event(evt, self.loop)


gesture_daemon = GestureDaemon()


_active = None


def active_daemon():
    """The gesture backend main.py drives: `PerceptionProxy` (P2 process) when
    `jarvis_perception_proc` is on, else the in-thread `gesture_daemon` (default)."""
    global _active
    if _active is None:
        from modules.config import get_settings
        _active = (PerceptionProxy() if get_settings().jarvis_perception_proc
                   else gesture_daemon)
    return _active
