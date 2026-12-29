"""M4B: what an action did is not told behind a lock, and Whisper leaves the embedder the disk.

    venv/Scripts/python.exe test_m4b_boot.py

Run A of 2026-12-29 (desk-20261229-152246.log), a cold boot: the embedder needed 374 s, Whisper
stopped waiting after 240 and read 574 MB from the same hard disk. main.py is not imported, its
route is lifted out of it. Whisper is test_whisper_stt.py's stand-in on 127.0.0.1.
"""
import ast
import asyncio
import contextlib
import io
import json
import os
import sys
import threading
import time
import traceback
import types

import test_whisper_stt as w                 # first: it isolates .env and logs/

os.environ["JARVIS_TASKS_DB"] = os.path.join(os.environ["JARVIS_LOG_DIR"], "jarvis_tasks.db")
from modules import absence_lock, config, soft_lock  # noqa: E402
from modules import whisper_stt as ws  # noqa: E402

# The stand-in, with a first answer that takes its time.
w.PROGRAM = w.PROGRAM.replace('if asked and how == "hangs"', 'if not asked and how == "cold": time.sleep(1.2)\n        if asked and how == "hangs"')
MAIN = ast.parse((w.HERE / "main.py").read_text(encoding="utf-8"))
_checks, _fails = 0, []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
    print(f"{'PASS' if cond else 'FAIL'}  {label}", file=sys.__stdout__, flush=True)


# ── GET /api/actions/runtime ────────────────────────────────────────────────
class Engine:
    asked = 0

    def get_runtime_telemetry(self):
        Engine.asked += 1
        return {"state": "EXECUTING", "trace_id": "t-77", "recent_traces": [
            {"action_type": "gmail_send", "target": "bank@example.invalid", "result": "sent: dear bank"}]}


def t_the_runtime_behind_a_lock():
    import gesture_daemon
    from fastapi import FastAPI
    from fastapi.responses import JSONResponse
    from fastapi.testclient import TestClient
    app = FastAPI()
    body = [n for n in MAIN.body if getattr(n, "name", None) == "actions_runtime"]
    exec(compile(ast.Module(body=body, type_ignores=[]), "main.py", "exec"),
         {"app": app, "asyncio": asyncio, "engine": Engine(), "JSONResponse": JSONResponse})

    def soft(up):
        soft_lock._proc = types.SimpleNamespace(poll=lambda: None) if up else None

    def gesture(up):
        gesture_daemon.gesture_state["locked"] = up

    def absence(up):
        if up:
            absence_lock.LOCK._up = True
        else:
            absence_lock.LOCK.disarm("test")
    with TestClient(app, base_url="http://127.0.0.1") as http:
        r = http.get("/api/actions/runtime")
        check(r.status_code == 200 and r.json()["state"] == "EXECUTING" and "dear bank" in r.text, "an open desk tells what it does")
        for lock, name in ((soft, "lock the screen"), (gesture, "the gesture lock"), (absence, "the absence lock")):
            before = Engine.asked
            with contextlib.redirect_stdout(io.StringIO()):
                lock(True)
                try:
                    r = http.get("/api/actions/runtime")
                finally:
                    lock(False)
            check(r.status_code == 423, f"{name}: HTTP 423 ({r.status_code})")
            check(r.json().get("recent_traces") == [] and r.json().get("locked") is True and r.json().get("trace_id") is None, f"{name}: the list is empty ({r.text})")
            check(not any(s in r.text for s in ("gmail", "bank", "sent", "t-77", "EXECUTING")), f"{name}: no action, no target, no result, no state")
            check(Engine.asked == before, f"{name}: the engine is not even asked")
        check(http.get("/api/actions/runtime").status_code == 200, "open again, it is back")


# ── one big library at a time ───────────────────────────────────────────────
def t_in_turns():
    try:
        from modules import boot_disk
    except ImportError:
        return check(False, "three big libraries are read from one disk at the same time")
    now, most, order = [], [], []

    def read(name, seconds, fault=False):
        with contextlib.suppress(OSError), boot_disk.turn(name) as alone:
            now.append(name)
            most.append(len(now))
            order.append((name, alone))
            time.sleep(seconds)
            now.remove(name)
            if fault:
                raise OSError("no such library")
    ths = [threading.Thread(target=read, args=(n, 0.15, n == "a"), daemon=True) for n in "abc"]
    [th.start() for th in ths]
    [th.join(5) for th in ths]
    check(max(most) == 1 and len(order) == 3 and all(alone for _, alone in order), f"three at once are read one by one, one that is not there included ({order})")
    real, boot_disk.WAIT_S = boot_disk.WAIT_S, 0.3
    try:
        ths = [threading.Thread(target=read, args=("hangs", 1.5), daemon=True), threading.Thread(target=read, args=("next", 0.0), daemon=True)]
        ths[0].start()
        time.sleep(0.05)
        t = time.monotonic()
        ths[1].start()
        ths[1].join(5)
        check(order[-1] == ("next", False) and time.monotonic() - t < 1.0, "one that hangs does not keep the next from being read")
        ths[0].join(5)
        with boot_disk.turn("after") as alone:
            check(alone, "and gives the disk back")
    finally:
        boot_disk.WAIT_S = real
    check(60 <= real <= 300, f"three minutes at most ({real})")


