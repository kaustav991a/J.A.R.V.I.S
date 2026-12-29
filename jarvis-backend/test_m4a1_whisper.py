"""M4A.1, fix 5: the local speech recogniser gets the disk to itself, time to warm up, and a second chance.

    venv/Scripts/python.exe test_m4a1_whisper.py

Run 020631 (2026-12-29), a cold boot: Whisper read its 574 MB while the embedder read the
same hard disk, its first run got the 8 s that a clip gets, and that was the end of it. It
would have been started again only once Google had failed, which is when it is needed.
Whisper itself is not started: test_whisper_stt.py's stand-in answers on 127.0.0.1.
"""
import ast
import contextlib
import sys
import threading
import time
import traceback

import test_whisper_stt as w                 # first: it isolates .env and logs/
from modules import whisper_stt as ws

# The stand-in, with a first answer that takes its time.
w.PROGRAM = w.PROGRAM.replace('if asked and how == "hangs"', 'if not asked and how == "cold": time.sleep(1.2)\n        if asked and how == "hangs"')
_checks, _fails = 0, []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}", file=sys.__stdout__)


@contextlib.contextmanager
def desk(how="works", limits=None, **kw):
    """A desk whose server has not been started. The module's numbers are put back at the end."""
    names = ("WARM_UP_S", "AFTER_S")
    saved = {n: getattr(ws, n) for n in names if hasattr(ws, n)}
    with w.Desk(how=how, start=False, **kw) as d:
        for n, v in (limits or {}).items():
            setattr(ws, n, v)
        try:
            yield d
        finally:
            d.server.stop()
            for n in names:
                setattr(ws, n, saved[n]) if n in saved else ws.__dict__.pop(n, None)


def until(what, wait=6.0):
    end = time.monotonic() + wait
    while time.monotonic() < end and not what():
        time.sleep(0.02)
    return bool(what())


def reader(seconds):
    """Somebody else who reads the disk."""
    done = threading.Event()
    th = threading.Thread(target=done.wait, args=(seconds,), daemon=True)
    th.start()
    return th, done


def retries():
    return [t for t in threading.enumerate() if t.name == "stt-whisper-retry"]


def t_the_numbers():
    check(ws.ANSWER_S == 8.0, f"a clip still has 8 s ({ws.ANSWER_S})")
    check(getattr(ws, "WARM_UP_S", None) == 60.0, "the first run has 60 s")
    check(ws.RETRY_S == 300.0, f"a new try after five minutes ({ws.RETRY_S})")


def t_a_cold_first_run():
    with desk("cold", {"ANSWER_S": 0.4, "WARM_UP_S": 10.0}) as d:
        d.server.start()
        d.wait()
        check(d.server.ready() and len(d.commands) == 1, f"the first run takes 1.2 s where a clip may take 0.4: it is ready ({d.log.getvalue()[-120:]!r})")
        check(d.server.transcribe(w.sound(900).get_raw_data()) == w.HEARD, "and hears him")
    with desk("cold", {"WARM_UP_S": 0.3}) as d:
        d.server.start()
        d.wait()
        check(not d.server.ready() and w.children() == [], "a first run that never ends is ended, with its program")
    with desk("hangs", {"ANSWER_S": 0.3, "WARM_UP_S": 10.0}) as d:
        d.server.start()
        d.wait()
        t = time.monotonic()
        check(d.server.transcribe(w.sound(900).get_raw_data()) is None and time.monotonic() - t < 2.0,
              "a clip does not get the long limit")


