import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_absence_lock.py - he left the desk, so the desk takes no commands until he is back.

WP-4.8 run 170819, 2026-12-25. "I notice you've stepped away, sir. Securing the interface
until your return." Nothing was secured: the HUD changed one label, every typed and spoken
command still ran, and "hey jarvis" at the locked desk was answered "Yes, sir?".

What must hold:
  * While the lock is up, no voice and no typed command runs, at any door of the desk, and
    no microphone sound is sent to be transcribed.
  * A known face lifts the backend's lock AND the HUD's. So does his unlock code, typed,
    with the camera seeing nobody, and the desk does not lock again a minute later.
  * Neither can be left without a way back in: JARVIS_NEVER_LOCK or no configured code
    means no lock, and then he does not say that he locked anything.
  * His phone is not affected.
  * A refused voice gets no answer. Run 222558: "hey jarvis" from off camera made him say
    "The desk is locked, Sir" to an empty room, twice. The refusal is a log line and a notice
    on the lock screen, at every site that refuses, and there is no chime either.

Real: the monitor, the lock, main.py's routes and voice loop (lifted from the source), the
brain's doors, and the HUD's own frame handler and store under Node. Not real: the camera,
the microphone, the clock and the model. No network, no .env, no row in logs/.
"""
import ast
import asyncio
import builtins
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import threading
import traceback
import types
from unittest.mock import MagicMock

import test_empty_capture as rig        # first: it isolates .env and logs/, and runs the voice loop

rig.__builtins__ = builtins             # an imported module has a dict there, and the rig looks names up
os.environ.pop("JARVIS_NEVER_LOCK", None)
CODE = "a test code 4711"
os.environ["JARVIS_UNLOCK_CODE"] = CODE

from fastapi import FastAPI, Request  # noqa: E402
from fastapi.responses import JSONResponse  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from pydantic import BaseModel  # noqa: E402

import background_monitor as bm  # noqa: E402
import brain  # noqa: E402
from modules import fast_path, ws_commands  # noqa: E402
from modules.contracts import Ev, Source, VoiceState, make_event  # noqa: E402

try:
    from modules import absence_lock
except ImportError:                     # before the fix there is no lock to look at
    absence_lock = None

FRONTEND = rig.HERE.parent / "jarvis-frontend"
MAIN = ast.parse((rig.HERE / "main.py").read_text(encoding="utf-8"))
SHOWN = getattr(absence_lock, "SHOWN", "(there is no lock)")
REFUSED = getattr(absence_lock, "REFUSED_FRAME", {"message": "(there is no such frame)"})
_checks = 0
_fails: list[str] = []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}", file=sys.__stdout__)


def up():
    return absence_lock is not None and absence_lock.LOCK.up


class Desk:
    """The real monitor over a faked camera. `frames` is what the HUD is sent."""

    def __init__(self):
        self.frames, self.said, self.log, self.now = [], [], io.StringIO(), 1000.0

    def __enter__(self):
        if absence_lock is not None:
            absence_lock.LOCK.disarm("test")
        self._saved = dict(bm.shared_optical_cache)
        bm.shared_optical_cache.update(camera_active=True, user_absent=False, intruder_detected=False,
                                       last_known_user="KAUSTAV", people_in_view={"KAUSTAV"})

        async def broadcast(frame):
            self.frames.append(dict(frame))

        async def speak(text):
            self.said.append(text)

        self.agent = bm.ProactiveAgent(
            broadcast, speak, lambda: True, clock=lambda: self.now,
            settings_fn=lambda: types.SimpleNamespace(jarvis_greet_after_s=600.0, jarvis_greet_cooldown_s=0.0),
            queue_results_fn=lambda: [], top_process_fn=lambda k: None, owner_at_desk_fn=lambda: False,
            desk_locked_fn=lambda: False)

        async def say(text, **kw):
            self.said.append(text)

        self.agent._say = say                         # the Orchestrator has its own harness
        self.agent.last_ambient_time = self.agent.last_calendar_check = 4e9
        self.agent.last_health_alert_time = self.agent.last_late_night_nudge = 4e9
        self.agent.last_email_digest = 4e9
        return self

    def __exit__(self, *exc):
        bm.shared_optical_cache.clear()
        bm.shared_optical_cache.update(self._saved)
        if absence_lock is not None:
            absence_lock.LOCK.disarm("test")

    def poll(self):
        with contextlib.redirect_stdout(self.log):
            asyncio.run(self.agent._check_cycle())

    def leaves(self):
        bm.shared_optical_cache.update(people_in_view=set(), user_absent=True)
        self.poll()
        return self

    def seen(self, who):
        """The camera names somebody, and the presence event says so."""
        bm.shared_optical_cache.update(people_in_view={who}, user_absent=False)
        with contextlib.redirect_stdout(self.log):
            asyncio.run(self.agent._on_presence(make_event(
                Ev.VISION_PRESENCE, Source.VISION,
                {"event": "arrived", "identity": who, "people": 1, "away_s": 60.0})))


@contextlib.contextmanager
def environ(**kw):
    saved = {k: os.environ.get(k) for k in kw}
    for k, v in kw.items():
        os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
    try:
        yield
    finally:
        for k, v in saved.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)


# ── the desk's HTTP doors, lifted out of main.py ────────────────────────────

class Reached(Exception):
    """The command got past the lock."""


def doors(desk):
    """main.py's own routes on a bare app. Anything behind the lock raises Reached."""
    def past(*a, **k):
        raise Reached

    names = {"_refused_while_locked", "UnlockRequest", "unlock_with_code", "agent_confirm_endpoint",
             "TaskRequest", "create_task", "AutopilotRequest", "start_autopilot",
             "BackdoorRequest", "backdoor_command"}
    sys.modules["modules.agent_worker"] = types.SimpleNamespace(launch_autopilot=past)   # the real one goes online
    app = FastAPI()
    ns = dict(app=app, BaseModel=BaseModel, Request=Request, JSONResponse=JSONResponse, asyncio=asyncio,
              proactive_agent=desk.agent, SYSTEM_ONLINE=True, active_user="KAUSTAV",
              _last_command_time=None, task_queue=types.SimpleNamespace(enqueue=past),
              backdoor_gate=types.SimpleNamespace(decide=past, flag_enabled=lambda: False, ENV_FLAG="X"))
    body = [n for n in MAIN.body if getattr(n, "name", None) in names]
    exec(compile(ast.Module(body=body, type_ignores=[]), "main.py", "exec"), ns)
    return TestClient(app, base_url="http://127.0.0.1:8000")