def holding(name):
    """Somebody who reads the disk until he is told to stop."""
    from modules import boot_disk
    has, done = threading.Event(), threading.Event()

    def run():
        with boot_disk.turn(name):
            has.set()
            done.wait(30)
    th = threading.Thread(target=run, daemon=True)
    th.start()
    has.wait(5)
    return th, done


def free():
    """Is the disk nobody's?"""
    from modules import boot_disk
    seen = []

    def ask():
        with boot_disk.turn("test", 0.0) as alone:
            seen.append(alone)
    th = threading.Thread(target=ask)
    th.start()
    th.join(5)
    return seen == [True]


def t_who_came_first():
    from modules import boot_disk
    order, ths = [], []
    _, done = holding("first")

    def read(name):
        with boot_disk.turn(name):
            order.append(name)
    for name in "abcdef":
        ths.append(threading.Thread(target=read, args=(name,), daemon=True))
        ths[-1].start()
        time.sleep(0.05)
    done.set()
    [th.join(5) for th in ths]
    check(order == list("abcdef"), f"turns go to who asked first ({order})")
    with boot_disk.turn("outer"):
        with boot_disk.turn("inner") as alone:
            check(alone, "one thing within another is still the same turn")
        check(not free(), "and that turn goes on after it")
    check(free(), "until it is over")


def t_who_takes_a_turn():
    for name, library in (("modules/action_router.py", "chromadb"), ("ambient_vision.py", "ultralytics"), ("gesture_daemon.py", "mediapipe")):
        tree = ast.parse((w.HERE / name).read_text(encoding="utf-8"))

        def reads(node):
            return {id(n) for n in ast.walk(node) if isinstance(n, (ast.Import, ast.ImportFrom))
                    and any(str(m).split(".")[0] == library for m in [getattr(n, "module", None), *(a.name for a in n.names)])}
        inside = set().union(*(reads(n) for n in ast.walk(tree) if isinstance(n, ast.With) and "boot_disk.turn(" in ast.unparse(n.items[0])))
        check(reads(tree) and reads(tree) == inside, f"{name} reads {library} in its turn, and nowhere else")


# ── Whisper after the embedder ──────────────────────────────────────────────
@contextlib.contextmanager
def desk(**kw):
    """A desk with a clock that can be put forward."""
    ahead = [0.0]
    clock = types.SimpleNamespace(monotonic=lambda: time.monotonic() + ahead[0], sleep=time.sleep, time=time.time)
    real, ws.time = ws.time, clock
    try:
        with w.Desk(start=False, **kw) as d:
            d.ahead = ahead
            try:
                yield d
            finally:
                d.server.stop()
    finally:
        ws.time = real


def until(what, wait=6.0):
    end = time.monotonic() + wait
    while time.monotonic() < end and not what():
        time.sleep(0.02)
    return bool(what())


def loading(seconds=30.0):
    """The embedder, for as long as it takes."""
    done = threading.Event()
    th = threading.Thread(target=done.wait, args=(seconds,), daemon=True)
    th.start()
    return th, done


def t_it_waits_for_a_cold_disk():
    with desk() as d:
        th, done = loading()
        d.server.start(after=th)
        time.sleep(0.3)
        for seconds in (241, 374, 598):
            d.ahead[0] = seconds
            time.sleep(0.5)
            check(d.commands == [] and d.guard == [], f"{seconds} s and the embedder still loads: nothing of Whisper is touched")
        t = time.monotonic()
        done.set()
        check(until(lambda: d.commands) and time.monotonic() - t < 1.5, f"the embedder is done: it starts at once ({time.monotonic() - t:.2f} s)")
        check(until(d.server.ready), "and is there")
    with desk() as d:
        th, done = loading()
        d.server.start(after=th)
        time.sleep(0.3)
        d.ahead[0] = 601
        check(until(d.server.ready) and th.is_alive(), "an embedder that hangs is waited for ten minutes and not for ever")
        done.set()
    with desk() as d:
        th, _ = loading(0)
        th.join()
        t = time.monotonic()
        d.server.start(after=th)
        check(until(lambda: d.commands) and time.monotonic() - t < 1.5, f"a warm boot: no wait at all ({time.monotonic() - t:.2f} s)")
    with desk() as d:
        th, done = loading()
        d.server.start(after=th)
        d.ahead[0] = 400
        time.sleep(0.3)
        t = time.monotonic()
        d.server.stop()
        check(time.monotonic() - t < 1.0 and not d.server._thread.is_alive() and d.commands == [], "a shutdown meanwhile is not held up")
        done.set()


