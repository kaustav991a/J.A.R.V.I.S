"""sc_latency.py -- how long ScreenContextDaemon takes to notice a focus change.

Run against a LIVE backend:  venv\\Scripts\\python.exe tools\\sc_latency.py [--flips 3]

It opens its own small window (title PROBE_TITLE), forces the foreground to it
and back to whatever was focused before, and times each real foreground change
to the `screen.context` frame on /ws. The probe window is closed at the end.

It steals keyboard focus for about a second per flip. Window titles are never
printed -- only the exe name and the title's length.
"""
from __future__ import annotations

import argparse
import asyncio
import ctypes
import json
import subprocess
import sys
import time

import websockets

PROBE_TITLE = "JARVIS-PREGATE-PROBE"
ORIGIN = "http://localhost:5173"          # an origin modules/local_origin.py accepts
LIMIT_MS = 2000.0

_WINDOW_SRC = (
    "import tkinter as tk; r = tk.Tk(); r.title(%r); r.geometry('320x80+60+60'); "
    "tk.Label(r, text='JARVIS pre-gate probe - closes by itself').pack(expand=True); "
    "r.mainloop()" % PROBE_TITLE
)


def _user32():
    u = ctypes.windll.user32
    u.GetForegroundWindow.restype = ctypes.c_void_p
    u.FindWindowW.restype = ctypes.c_void_p
    return u


def _force_foreground(u, hwnd: int) -> None:
    """A background process may not take the foreground; attaching to the
    foreground thread's input queue is the documented way round that."""
    fg = u.GetForegroundWindow()
    t_fg = u.GetWindowThreadProcessId(ctypes.c_void_p(fg), None)
    t_me = ctypes.windll.kernel32.GetCurrentThreadId()
    u.AttachThreadInput(t_me, t_fg, True)
    try:
        if u.IsIconic(ctypes.c_void_p(hwnd)):
            u.ShowWindow(ctypes.c_void_p(hwnd), 9)          # SW_RESTORE
        u.BringWindowToTop(ctypes.c_void_p(hwnd))
        u.SetForegroundWindow(ctypes.c_void_p(hwnd))
    finally:
        u.AttachThreadInput(t_me, t_fg, False)


async def measure(ws_url: str = "ws://127.0.0.1:8000/ws", flips: int = 3) -> dict:
    """-> {"samples": [{to_exe, title_len, ms} | {error}], "max_ms", "PASS"}."""
    if sys.platform != "win32":
        return {"samples": [], "max_ms": None, "PASS": False, "error": "Windows only"}
    u = _user32()
    samples: list[dict] = []
    proc = subprocess.Popen([sys.executable, "-c", _WINDOW_SRC])
    try:
        probe = None
        end = time.perf_counter() + 10
        while time.perf_counter() < end and not probe:
            probe = u.FindWindowW(None, PROBE_TITLE)
            await asyncio.sleep(0.05)
        if not probe:
            return {"samples": [], "max_ms": None, "PASS": False,
                    "error": "probe window never appeared"}
        await asyncio.sleep(1.5)            # let the daemon settle on whatever is focused
        async with websockets.connect(ws_url, origin=ORIGIN, max_size=None) as ws:
            await ws.recv()                 # sys.hello
            q: asyncio.Queue = asyncio.Queue()

            async def reader() -> None:
                try:
                    async for raw in ws:
                        try:
                            f = json.loads(raw)
                        except Exception:  # noqa: BLE001
                            continue
                        if f.get("ev") == "screen.context":
                            await q.put((time.perf_counter(), f.get("p") or {}))
                except Exception:  # noqa: BLE001
                    pass

            task = asyncio.create_task(reader())
            home = u.GetForegroundWindow()
            if home == probe:               # the probe opened focused: nothing to flip back to
                home = None
            for _ in range(max(1, flips)):
                for dest, label in ((probe, "probe"), (home, "previous")):
                    if not dest:
                        continue
                    while not q.empty():
                        q.get_nowait()
                    _force_foreground(u, dest)
                    t0 = None
                    end = time.perf_counter() + 3
                    while time.perf_counter() < end:
                        if u.GetForegroundWindow() == dest:
                            t0 = time.perf_counter()
                            break
                        await asyncio.sleep(0.002)
                    if t0 is None:
                        samples.append({"to": label, "error": "Windows refused the focus change"})
                        continue
                    try:
                        t1, p = await asyncio.wait_for(q.get(), 5)
                        samples.append({"to": label, "to_exe": p.get("exe"),
                                        "title_len": len(str(p.get("title", ""))),
                                        "ms": round((t1 - t0) * 1000, 1)})
                    except asyncio.TimeoutError:
                        samples.append({"to": label, "error": "no screen.context within 5 s"})
                    await asyncio.sleep(1.0)
            task.cancel()
    finally:
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass
    ms = [s["ms"] for s in samples if "ms" in s]
    return {"samples": samples, "max_ms": max(ms) if ms else None,
            "PASS": bool(ms) and len(ms) == len(samples) and max(ms) < LIMIT_MS}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--ws", default="ws://127.0.0.1:8000/ws")
    ap.add_argument("--flips", type=int, default=3)
    a = ap.parse_args()
    out = asyncio.run(measure(a.ws, a.flips))
    print(json.dumps(out, indent=1))
    return 0 if out["PASS"] else 1


if __name__ == "__main__":
    sys.exit(main())
