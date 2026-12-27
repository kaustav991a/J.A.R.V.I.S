"""
lock_overlay.py — J.A.R.V.I.S soft-lock screen (G3), standalone subprocess
==========================================================================

Fullscreen, always-on-top black overlay spanning the whole virtual desktop
(all monitors). Spawned by gesture_daemon when the owner leaves the desk,
terminated when his face comes back. A separate PROCESS (not a thread)
because tkinter refuses to run outside the main thread of the FastAPI app.

Soft lock = deterrent, not Windows security: it swallows casual clicks and
keys by holding fullscreen focus, and the daemon usually powers the monitor
off on top of it. Someone determined can get past it — for real security the
voice command "lock the screen" still calls LockWorkStation.

Exits when: parent kills it (unlock), stdin reaches EOF (parent died), or a
JARVIS_UNLOCK_CODE typed blind + Enter matches (escape hatch if the camera
dies while locked; unset = disabled), or Ctrl+Alt+Shift+U is pressed / Esc is
held 1.5 s (the panic buttons: always on, need no code and no camera, and are
read from the PHYSICAL keyboard state, so they work even when another window
holds keyboard focus).
"""

import os
import sys
import threading
import time
import tkinter as tk

CYAN = "#00ffcc"
BG = "#020507"

# ── OS-global hardware bailout ──────────────────────────────────────────────
# Desk, 2026-11-15. The tk bindings below only fire when THIS window holds
# keyboard focus, and it did not: the terminal that had launched JARVIS kept
# Windows focus behind the overlay, so Ctrl+Alt+Shift+U and the blind-typed
# admin code were typed INTO THE TERMINAL ("ŪŪŪŪ...adminoverride") and never
# reached tk. He had to Alt+F4 the terminal to get his desk back.
#
# A panic key that depends on window focus is not a panic key. GetAsyncKeyState
# reads the PHYSICAL key state globally, whoever has focus, so the polling below
# cannot be starved of input. Two exits, both focus-independent:
#   * Ctrl+Alt+Shift+U together
#   * Esc held ESC_HOLD_S seconds  (a one-finger exit for a hand that is busy)
VK_SHIFT, VK_CONTROL, VK_MENU, VK_ESCAPE, VK_U = 0x10, 0x11, 0x12, 0x1B, 0x55
ESC_HOLD_S = 1.5
POLL_MS = 50


def _is_down(get_state, vk: int) -> bool:
    return bool(get_state(vk) & 0x8000)


class HardwareBailout:
    """Decides, from raw physical key state, whether the owner is bailing out.

    `get_state(vk)` is `GetAsyncKeyState`-shaped: high bit set means down. The
    clock and the state source are injected so the harness needs no Windows.
    `poll()` returns "chord", "esc-hold" or None.
    """

    def __init__(self, get_state, hold_s: float = ESC_HOLD_S, clock=time.monotonic):
        self._get = get_state
        self._hold_s = hold_s
        self._clock = clock
        self._esc_since = None

    def poll(self):
        try:
            if all(_is_down(self._get, vk)
                   for vk in (VK_CONTROL, VK_MENU, VK_SHIFT, VK_U)):
                return "chord"
            if _is_down(self._get, VK_ESCAPE):
                now = self._clock()
                if self._esc_since is None:
                    self._esc_since = now
                elif now - self._esc_since >= self._hold_s:
                    return "esc-hold"
            else:
                self._esc_since = None
        except Exception:
            return None
        return None


def _global_key_state():
    """`GetAsyncKeyState` as a callable, or None off Windows."""
    if sys.platform != "win32":
        return None
    import ctypes

    fn = ctypes.windll.user32.GetAsyncKeyState
    fn.restype = ctypes.c_short
    fn.argtypes = [ctypes.c_int]
    return fn