def t_one_at_a_time_on_the_disk():
    with desk() as d:
        th, done = reader(5)
        t = time.monotonic()
        d.server.start(after=th)
        check(time.monotonic() - t < 0.2, "the start-up does not wait for it")
        time.sleep(0.5)
        check(d.commands == [] and d.guard == [], "while the embedder loads, nothing of Whisper is touched")
        done.set()
        check(until(d.server.ready) and len(d.commands) == 1, "the embedder is there: Whisper starts")
    with desk() as d:
        th, _ = reader(0)
        th.join()
        d.server.start(after=th)
        check(until(d.server.ready), "an embedder that has already ended holds nobody up")
    with desk() as d:
        d.server.start(after=None)
        check(until(d.server.ready), "nor does one that was never started")
    with desk(limits={"AFTER_S": 0.4}) as d:
        th, done = reader(20)
        d.server.start(after=th)
        check(until(d.server.ready) and th.is_alive(), "one that never ends is not waited for for ever")
        done.set()
    with desk() as d:
        th, done = reader(20)
        d.server.start(after=th)
        time.sleep(0.1)
        t = time.monotonic()
        d.server.stop()
        check(time.monotonic() - t < 1.0 and not d.server._thread.is_alive() and d.commands == [], "a shutdown meanwhile: it is not started at all")
        done.set()


def t_it_comes_back_by_itself():
    with desk(limits={"RETRY_S": 0.5}, ram_mb=0) as d:
        d.server.start()
        d.wait()
        check(not d.server.ready() and d.commands == [] and len(retries()) == 1, "no room for it at boot: another try is planned")
        d.ram_mb = 8000
        check(until(d.server.ready) and len(d.commands) == 1, "there is room now: it is there")
        check(d.vosk == 0, "and nobody had to fail first")
        time.sleep(0.7)
        check(len(d.commands) == 1 and retries() == [], "it is there, so it is not tried again")
    with desk("dies", {"RETRY_S": 0.5}) as d:
        d.server.start()
        check(until(lambda: len(d.commands) >= 3, 8.0), f"it fails each time: it is tried each time ({len(d.commands)})")
        d.how = "works"
        check(until(d.server.ready), "until it works")
    with desk(limits={"RETRY_S": 0.6}) as d:
        d.server.start()
        d.wait()
        d.server._process.kill()
        d.server._process.wait(5)
        check(d.server.transcribe(w.sound(900).get_raw_data()) is None and not d.server.ready(), "it dies in the middle of a day")
        check(until(d.server.ready) and len(d.commands) == 2, "and is back without being asked")


def t_no_more_than_that():
    with desk(limits={"RETRY_S": 0.3}, files=False) as d:
        d.server.start()
        d.wait()
        time.sleep(0.5)
        check(d.log.getvalue().count("not in models/whisper") == 1 and retries() == [], "the files are not there: said once, not every five minutes")
    with desk("dies", {"RETRY_S": 0.4}) as d:
        d.server.start()
        d.wait()
        check(until(lambda: len(retries()) == 1, 2.0), "a try is planned")
        d.server.stop()
        n = len(d.commands)
        check(until(lambda: retries() == [], 1.0), "J.A.R.V.I.S. stops: the plan is dropped at once")
        time.sleep(0.6)
        check(len(d.commands) == n and w.children() == [], "nothing starts after that")
        d.server._retry_later() if hasattr(d.server, "_retry_later") else None
        check(retries() == [], "and nothing can be planned any more")
    with desk(limits={"RETRY_S": 0.3}, stt_engine="google") as d:
        th, done = reader(0.1)
        d.server.start(after=th)
        time.sleep(0.5)
        check(d.commands == [] and d.server._thread is None and retries() == [], "Google only: no thread, no plan")


def t_main_wires_it():
    life = next(n for n in ast.parse((w.HERE / "main.py").read_text(encoding="utf-8")).body if getattr(n, "name", "") == "lifespan")
    text = ast.unparse(life)
    check("_embedder_load = action_router.start_background_warm()" in text and "whisper_stt.server.start(after=_embedder_load)" in text,
          "Whisper is told which thread loads the embedder")
    check(0 <= text.find("_embedder_load = None") < text.find("_embedder_load = action_router"), "and a router that cannot be loaded does not stop it")


if __name__ == "__main__":
    for _n, _f in [(n, f) for n, f in list(globals().items()) if n.startswith("t_")]:
        try:
            _f()
        except Exception:  # noqa: BLE001
            check(False, f"{_n} raised")
            traceback.print_exc(file=sys.stdout)
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    sys.exit(1 if _fails else 0)
