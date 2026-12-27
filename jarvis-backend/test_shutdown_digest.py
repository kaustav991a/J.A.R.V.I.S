import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_shutdown_digest.py - when the server stops, the voice loop stops with it.

Run 182333 wrote "No session digest" 483 times on its way out. The shutdown flag makes every
wait for a wake word return at once, and the voice session is closed only after the telegram
and bridge steps, so the loop went round and round in between.

Real: the turn loop, its two doors and the shutdown rule (lifted from main.py), VoiceSession,
wakeword's own shutdown flag. Not real: the microphone, the memory, the model, the server.
No network, no .env, no row in logs/.

Run: venv\\Scripts\\python.exe test_shutdown_digest.py
"""
import ast
import asyncio
import builtins
import contextlib
import io
import sys
import time
import traceback
import types
from unittest.mock import MagicMock

import test_empty_capture as rig        # first: it isolates .env and logs/, and holds the loop

import wakeword  # noqa: E402
from modules import absence_lock, fast_path, turn_timing  # noqa: E402
from modules.voice_loop import VoiceLoopOwnership  # noqa: E402
from modules.voice_session import VoiceSession  # noqa: E402

WINDOW_S = 0.4                          # flag set, session not closed yet (two seconds in the run)
DOORS = ("_runs_voice_loop", "_session_body", "_legacy_socket_voice")
STOP = wakeword.is_shutting_down
_checks = 0
_fails: list[str] = []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")


def _doors():
    tree = ast.parse((rig.HERE / "main.py").read_text(encoding="utf-8"))
    body = [n for n in tree.body if getattr(n, "name", None) in DOORS]
    return compile(ast.Module(body=body, type_ignores=[]), "main.py", "exec")


class Desk:
    """The loop with a microphone that hears nobody, or only his "admin override"."""

    def __init__(self, wakes=0):
        self.digests, self.waits, self.calls, self.frames, self.wakes = 0, 0, 0, [], wakes
        self.ownership = VoiceLoopOwnership()

        async def nothing(*a, **k):
            return None

        def consolidate(user):
            self.digests += 1

        code = _doors()
        names = rig._names(rig.LOOP) | rig._names(code)
        ns = {n: MagicMock(name=n) for n in names if not hasattr(builtins, n)}
        ns.update(
            __builtins__=builtins, asyncio=asyncio, _time_mod=time, _tt=turn_timing, fast_path=fast_path,
            is_shutting_down=STOP, wait_for_jarvis=self.wait_for_jarvis, listen_to_mic=lambda *a, **k: "TIMEOUT",
            _wake_word_for=lambda owner: self.wait_for_wake_word(),
            memory=types.SimpleNamespace(consolidate_working_memory=consolidate, clear_working_memory=lambda: None,
                                         seed_from_last_digest=lambda user: None),
            speaker=types.SimpleNamespace(speak_text=nothing, is_system_speaking=False, stop_audio=lambda *a: None),
            _admin_override_granted=lambda p: (True, "harness"), _smart_briefing=lambda *a: "Good evening, Sir.",
            pop_pending_utterance=lambda: None, overnight_worker=None, interrupt_flag=asyncio.Event(),
            _DESK_PENDING={"cid": None}, _voice_ownership=self.ownership, _session_weather_now=nothing)
        exec(rig.LOOP, ns)
        exec(code, ns)
        self.ns = ns

    # What wakeword.py does: block, and give up at once when the server stops.
    def wait_for_wake_word(self):
        self.waits += 1
        if self.wakes:
            self.wakes -= 1
            return "admin override"
        STOP.wait(5)
        return None

    def wait_for_jarvis(self):
        self.calls += 1
        STOP.wait(5)
        return False

    async def send(self, frame, **kw):
        self.frames.append(frame)

    def session(self):
        return VoiceSession(run_body=self.ns["_session_body"], broadcast=self.send, ownership=self.ownership)


async def until(cond, timeout=4.0):
    end = time.monotonic() + timeout
    while not cond() and time.monotonic() < end:
        await asyncio.sleep(0.01)
    return cond()


async def stopping(desk, ready):
    """Start the session, set the flag, look after the window, close. -> what it had before,
    and whether it was still there for the supervisor when the window ended"""
    s = desk.session()
    task = asyncio.ensure_future(s.run())
    ok = await until(lambda: ready() or task.done(), 8)          # his boot takes a few seconds
    check(ok and not task.done(), "the loop is up and waiting")
    before = types.SimpleNamespace(digests=desk.digests, waits=desk.waits, calls=desk.calls, frames=len(desk.frames))
    STOP.set()
    await asyncio.sleep(WINDOW_S)
    parked = not task.done()
    s._closed.set()
    s._ownership.release(s)
    done, _ = await asyncio.wait({task}, timeout=2)
    check(bool(done) and not task.cancelled() and task.exception() is None, "and it ends without an error")
    return before, parked


async def t_on_standby_it_goes_round_no_more():
    d = Desk()
    before, parked = await stopping(d, lambda: d.waits == 1)
    check(before.digests == 1, f"one digest on the way to standby ({before.digests})")
    check(d.digests == before.digests, f"none after the flag ({d.digests - before.digests} more)")
    check(d.waits == 1, f"and no new wait for a wake word ({d.waits})")
    offline = [f for f in d.frames[before.frames:] if f.get("status") == "offline"]
    check(len(offline) <= 1, f"the HUD is not told 'offline' over and over ({len(offline)})")
    check(parked, "the session itself stays until it is closed: the supervisor restarts what ends early")


async def t_awake_it_goes_round_no_more():
    d = Desk(wakes=1)
    before, _ = await stopping(d, lambda: d.calls == 1)
    check(before.calls == 1, f"he is awake and waits for his name ({before.calls})")
    check(d.calls == 1, f"no new wait for his name ({d.calls})")
    check(d.digests - before.digests <= 1, f"at most one digest at the end ({d.digests - before.digests})")
    check(d.waits == 1, f"and he does not go back to waiting for 'wake up' ({d.waits})")


async def t_a_loop_started_too_late_does_nothing():
    STOP.set()
    d = Desk()
    s = d.session()
    task = asyncio.ensure_future(s.run())
    await asyncio.sleep(0.15)
    check(d.digests == 0 and d.waits == 0, f"no digest and no microphone ({d.digests}, {d.waits})")
    await s.close()
    task.cancel()


async def t_the_old_door_follows_the_same_rule():
    """JARVIS_VOICE_SESSION=0: the loop belongs to one HUD connection."""
    d = Desk()
    owned, gone = [True], asyncio.Event()
    d.ns.update(_owns_voice_loop=lambda ws: owned[0])
    d.ns["_voice_ownership"] = types.SimpleNamespace(wait_for_mic_release=lambda *a, **k: True, claim=lambda ws: True,
                                                     owns=lambda ws: True, release=lambda ws: None)
    d.ns["_claim_voice_loop"] = lambda ws: True

    async def weather():
        return None
    task = asyncio.ensure_future(d.ns["_legacy_socket_voice"](
        MagicMock(name="websocket"), gone, d.send, lambda *a: None, weather))
    check(await until(lambda: d.waits == 1), "the old door's loop is up and waiting")
    had = d.digests
    STOP.set()
    await asyncio.sleep(WINDOW_S)
    owned[0] = False
    gone.set()                          # it stays connected as a viewer until then
    check(d.digests == had and d.waits == 1, f"it stops as well ({d.digests - had} more digests, {d.waits} waits)")
    done, _ = await asyncio.wait({task}, timeout=2)
    check(bool(done) and task.exception() is None, "and it ends without an error")


async def t_without_a_shutdown_nothing_changes():
    """A wait that ends with nothing (a broken microphone) is still tried again."""
    d = Desk()
    d.wait_for_wake_word = lambda: (time.sleep(0.01), setattr(d, "waits", d.waits + 1))[1]
    s = d.session()
    task = asyncio.ensure_future(s.run())
    check(await until(lambda: d.waits >= 3), f"the loop goes on ({d.waits})")
    await s.close()
    await asyncio.wait({task}, timeout=2)
    rule = d.ns["_runs_voice_loop"]
    check(rule(lambda: True) and not rule(lambda: False), "whoever lost the microphone still stops")
    STOP.set()
    check(not rule(lambda: True), "and so does everybody at the end")


if __name__ == "__main__":
    for _name, _fn in [(n, f) for n, f in list(globals().items()) if n.startswith("t_")]:
        STOP.clear()
        try:
            with contextlib.redirect_stdout(io.StringIO()) as _out:
                asyncio.run(asyncio.wait_for(_fn(), 15))
        except BaseException:  # noqa: BLE001 -- a raising test is one failed check
            _checks += 1
            _fails.append(_name)
            print(f"FAIL  {_name} raised")
            traceback.print_exc(file=sys.stdout)
        finally:
            STOP.set()                  # no thread may still wait when Python ends
        for _line in _out.getvalue().splitlines():
            if _line.startswith("FAIL"):
                print(_line)
    STOP.clear()
    check(str(rig._config.get_settings().jarvis_log_dir) == rig._TMP.name, "log rows go to a temp dir, not logs/")
    check(absence_lock.desk_locked() is False, "and no lock was left behind")
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    sys.exit(1 if _fails else 0)