def post(client, desk, path, **body):
    """-> (HTTP status, answer), or ("RAN", {}) when the command got past the lock."""
    try:
        with contextlib.redirect_stdout(desk.log):
            r = client.post(path, json=body)
        return r.status_code, r.json()
    except Reached:
        return "RAN", {}


def t_he_leaves_and_the_desk_is_locked():
    with Desk() as d:
        d.leaves()
        check(up(), "the absence arms a real lock in the backend")
        check([f.get("status") for f in d.frames] == ["security_locked"] and d.frames[0].get("absence_lock") is True
              and "unlock" not in d.frames[0], f"the HUD is told, by a frame that names the lock ({d.frames})")
        check(d.said == ["I notice you've stepped away, sir. Securing the interface until your return."],
              f"he says so ({d.said})")
        d.poll()
        check(len(d.frames) == 1 and len(d.said) == 1, "once")


def t_typed_commands_are_refused():
    with Desk() as d:
        c = doors(d)
        check(post(c, d, "/api/backdoor", command="open notepad")[0] == "RAN", "at the desk, a typed command runs")
        d.leaves()
        for path, body in (("/api/backdoor", {"command": "open notepad"}), ("/api/backdoor", {"command": "unlock"}),
                           ("/api/backdoor", {"command": "this is mousumi"}), ("/api/tasks", {"title": "clean up"}),
                           ("/api/autopilot", {"file_key": "k"}),
                           ("/api/agent/confirm", {"confirmation_id": "c1", "approved": True})):
            status, answer = post(c, d, path, **body)
            check(status == 423 and answer.get("reason") == "absence_locked", f"locked: {path} {body} ({status}, {answer})")
        check("mousumi" not in d.log.getvalue() and "notepad" not in d.log.getvalue(),
              "what was typed at the locked desk is not logged")
        status, answer = post(c, d, "/api/agent/confirm", confirmation_id="c1", approved=False)
        check(status == 200, f"denying an agent step is always possible ({status}, {answer})")
        d.seen("KAUSTAV")
        check(post(c, d, "/api/backdoor", command="open notepad")[0] == "RAN", "he is back: typed commands run again")