# ── Exits that survive a hung overlay ───────────────────────────────────────
# Review, 2026-12-19. The bailout poll used to run on the Tk mainloop
# (`root.after(POLL_MS, hw_poll)`), and the parent-death watcher asked that same
# loop to close the window. So the one state in which an exit matters most - the
# overlay itself wedged, fullscreen and topmost - was the one state in which
# neither exit could run. Both now live on their own daemon threads: they ASK
# the window to close, and if it has not closed within a grace period they end
# the process outright. The request is made on a throwaway thread of its own, so
# a deadlocked Tcl call cannot block the watcher either.
BAILOUT_GRACE_S = 0.5
PARENT_GRACE_S = 1.0


def _request_without_waiting(on_trigger) -> None:
    """Run `on_trigger` where it cannot block the caller, swallowing anything."""
    def run():
        try:
            on_trigger()
        except Exception:  # noqa: BLE001 -- e.g. Tcl refusing a cross-thread call
            pass
    threading.Thread(target=run, name="overlay-close-request", daemon=True).start()


def _close_or_exit(on_trigger, hard_exit, stop, grace_s) -> bool:
    """Ask for a clean close; if it has not happened in `grace_s`, hard_exit(0).
    -> True when hard_exit was called."""
    _request_without_waiting(on_trigger)
    stop.wait(grace_s)
    if stop.is_set():
        return False
    hard_exit(0)
    return True


def watch_bailout(bail, on_trigger, hard_exit, stop, poll_s: float = POLL_MS / 1000.0,
                  grace_s: float = BAILOUT_GRACE_S, sleep=time.sleep):
    """Poll the physical keyboard OFF the Tk thread. -> the bailout reason, or None
    once `stop` is set (the window closed by some other exit)."""
    while not stop.is_set():
        why = bail.poll()
        if why:
            print(f"[LOCK OVERLAY] hardware bailout ({why}) - closing.", file=sys.stderr, flush=True)
            _close_or_exit(on_trigger, hard_exit, stop, grace_s)
            return why
        sleep(poll_s)
    return None


def check_typed_unlock(typed, accepted, close, out=None) -> bool:
    """Enter was pressed: close the overlay if the typed tail ends with a code.

    Live desk run, 2026-12-19: the chord and Esc each log a line, the typed
    code logged nothing, so a typed-code exit could only be inferred from the
    next lock opening a fresh overlay (desk-20261219-184402.log:262 -> :350).
    One line now, and never the code: which code matched is not said either.
    -> True when it closed.
    """
    tail = "".join(typed[-64:])
    if not any(c and tail.endswith(c) for c in accepted):
        return False
    print("[LOCK OVERLAY] unlocked via typed code - closing.",
          file=out if out is not None else sys.stderr, flush=True)
    close()
    return True


def read_stdin_to_eof(fd: int = 0) -> None:
    """Block until the parent's pipe reaches EOF, reading the raw descriptor.

    Live desk run, 2026-12-19: every chord and Esc exit printed "Fatal Python
    error: _enter_buffered_busy ... <stdin>" (desk-20261219-171317.log:248,
    :270); a minimal reproduction of it exits 0xC0000005, not 0. The watcher used to sit in
    a read on the buffered `sys.stdin.buffer`, holding its lock; when the
    window closed and the interpreter shut down with that daemon thread still
    inside, shutdown could not take the lock and aborted. `os.read` holds no
    Python-level lock, so shutdown is clean. A closed or unreadable descriptor
    is parent death, as before.
    """
    while True:
        try:
            if not os.read(fd, 4096):
                return
        except (OSError, ValueError):
            return


def watch_parent(read_to_eof, on_trigger, hard_exit, stop, grace_s: float = PARENT_GRACE_S) -> bool:
    """Block until the parent's pipe reaches EOF (the backend died), then close.
    -> True when it had to hard_exit."""
    try:
        read_to_eof()
    except Exception:  # noqa: BLE001 -- an unreadable stdin is treated as EOF, as before
        pass
    if stop.is_set():
        return False
    return _close_or_exit(on_trigger, hard_exit, stop, grace_s)