def began(d):
    """What the log says when Whisper starts."""
    return next((x for x in d.log.getvalue().splitlines() if "whisper starts" in x), "")


def t_whisper_takes_a_turn():
    """The first boot with turns, desk-20261229-182203.log: Whisper was not in them, started
    together with the hand control, and had not answered after 90 s."""
    from modules import boot_disk
    for name in ("hand control", "room camera"):
        with desk() as d:
            _, done = holding(name)
            embedder, _ = loading(0)
            d.server.start(after=embedder)
            time.sleep(0.7)
            check(d.commands == [] and d.guard == [], f"the embedder is done and {name} reads: nothing of Whisper is touched")
            t = time.monotonic()
            done.set()
            check(until(lambda: d.commands) and time.monotonic() - t < 1.5, f"{name} is done: it starts at once ({time.monotonic() - t:.2f} s)")
            check(until(d.server.ready) and "alone=True" in began(d), "with the disk to itself, and the log says so")
    with desk(how="cold") as d:
        d.server.start(after=loading(0)[0])
        until(lambda: d.commands)
        held = []
        while not d.server.ready() and len(held) < 200:
            held.append(not free())
            time.sleep(0.03)
        check(len(held) > 10 and all(held[:-1]), f"nobody else reads until its first run is over ({sum(held)} of {len(held)})")
        check(until(free, 2), "then the next one may")
    with desk() as d:
        hand, seen = holding("hand control"), []

        def camera():
            with boot_disk.turn("room camera") as alone:
                seen.append((alone, len(d.commands)))
                time.sleep(0.3)
                seen.append(len(d.commands))
        th = threading.Thread(target=camera, daemon=True)
        th.start()
        time.sleep(0.1)
        d.server.start(after=loading(0)[0])
        time.sleep(0.3)
        hand[1].set()
        check(until(d.server.ready) and seen == [(True, 0), 0], f"a camera that waited before it goes before it ({seen})")


def t_whisper_is_not_kept_for_ever():
    from modules import boot_disk
    real, boot_disk.WAIT_S = boot_disk.WAIT_S, 0.6
    try:
        with desk() as d:
            _, done = holding("one that hangs")
            t = time.monotonic()
            d.server.start(after=loading(0)[0])
            check(until(d.server.ready) and time.monotonic() - t > 0.5 and "alone=False" in began(d), "a reader that hangs is waited for that long, and then no more")
            done.set()
    finally:
        boot_disk.WAIT_S = real
    with desk() as d:
        embedder, done = holding("embedder")
        d.server.start(after=embedder)
        time.sleep(0.3)
        d.ahead[0] = 601
        check(until(d.server.ready) and "still loading" in began(d), "an embedder that hangs in its turn is not waited for twice")
        done.set()
    with desk() as d:
        _, done = holding("hand control")
        d.server.start(after=loading(0)[0])
        time.sleep(0.3)
        t = time.monotonic()
        d.server.stop()
        check(time.monotonic() - t < 1.0 and not d.server._thread.is_alive() and d.commands == d.guard == [], "a shutdown while it waits is not held up, and starts nothing")
        done.set()
        check(until(free, 2), "nor does it keep its place")
    with desk(how="dies") as d:
        d.server.start(after=loading(0)[0])
        d.wait()
        timers = [x for x in threading.enumerate() if x.name == "stt-whisper-retry"]
        check(len(timers) == 1 and timers[0].interval == 300 and until(free, 2), "a start that fails gives the disk back, and is tried again after 300 s")
    check(ws.WARM_UP_S == 60 and ws.ANSWER_S == 8 and ws.RETRY_S == 300, "60 s for the first run, 8 s for a clip, 300 s until the next try")
    check(ws.START_S + ws.WARM_UP_S < boot_disk.WAIT_S, "a camera waits longer than Whisper can take")


def t_the_setting():
    name = "JARVIS_WHISPER_AFTER_EMBEDDER_S"
    for value, want in ((None, 600), ("900", 900), ("0", 0), ("-5", 0), ("99999", 3600), ("ten minutes", 600), ("", 600)):
        with desk(**({} if value is None else {"whisper_after_embedder_s": value})):
            got = getattr(config.get_settings(), "jarvis_whisper_after_embedder_s", None)
            check(got == want, f"{name}={value!r} is {want} ({got})")
    with desk(whisper_after_embedder_s="0") as d:
        th, done = loading()
        d.server.start(after=th)
        check(until(d.server.ready) and th.is_alive(), "0: it does not wait")
        done.set()


if __name__ == "__main__":
    for _n, _f in [(n, f) for n, f in list(globals().items()) if n.startswith("t_")]:
        try:
            _f()
        except Exception:  # noqa: BLE001
            check(False, f"{_n} raised")
            traceback.print_exc(file=sys.__stdout__)
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    sys.exit(1 if _fails else 0)