def t_the_code_unlocks_without_a_face():
    with Desk() as d:
        c = doors(d)
        d.leaves()
        check(post(c, d, "/api/unlock", code="")[0] == 403 and up(), "an empty code is refused")
        status, answer = post(c, d, "/api/unlock", code="wrong")
        check(status == 403 and answer.get("reason") == "wrong_code" and up(), f"so is a wrong one ({status}, {answer})")
        status, answer = post(c, d, "/api/unlock", code=CODE)
        check(status == 200 and answer.get("ok") and not up(), f"his code lifts the lock ({status}, {answer})")
        check(d.frames[-1].get("unlock") is True and d.frames[-1].get("status") == "online",
              f"...and the HUD's ({d.frames[-1]})")
        check(post(c, d, "/api/backdoor", command="open notepad")[0] == "RAN", "commands run")
        n = len(d.frames)
        for _ in range(3):
            d.poll()
        check(not up() and len(d.frames) == n, "the camera still sees nobody: the desk does not lock again on him")
        bm.shared_optical_cache.update(people_in_view={"KAUSTAV"}, user_absent=False)
        d.poll()
        check(not any("Unlocking" in s for s in d.said), f"the camera finds him: nothing is unlocked twice ({d.said})")
        d.leaves()
        check(up(), "...and the next absence locks as usual")
        status, _ = post(c, d, "/api/backdoor", command=CODE)
        check(status == 200 and not up(), "the code on the plain command line works too")
        check(CODE not in d.log.getvalue(), "the code is in no log line")


def t_codes_cannot_be_guessed_at_speed():
    with Desk() as d:
        c = doors(d)
        d.leaves()
        got = [post(c, d, "/api/unlock", code=f"guess {i}")[0] for i in range(5)]
        check(got == [403] * 4 + [429], f"the fifth wrong code in a minute starts a wait ({got})")
        status, answer = post(c, d, "/api/unlock", code=CODE)
        check(status == 429 and 0 < answer.get("retry_s", 0) <= 60 and up(), f"even the right one waits ({status}, {answer})")
        check(post(c, d, "/api/backdoor", command=CODE)[0] == 423 and up(), "the command line is no way around it")
        d.seen("KAUSTAV")
        check(not up(), "his face does not have to wait")
    if absence_lock is None:
        check(False, "there is a lock to rate-limit")
        return
    now = [0.0]
    lock = absence_lock.AbsenceLock(clock=lambda: now[0], code_fn=lambda: "x", never_fn=lambda: False)
    for _ in range(5):
        lock.check_code("y")
    held = lock.check_code("x")
    now[0] = 60.0
    check(not held and lock.check_code("x"), "after the minute the right code works")


def t_another_page_cannot_try_codes():
    with Desk() as d:
        c = doors(d)
        d.leaves()
        with contextlib.redirect_stdout(d.log):
            r = c.post("/api/unlock", json={"code": CODE}, headers={"Origin": "http://evil.example"})
        check(r.status_code == 403 and up(), f"a web page cannot post the code ({r.status_code})")


def t_who_can_lift_it():
    with Desk() as d:
        d.leaves().seen("stranger")
        d.poll()
        check(up() and len(d.frames) == 1, f"a stranger's face lifts nothing ({d.frames[1:]})")
        d.seen("KAUSTAV")
        check(absence_lock is not None and not up(), "his face does")
        check(d.frames[-1].get("unlock") is True, "...on the HUD too")
        check(d.said[-1].endswith("Unlocking the interface now."), f"...and he says so ({d.said[-1]!r})")


def t_no_lock_without_a_way_back_in():
    for env, why in (({"JARVIS_NEVER_LOCK": "1"}, "JARVIS_NEVER_LOCK"), ({"JARVIS_UNLOCK_CODE": None}, "no unlock code")):
        with environ(**env), Desk() as d:
            d.leaves()
            check(not up() and d.frames == [], f"{why}: nothing locks, and the HUD is not told it did ({d.frames})")
            check(d.said == ["I notice you've stepped away, sir."], f"{why}: he claims no securing ({d.said})")
            check("NOT armed" in d.log.getvalue(), f"{why}: the reason is logged")
            d.seen("KAUSTAV")
            check(d.said[1:] == ["Welcome back, sir."], f"{why}: and no unlocking ({d.said[1:]})")


