import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_desk_lock_gate.py - a locked desk answers no voice, whichever lock it is.

Run 171716: he typed "lock the screen", said "hey jarvis", and heard "Yes, sir?". The gate
asked one lock of three. Here each lock is put up in turn (the one he asks for, the gesture
camera's, the absence lock) and every way in for a voice is tried: his name, "wake up", a
capture that is already open, a follow-up window, the full-duplex microphone, the chime.

Real: the three locks' own flags, main.py's voice loop and full-duplex door (lifted from the
source), the recorder's capture, the gesture daemon's lock. Not real: the overlay process,
the microphone, the model, the camera. No network, no .env, no row in logs/.

Run: venv\\Scripts\\python.exe test_desk_lock_gate.py
"""
import ast
import asyncio
import contextlib
import io
import sys
import traceback
import types
from unittest.mock import MagicMock

import test_empty_capture as rig        # first: it isolates .env and logs/, and runs the voice loop
import test_farewell_guard as guard

with contextlib.redirect_stdout(io.StringIO()):          # it prints a code
    import gesture_daemon  # noqa: E402
import wakeword  # noqa: E402
from modules import absence_lock, event_bus, sfx_manager, soft_lock  # noqa: E402
from modules.contracts import Ev, Priority  # noqa: E402

ASK = "what is the capital of france"
LOCKS = ("lock the screen", "gesture lock", "absence lock")
SOFT = LOCKS[:2]
_checks = 0
_fails: list[str] = []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}", file=sys.__stdout__)


class Overlay:
    """The lock screen's process. `code` is what it ended with."""
    code = None

    def poll(self):
        return self.code

    def terminate(self):
        self.code = 1


class Desk:
    """Puts a lock up or down, and collects the notices on the bus."""

    def __init__(self, which):
        self.which, self.toasts = which, []

    def set(self, up):
        if self.which == "lock the screen":
            soft_lock._proc = Overlay() if up else None
        elif self.which == "gesture lock":
            gesture_daemon.gesture_state["locked"] = up
        elif up:
            absence_lock.LOCK._up = True
        else:
            absence_lock.LOCK.disarm("test")

    def __enter__(self):
        self.real = event_bus.get_bus
        event_bus.get_bus = lambda: types.SimpleNamespace(publish=self.toasts.append)
        return self

    def __exit__(self, *exc):
        event_bus.get_bus = self.real
        self.set(False)

    def notices(self, frames):
        """How often the HUD was told, in the way that belongs to this lock."""
        shown = sum(f == absence_lock.REFUSED_FRAME for f in frames)
        if self.which == "absence lock":
            return shown if not self.toasts else -1
        return len(self.toasts) if not shown else -1


# ── every way in ─────────────────────────────────────────────────────────────

def t_an_open_desk_answers():
    for which in LOCKS:
        with Desk(which) as d:
            r = guard.talk([ASK, (rig.SILENCE, ""), "wake", ASK])
            check(r.asked == [ASK, ASK] and "Yes, sir?" in r.said, f"{which}, not locked: he answers ({r.said})")
            check(d.toasts == [], f"{which}: and there is no notice")


def t_a_lock_he_typed_and_then_his_name():
    """The run itself: a turn, the lock, "hey jarvis", a command."""
    for which in LOCKS:
        with Desk(which) as d:
            r = guard.talk([ASK, "wake", "wake", "open the terminal"], on_turn=lambda t: d.set(True))
            check(r.asked == [ASK], f"{which}: only the turn from before the lock ran ({r.asked})")
            check(r.said == [], f"{which}: no 'Yes, sir?' ({r.said})")
            check(len(r.captures) == 1, f"{which}: nothing is recorded or transcribed ({len(r.captures)})")
            check(d.notices(r.frames) == 2, f"{which}: a notice for each call, of its own kind "
                                            f"({d.notices(r.frames)}: {len(d.toasts)} on the bus)")


def t_the_notice_is_silent_and_does_not_raise_the_wrong_screen():
    with Desk("lock the screen") as d:
        d.set(True)
        sent = []

        async def send(frame):
            sent.append(frame)

        show = getattr(absence_lock, "show_refusal", None)
        check(show is not None, "there is a notice")
        if show is None:
            return
        asyncio.run(show(send))
        check(sent == [], "the absence lock's screen stays down: only that lock takes it away")
        evt = d.toasts[0]
        body = evt.payload if hasattr(evt, "payload") else evt.p
        body = body if isinstance(body, dict) else body.model_dump()
        check(evt.type == Ev.SYS_ALERT and evt.priority == Priority.AMBIENT, "a toast nobody reads out")
        check(body["speak"] is False and "refused" in body["message"].lower(), f"...and it says what happened ({body})")
        check(evt.corr == "desk-locked", "one at a time")
        event_bus.get_bus = lambda: None
        asyncio.run(show(send))
        check(sent == [], "without a bus: no notice, no error")


def t_wake_up():
    """The boot: "wake up" behind the overlay. The absence lock lets it through, because
    the face scan that follows is the way out of that lock."""
    for which in SOFT:
        with Desk(which) as d:
            d.set(True)
            notices = []
            real = getattr(absence_lock, "show_refusal", None)

            async def show(send):
                notices.append(1)
                await real(send)
                if len(notices) == 2:
                    d.set(False)

            if real is not None:
                absence_lock.show_refusal = show
            try:
                r = guard.talk([ASK])
            finally:
                if real is not None:
                    absence_lock.show_refusal = real
            check(len(notices) == 2 and r.asked == [ASK],
                  f"{which}: refused twice, let in once it is open ({len(notices)}, {r.asked})")


def t_a_capture_that_is_open():
    for which in LOCKS:
        with Desk(which) as d:
            real = rig.recorder.listen_to_mic

            def listen(cb=None, **kw):
                d.set(True)
                return real(cb, **kw)

            rig.recorder.listen_to_mic = listen
            try:
                r = guard.talk([ASK])
            finally:
                rig.recorder.listen_to_mic = real
            check(r.asked == [] and r.said == [], f"{which}, up while he speaks: dropped ({r.asked}, {r.said})")
            check(d.notices(r.frames) == 1, f"{which}: with one notice ({d.notices(r.frames)})")


def t_an_open_question_is_dropped():
    """Nobody at a locked desk may confirm an action that was asked for before."""
    for which in LOCKS:
        with Desk(which) as d:
            gov, pending = MagicMock(name="governance"), {"cid": None}
            gov.get_pending_id.return_value = None

            def turn(text):
                pending["cid"] = "c1"
                d.set(True)

            r = guard.talk([ASK, "confirm"], on_turn=turn, governance_manager=gov, _DESK_PENDING=pending)
            check(r.asked == [ASK] and r.said == [] and len(r.captures) == 1, f"{which}: 'confirm' is not heard ({r.asked}, {r.said})")
            check(pending["cid"] is None and [c.args for c in gov.cancel_pending.call_args_list] == [("c1",)],
                  f"{which}: and the question is closed ({pending}, {gov.cancel_pending.call_args_list})")


def t_the_full_duplex_microphone():
    tree = ast.parse((rig.HERE / "main.py").read_text(encoding="utf-8"))
    parts = [n for n in ast.walk(tree) if getattr(n, "name", None) in ("_voice_reply", "_fd_on_final")]
    check(len(parts) == 2, "both halves of the door are found")
    code = compile(ast.Module(body=parts, type_ignores=[]), "main.py", "exec")
    for which in LOCKS:
        with Desk(which) as d:
            said, ran, frames, tasks = [], [], [], []

            async def send(frame):
                frames.append(frame)

            async def speak(text):
                said.append(text)

            async def remote(text, channel):
                ran.append(text)

            async def door():
                loop = asyncio.get_running_loop()
                ns = {"asyncio": types.SimpleNamespace(
                          run_coroutine_threadsafe=lambda c, l: tasks.append(loop.create_task(c))),
                      "send_ui_update": send, "speaker": types.SimpleNamespace(speak_text=speak),
                      "fast_path": types.SimpleNamespace(note_reply=lambda t: None, farewell_echo=lambda t: False),
                      "run_remote_command": remote, "_voice_channel": None, "_fd_loop": loop}
                exec(code, ns)
                for up in (False, True):
                    d.set(up)
                    ns["_fd_on_final"](ASK)
                    await asyncio.gather(*tasks)

            with contextlib.redirect_stdout(io.StringIO()):
                asyncio.run(door())
            check(ran == [ASK] and said == [], f"{which}: heard once, when it was open ({ran}, {said})")
            check(d.notices(frames) == 1, f"{which}: one notice ({d.notices(frames)})")


def t_the_chime():
    for which in LOCKS:
        with Desk(which) as d:
            played, real = [], sfx_manager.play_sfx
            sfx_manager.play_sfx = lambda name, *a, **k: played.append(name)
            try:
                wakeword._chime_when_called()
                open_desk, played[:] = list(played), []
                d.set(True)
                wakeword._chime_when_called()
            finally:
                sfx_manager.play_sfx = real
            check(open_desk == ["wake"] and played == [], f"{which}: no sound for his name ({open_desk}, {played})")


# ── a flag that outlives its screen would mute him for good ──────────────────

def t_a_closed_overlay_ends_the_gesture_lock():
    with contextlib.redirect_stdout(io.StringIO()):          # it prints a code
        d = gesture_daemon.GestureDaemon()
    sent = []
    d._ui = lambda frame, **k: sent.append(frame)
    real, gesture_daemon._monitor_power = gesture_daemon._monitor_power, lambda off: None
    left = getattr(d, "_overlay_left", lambda: False)
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            d._overlay, d._locked, gesture_daemon.gesture_state["locked"] = Overlay(), True, True
            check(left() is False and d._locked, "the lock screen is there: locked")
            d._overlay.code = 0
            check(left() is True and not d._locked and not gesture_daemon.gesture_state["locked"],
                  "he typed the code: the lock is over, and he is heard again")
            check(sent and sent[-1]["status"] == "online", f"...and the HUD knows ({sent})")
            check(left() is False, "once")
            d._overlay, d._locked, gesture_daemon.gesture_state["locked"] = Overlay(), True, True
            d.stop()
            check(not gesture_daemon.gesture_state["locked"], "a daemon that stops takes its lock along")
            gesture_daemon.gesture_state["locked"] = True
            proxy = gesture_daemon.PerceptionProxy.__new__(gesture_daemon.PerceptionProxy)
            proxy.process = proxy._pump_stop = proxy._pump = proxy._reader = proxy._evt_q = proxy._ctl_q = None
            proxy._unlink_segment = lambda: None
            proxy._teardown(graceful=False)
            check(not gesture_daemon.gesture_state["locked"], "so does a camera process that died: its screen is gone")
    finally:
        gesture_daemon._monitor_power = real
        gesture_daemon.gesture_state["locked"] = False


def t_typed_commands_and_the_phone_are_as_before():
    with Desk("lock the screen") as d:
        d.set(True)
        check(absence_lock.refuses() is False, "behind his own lock, typed and phone commands still work")


if __name__ == "__main__":
    for _name, _fn in [(n, f) for n, f in list(globals().items()) if n.startswith("t_")]:
        try:
            _fn()
        except BaseException:  # noqa: BLE001 -- a raising test is one failed check
            _checks += 1
            _fails.append(_name)
            print(f"FAIL  {_name} raised", file=sys.__stdout__)
            traceback.print_exc(file=sys.__stdout__)
    check(str(rig._config.get_settings().jarvis_log_dir) == rig._TMP.name, "log rows go to a temp dir, not logs/")
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    sys.exit(1 if _fails else 0)