def grab_foreground(root) -> None:
    """Take Windows keyboard focus for the overlay, so blind-typed keys land HERE.

    `focus_force` only moves focus inside tk; a background process is normally
    refused `SetForegroundWindow` by Windows' foreground lock. Attaching our input
    queue to the current foreground thread for the duration of the call is the
    standard way past it. Best effort: the global bailout above does not depend
    on this succeeding.
    """
    if sys.platform != "win32":
        return
    try:
        import ctypes

        u = ctypes.windll.user32
        child = root.winfo_id()
        hwnd = u.GetParent(child) or child       # tk's toplevel is the parent of winfo_id
        if u.GetForegroundWindow() == hwnd:
            return
        k = ctypes.windll.kernel32
        fg = u.GetForegroundWindow()
        fg_thread = u.GetWindowThreadProcessId(fg, None) if fg else 0
        me = k.GetCurrentThreadId()
        attached = bool(fg_thread and fg_thread != me and u.AttachThreadInput(me, fg_thread, True))
        try:
            u.ShowWindow(hwnd, 5)                # SW_SHOW
            u.BringWindowToTop(hwnd)
            u.SetForegroundWindow(hwnd)
        finally:
            if attached:
                u.AttachThreadInput(me, fg_thread, False)
        root.focus_force()
    except Exception:
        pass


def virtual_screen():
    """(x, y, w, h) of the full multi-monitor virtual desktop."""
    if sys.platform != "win32":
        return 0, 0, 1920, 1080
    import ctypes

    u = ctypes.windll.user32
    return (u.GetSystemMetrics(76), u.GetSystemMetrics(77),
            u.GetSystemMetrics(78), u.GetSystemMetrics(79))