# ── the voice door ──────────────────────────────────────────────────────────

ASK = (rig.SPEECH, "hide the chat")
DONE = "Transcript hidden, Sir."


def talk(script, **over):
    """The real voice loop. -> (what he said after the login, captures transcribed)"""
    with rig.desk() as ear:
        return asyncio.run(rig.conversation(ear, script, **over)), len(ear.audio)


def refusals(frames):
    """How often the HUD was told that a voice was refused, and nothing it could read out."""
    check(not any(f.get("status") == "speaking" for f in frames), f"no frame says he is speaking ({frames[-3:]})")
    return sum(f == REFUSED for f in frames)


def t_voice_is_refused():
    with Desk() as d:
        said, heard = talk([ASK, (rig.SILENCE, ""), "wake", ASK])
        check(said == [DONE, "Yes, sir?", DONE], f"at the desk, both turns land ({said})")
        d.leaves()
        frames = []
        said, heard = talk(["wake", "wake", ASK], frames=frames)
        check(said == [] and heard == 0,
              f"locked: not a word, and nothing is recorded ({said}, {heard} sent to be transcribed)")
        check(refusals(frames) == 3, f"each call is a notice on the HUD ({refusals(frames)} of 3)")
        check(REFUSED.get("absence_lock") is True and REFUSED.get("refused") is True and "FACE" in SHOWN,
              f"the notice keeps the lock and names the way in ({REFUSED})")
        d.seen("KAUSTAV")
        said, _ = talk([ASK])
        check(said == [DONE], f"he is back: voice works again ({said})")


def t_a_lock_that_comes_up_mid_sentence_holds():
    with Desk() as d:
        real = rig.recorder.listen_to_mic

        def listen(cb=None, **kw):
            d.leaves()
            return real(cb, **kw)

        rig.recorder.listen_to_mic = listen
        frames = []
        try:
            said, _ = talk([ASK], frames=frames)
        finally:
            rig.recorder.listen_to_mic = real
        check(said == [] and refusals(frames) == 1,
              f"the turn already being heard is refused as well, in silence ({said}, {refusals(frames)} notices)")


def t_a_lock_that_comes_up_while_he_thinks_is_silent():
    """The loop let the turn in, and then the brain refused it: streamed, and in one piece."""
    for streamed in (True, False):
        with Desk() as d:
            async def stream_turn(*a, **k):
                await asyncio.to_thread(d.leaves)
                return {"mode": "refused"} if streamed else {"mode": "fallback"}

            frames = []
            ran = []

            def whole(text, user):
                ran.append(text)
                return SHOWN
            said, _ = talk([(rig.SPEECH, "what is the capital of france")], frames=frames,
                           _stream_voice_turn=stream_turn, process_command=whole, speculator=None,
                           action_parser=__import__("modules.action_parser", fromlist=["x"]),
                           _is_simple_goodbye=lambda *a: False, _looks_complex=lambda *a: False)
            check(said == [] and refusals(frames) == 1 and bool(ran) is not streamed,
                  f"{'streamed' if streamed else 'one piece'}: silence and one notice ({said}, {refusals(frames)}, {ran})")


def t_the_full_duplex_microphone_is_refused_in_silence():
    """main.py's own _voice_reply and _fd_on_final, lifted out of the boot code."""
    found = {n.name: n for n in ast.walk(MAIN) if getattr(n, "name", "") in ("_voice_reply", "_fd_on_final")}
    said, frames, ran, log = [], [], [], io.StringIO()

    async def speak_text(text, **kw):
        said.append(text)

    async def to_hud(frame):
        frames.append(frame)

    async def run_remote_command(text, channel):
        ran.append(text)

    async def go():
        ns = {"speaker": types.SimpleNamespace(speak_text=speak_text), "send_ui_update": to_hud, "asyncio": asyncio,
              "fast_path": fast_path,
              "run_remote_command": run_remote_command, "_voice_channel": None, "_fd_loop": asyncio.get_running_loop()}
        exec(compile(ast.Module(body=[found["_voice_reply"], found["_fd_on_final"]], type_ignores=[]), "main.py", "exec"), ns)
        with contextlib.redirect_stdout(log):
            await asyncio.to_thread(ns["_fd_on_final"], "open notepad")
            await asyncio.sleep(0.05)
            await ns["_voice_reply"](SHOWN)              # the brain refused what the microphone let in
            await ns["_voice_reply"]("Notepad is open, Sir.")

    with Desk() as d:
        d.leaves()
        asyncio.run(go())
        check(said == ["Notepad is open, Sir."] and ran == [], f"refused twice, not a word of it ({said}, {ran})")
        check(refusals(frames) == 2, f"two notices on the HUD ({frames})")
        check("[LOCK] full-duplex command refused" in log.getvalue(), "and a line in the log")


def t_the_chime_is_silent_too():
    import wakeword
    from modules import sfx_manager
    saved, played = (wakeword._kws_wait, sfx_manager.play_sfx), []
    wakeword._kws_wait = lambda *a, **k: ("hit", "hey jarvis")
    sfx_manager.play_sfx = played.append
    try:
        with Desk() as d, contextlib.redirect_stdout(d.log):
            check(wakeword.wait_for_jarvis() is True and played == ["wake"], f"at the desk his name chimes ({played})")
            d.leaves()
            check(wakeword.wait_for_jarvis() is True and played == ["wake"], f"at a locked desk it does not ({played})")
    finally:
        wakeword._kws_wait, sfx_manager.play_sfx = saved


class Refused(BaseException):
    """The login turned somebody away and went back to the start. Not an Exception: the loop
    would catch it and scan again, for ever."""


def t_the_login_scan_unlocks_only_for_a_face():
    def camera(who):
        scans = []

        def scan(*a):
            scans.append(who)
            if len(scans) > 1:
                raise Refused
            return who
        return types.SimpleNamespace(scan_for_faces=scan)

    for who, opens in (("KAUSTAV", True), ("UNKNOWN", False)):
        with Desk() as d:
            d.leaves()
            with contextlib.suppress(Refused):
                talk([], vision=camera(who), proactive_agent=d.agent, listen_to_mic=lambda cb=None, **kw: "",
                     _admin_override_granted=lambda p: (False, ""))
            check(up() is not opens and absence_lock is not None,
                  f"login scan says {who}: lock {'lifted' if opens else 'kept'}")
            check((d.frames[-1].get("unlock") is True) is opens, f"...and the HUD agrees ({d.frames[-1]})")


# ── the brain, for a door nobody thought of ─────────────────────────────────

def t_the_brain_refuses_too():
    class Model(Exception):
        pass

    def no_model(*a, **k):
        raise Model

    names = ("universal_llm_call", "classify_intent", "memory", "memory_manager")
    saved = {n: getattr(brain, n) for n in names}
    mem = MagicMock()
    mem.get_working_memory.return_value = []
    brain.universal_llm_call = brain.classify_intent = no_model
    brain.memory, brain.memory_manager = mem, MagicMock()

    def stream(text, **kw):
        try:
            return list(brain.process_command_stream(text, "KAUSTAV", cancel=threading.Event(), **kw))
        except Model:
            return ["MODEL"]

    def whole(text):
        try:
            return brain.process_command(text, "KAUSTAV")
        except Model:
            return "MODEL"

    try:
        with Desk() as d, contextlib.redirect_stdout(d.log):
            check(any(e[0] == "action" for e in stream("mute")), "at the desk, 'mute' is an action")
            d.leaves()
            mem.reset_mock()
            for text in ("mute", "unlock the desk", "what is on my screen"):
                got = stream(text)
                check(got == [("refused", SHOWN), ("final", "")], f"locked, streamed: {text!r} ({got})")
            for text in ("mute", "this is mousumi"):
                got = whole(text)
                check(got == SHOWN, f"locked, whole: {text!r} ({got!r})")
            check(not mem.add_to_working_memory.called, "nothing is remembered of it")
            got = stream("mute", persist=False)
            check(got == [("final", "")], f"a speculative run says nothing at all ({got})")
            if absence_lock is not None:
                ran = []

                async def phone():
                    absence_lock.mark_phone_turn()
                    ran.append(await asyncio.to_thread(stream, "mute"))

                asyncio.run(phone())
                check(any(e[0] == "action" for e in ran[0]), f"the same words from his phone run ({ran})")
                check(stream("mute")[0][0] == "refused", "...and the desk stays locked after it")
    finally:
        for n, v in saved.items():
            setattr(brain, n, v)