def main() -> int:
    root = tk.Tk()
    x, y, w, h = virtual_screen()
    root.overrideredirect(True)
    root.geometry(f"{w}x{h}+{x}+{y}")
    root.configure(bg=BG)
    root.attributes("-topmost", True)
    try:
        root.configure(cursor="none")
    except Exception:
        pass

    box = tk.Frame(root, bg=BG)
    box.place(relx=0.5, rely=0.5, anchor="center")
    tk.Label(box, text="J.A.R.V.I.S", fg=CYAN, bg=BG,
             font=("Segoe UI", 34, "bold")).pack()
    pulse = tk.Label(box, text="● DESK SECURED — SOFT LOCK", fg=CYAN, bg=BG,
                     font=("Consolas", 13))
    pulse.pack(pady=(14, 4))

    # F-25. This used to be one line naming ONLY the camera — which is the exit
    # that cannot work, because a camera that has stopped recognising anyone is
    # usually why the lock armed. The owner stood in front of this, faced the
    # camera, got nothing, found keys and clicks swallowed, and got out by
    # closing VS Code.
    #
    # The module docstring already knew better ("escape hatch if the camera dies
    # while locked"). That knowledge never reached the person standing here. It
    # does now: every exit that exists is on the screen. The spoken one stood
    # first until 2026-12-27; no lock answers a voice since (absence_lock.py).
    code = os.getenv("JARVIS_UNLOCK_CODE", "")
    # The admin override opens this screen too.
    #
    # 2026-08-30: locked out while away from home, he typed
    # JARVIS_ADMIN_OVERRIDE_CODE at this overlay. Nothing happened - it only ever
    # compared against JARVIS_UNLOCK_CODE, and every other key is swallowed, so
    # there was no feedback either. He powered the machine off at the case.
    #
    # An override that does not work on the one screen you cannot walk away from
    # is not an override. Both codes are accepted here; neither is displayed.
    admin_code = (os.getenv("JARVIS_ADMIN_OVERRIDE_CODE", "") or "").strip()
    accepted = [c for c in (code, admin_code) if c]
    exits = [
        'send "unlock the desk"         — from your phone; voice is off',
        "face the camera                — if it can still see",
    ]
    if accepted:
        exits.append("type the unlock code + Enter   — blind, nothing is shown")
        if admin_code:
            exits.append("...the admin override code works here too")
    else:
        # Said plainly rather than omitted. An exit the owner believes he has and
        # does not is worse than a missing line.
        exits.append("unlock code: NOT SET (JARVIS_UNLOCK_CODE)")
    exits.append("Ctrl+Alt+Shift+U               — panic button, always works")
    exits.append(f"hold Esc for {ESC_HOLD_S:g} seconds       — panic button, one finger")
    tk.Label(box, text="biometric watch active — ways out:",
             fg="#3a7f74", bg=BG, font=("Consolas", 10)).pack(pady=(8, 2))
    for line in exits:
        tk.Label(box, text=line, fg="#3a7f74", bg=BG,
                 font=("Consolas", 10), justify="left").pack(anchor="w")

    # blind-typed escape hatch (camera died while locked)
    typed = []

    def on_key(ev):
        if not accepted:
            return "break"
        if ev.keysym == "Return":
            check_typed_unlock(typed, accepted, root.destroy)
            typed.clear()
        elif len(ev.char) == 1:
            typed.append(ev.char)
        return "break"  # swallow everything

    # Panic button: Ctrl+Alt+Shift+U closes the overlay at once, code or no code.
    # The camera can fail to see him (a dim room is enough) and the unlock code may
    # be unset; a keyboard exit that depends on neither means the soft lock can
    # never cost him the desk. It is a deterrent, not security (see the docstring),
    # so a fixed chord gives nothing away. Bound three ways because Tk reports the
    # letter's case by Caps Lock state, and on_key is the fallback for any layout
    # where the event pattern does not match.
    def panic(_ev=None):
        try:
            root.destroy()
        except Exception:
            pass
        return "break"

    def is_panic(ev) -> bool:
        st = int(getattr(ev, "state", 0) or 0)
        return (str(getattr(ev, "keysym", "")).lower() == "u"
                and bool(st & 0x1) and bool(st & 0x4) and bool(st & 0x20000))

    def on_key_or_panic(ev):
        if is_panic(ev):
            return panic()
        return on_key(ev)

    root.bind("<Key>", on_key_or_panic)
    for seq in ("<Control-Alt-Shift-U>", "<Control-Alt-Shift-u>"):
        root.bind(seq, panic)
    root.bind("<Button>", lambda e: "break")

    tick = {"on": True}

    # The focus-independent bailout (see the comment at the top of the file). Its
    # watcher runs on its own thread, so a wedged mainloop cannot silence it.
    bail = HardwareBailout(_global_key_state() or (lambda _vk: 0))
    stop = threading.Event()

    def request_close():
        root.after(0, root.destroy)

    def heartbeat():
        # reassert topmost+focus and pulse the dot
        try:
            root.lift()
            root.attributes("-topmost", True)
            root.focus_force()
        except Exception:
            pass
        grab_foreground(root)
        tick["on"] = not tick["on"]
        pulse.configure(fg=CYAN if tick["on"] else "#0a4d44")
        root.after(600, heartbeat)

    threading.Thread(target=watch_bailout, args=(bail, request_close, os._exit, stop),
                     name="overlay-bailout", daemon=True).start()
    threading.Thread(target=watch_parent,          # EOF when the parent process dies
                     args=(read_stdin_to_eof, request_close, os._exit, stop),
                     name="overlay-parent-watch", daemon=True).start()
    root.after(100, heartbeat)
    root.update()                  # the window must exist before it can be foregrounded
    grab_foreground(root)
    root.focus_force()
    try:
        root.mainloop()
    finally:
        stop.set()                 # closed cleanly: the watchers must not hard-exit
    return 0


if __name__ == "__main__":
    sys.exit(main())