def t_only_the_phone_goes_around_the_lock():
    node = next(n for n in MAIN.body if getattr(n, "name", None) == "run_remote_command")
    seen = {}

    class Channel:
        user = "KAUSTAV"

        def __init__(self, kind):
            self.kind = kind

        def __getattr__(self, name):                  # the first thing it asks for after that
            seen[self.kind] = absence_lock.refuses() if absence_lock is not None else None
            raise Reached

    with Desk() as d:
        d.leaves()
        for kind in ("telegram", "bridge", "voice"):
            ns = {n: MagicMock(name=n) for n in rig._names(compile(ast.Module(body=[node], type_ignores=[]), "m", "exec"))
                  if not hasattr(__builtins__, n)}
            exec(compile(ast.Module(body=[node], type_ignores=[]), "main.py", "exec"), ns)
            try:
                asyncio.run(ns["run_remote_command"]("open notepad", Channel(kind)))
            except Reached:
                pass
        check(seen == {"telegram": False, "bridge": False, "voice": True},
              f"refused: the desk's own full-duplex microphone, not the phone ({seen})")
    src = ast.unparse(MAIN)
    final = src[src.index("def _fd_on_final"):][:700]
    check("desk_locked()" in final and final.index("desk_locked()") < final.index("run_remote_command("),
          "and that microphone is asked before its command is dispatched")


def t_he_does_not_claim_the_desk_is_open():
    from action_engine import ActionEngine
    me = types.SimpleNamespace(_clear_soft_lock=lambda t="": "Desk unlocked, Sir.")
    with Desk() as d:
        d.leaves()
        said = ActionEngine._unlock_desk(me, "") if absence_lock is not None else "Desk unlocked, Sir."
        check(up() and "Desk unlocked" not in said and "still takes no commands" in said,
              f"'unlock' from the phone clears the overlay, and says what is still locked ({said!r})")


# ── the HUD, its real handler and its real store ────────────────────────────

SCRIPT = """
import { readFileSync } from "node:fs";
import { dispatchEvent, getSnapshot, resetHudStore } from "./src/hudStore.js";
// App.jsx's own frame handler. Every setter it calls is recorded; the two refs it reads
// follow their state, as its effects make them.
const src = readFileSync("src/App.jsx", "utf8");
const at = src.indexOf("const legacyOnMessage = (event) => {");
const body = src.slice(at, src.indexOf("const legacyOnClose", at));
const out = {};
for (const [name, steps] of Object.entries(JSON.parse(readFileSync(0, "utf8")))) {
  resetHudStore();
  const ui = { hasWokenUp: false, status: "offline" };
  const refs = { hasWokenUpRef: { current: false }, isLockdownRef: { current: false },
                 proactiveLockRef: { current: false } };
  const scope = new Proxy({ dispatchEvent, getSnapshot, TASK_EVENTS: [], ...refs }, {
    has: (t, k) => typeof k === "string" && (k in t || !(k in globalThis)),
    get: (t, k) => {
      if (k === Symbol.unscopables) return undefined;
      if (k in t) return t[k];
      if (!String(k).startsWith("set")) throw new ReferenceError(String(k));
      return (v) => {
        const key = k[3].toLowerCase() + k.slice(4);
        ui[key] = typeof v === "function" ? null : v;
        if (key === "hasWokenUp") refs.hasWokenUpRef.current = v;
        if (key === "isLockdown") refs.isLockdownRef.current = v;
      };
    },
  });
  const handler = new Function("scope", "with (scope) { " + body + "; return legacyOnMessage; }")(scope);
  out[name] = steps.map((f) => {
    if (f.ev) dispatchEvent(f);
    else handler({ data: JSON.stringify(f) });
    return [getSnapshot().absenceLock === true, ui.hasWokenUp, ui.status, getSnapshot().lockRefused === true];
  });
}
console.log(JSON.stringify(out));
process.exit(0);                                    // the store's own timers may still run
"""


def t_the_hud_locks_and_opens_with_the_backend():
    with Desk() as d:
        c = doors(d)
        d.leaves()
        hello_locked = ws_commands.build_hello(lambda: None)
        d.seen("KAUSTAV")
        hello_open = ws_commands.build_hello(lambda: None)
        lock, unlock = d.frames[0], d.frames[-1]
        d.leaves()
        post(c, d, "/api/unlock", code=CODE)
        by_code = d.frames[-1]
    awake = {"status": "online", "message": "SYSTEM ONLINE // STANDBY"}
    label = {"status": "security_locked", "message": "OPTICAL SENSORS ENGAGED"}
    gone = {"ev": "hud.local.disconnected"}
    runs = {"face": [awake, lock, unlock], "code": [awake, lock, by_code],
            "called": [awake, lock, REFUSED, awake, unlock], "session": [awake, lock, awake, unlock],
            "asleep": [lock, unlock], "login": [awake, label, awake],
            "reload": [hello_locked, awake, unlock], "restart": [awake, lock, gone, hello_open]}
    node = shutil.which("node")
    check(node is not None, "node is on PATH (the HUD is built with it)")
    if node is None:
        return
    p = subprocess.run([node, "--input-type=module", "-e", SCRIPT], cwd=FRONTEND, input=json.dumps(runs),
                       capture_output=True, text=True, encoding="utf-8", timeout=60)
    check(p.returncode == 0, f"the HUD's handler ran ({p.stderr[-400:]})")
    got = json.loads(p.stdout) if p.returncode == 0 else {k: [[None] * 4] * 5 for k in runs}
    for name, why in (("face", "his face opens the HUD again, awake"), ("code", "so does his code")):
        check([s[0] for s in got[name]] == [False, True, False] and got[name][-1] == [False, True, "online", False],
              f"{why} ({got[name]})")
    check(got["called"][2][0] is True and got["called"][3][0] is True, f"a refused voice does not lift it ({got['called']})")
    check([s[3] for s in got["called"]] == [False, False, True, True, False],
          f"...the lock screen says that it was refused ({got['called']})")
    check(got["called"][-1][:3] == [False, True, "online"], f"...and the HUD still wakes after it ({got['called']})")
    check([s[0] for s in got["session"]] == [False, True, True, False], f"nor does an ordinary status ({got['session']})")
    check([s[0] for s in got["asleep"]] == [True, False], f"a HUD that was asleep locks too ({got['asleep']})")
    check([s[0] for s in got["login"]] == [False] * 3, f"the login's own screen is not this lock ({got['login']})")
    check([s[0] for s in got["reload"]] == [True, True, False], f"a page reload is no way out ({got['reload']})")
    check([s[0] for s in got["restart"]] == [False, True, True, False],
          f"a lost backend keeps it, a restarted one drops it ({got['restart']})")


def t_the_hud_shows_only_the_code_while_locked():
    app = (FRONTEND / "src" / "App.jsx").read_text(encoding="utf-8")
    render = app[app.index("showSystemLog ="):]
    veiled = [part.split("</LockVeil>")[0] for part in render.split("<LockVeil locked={absenceLocked}>")[1:]]
    for tag in ("<DataOverlay", "hud-tab-track", "<ChatPanel", "<TaskHud", "<AgentTrace", "<AlertToasts",
                "<MicIndicator", "hud-command-terminal__input", "<NotepadWidget", "<EmailWidget"):
        check(sum(tag in v for v in veiled) == 1, f"{tag} is behind the lock")
    check("<AbsenceLock" in render and not any("<AbsenceLock" in v for v in veiled), "the lock screen itself is not")
    check(not any("<FaceAuthOverlay" in v for v in veiled), "nor is the face scan that can open it")
    screen = FRONTEND / "src" / "components" / "AbsenceLock.jsx"
    text = screen.read_text(encoding="utf-8") if screen.exists() else ""
    check('type="password"' in text and "/api/unlock" in text, "the code is typed unseen, and goes to /api/unlock")
    check("s.lockRefused" in text and "Voice command refused." in text, "a refused voice is told so there")
    check("inert={locked}" in text, "what is behind it cannot be reached with Tab either")


if __name__ == "__main__":
    for _name, _fn in [(n, f) for n, f in list(globals().items()) if n.startswith("t_")]:
        try:
            _fn()
        except BaseException:  # noqa: BLE001 -- a raising test is one failed check
            _checks += 1
            _fails.append(_name)
            print(f"FAIL  {_name} raised")
            traceback.print_exc()
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    raise SystemExit(1 if _fails else 0)
