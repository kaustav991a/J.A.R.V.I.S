import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_m4a_voice_tasks.py - "approve", "deny" and "cancel" by voice, and a long job goes to the queue (M4A).

WHY THIS EXISTS
---------------
The worker told him "say 'approve task 3fa9c2d1'". The voice loop had no ear for it: only the
keyboard and the phone did, and nobody can say that id anyway. A spoken autopilot request held
the turn until the build was over, ten minutes with a microphone that did not listen. And the
build that he started from the HUD ended with the speaker being called directly: at night, in a
call, or in an empty room.

main.py's own voice loop, typed door, phone door and autopilot route are lifted from the source.
The queue (a temp file), the worker, the governance rules and the Orchestrator are real. The
microphone, the speech recognition, the model and the engine are not. No network, no .env, no
row in logs/.

Run: venv\\Scripts\\python.exe test_m4a_voice_tasks.py
"""
import ast
import asyncio
import contextlib
import json
import os
import sys
import tempfile
import time
import traceback
import types

import test_absence_gate as gate            # first: it isolates .env and logs/
import test_farewell_guard as guard
import test_m2b_desk_sync as sync

from modules import absence_lock, attention, event_bus, task_queue as q, worker_loop  # noqa: E402
from modules.contracts import Ev  # noqa: E402
from modules.session_manager import COMMAND_LOCK  # noqa: E402

try:
    from modules import task_control as tc
except ImportError:                          # 87aaff5
    tc = types.SimpleNamespace(ACK="On it, Sir. I'll update you shortly.", BUSY="?", NOT_HIS="I'm afraid I cannot perform "
                               "that action without direct authorization from Sir.", VoiceTasks=None, wants=lambda t: None)

MAIN = ast.parse((sync.rig.HERE / "main.py").read_text(encoding="utf-8"))
_TMP = tempfile.TemporaryDirectory(prefix="jarvis-m4av-", ignore_cleanup_errors=True)
LOOK = {"action_type": "web_search", "target": "x"}
TELL = {"action_type": "message_partner", "target": "mousumi|I am late"}
BUILD = {"action_type": "run_autopilot", "target": "aBcD123"}
_checks = 0
_fails: list[str] = []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}", file=sys.__stdout__)


def answers():
    """main.py's own reader of a yes or a no, with its word lists."""
    names = {"_read_confirmation_answer", "_confirm_tokens", "_jarvis_command_words", "_APPROVAL_WORDS", "_DENIAL_WORDS",
             "_CONFIRM_APOSTROPHES"}
    body = [n for n in MAIN.body if getattr(n, "name", None) in names
            or any(getattr(t, "id", None) in names for t in getattr(n, "targets", [getattr(n, "target", None)]))]
    ns = {"re": __import__("re")}
    exec(compile(ast.Module(body=body, type_ignores=[]), "main.py", "exec"), ns)
    return ns["_read_confirmation_answer"]


ANSWER = answers()


@contextlib.contextmanager
def queue(*tasks):
    """The real queue with `tasks` in it: (title, status, actions). Yields their ids by title."""
    path, q._DB_PATH = q._DB_PATH, os.path.join(_TMP.name, f"v{time.monotonic_ns()}.db")
    if tc.VoiceTasks:
        tc.VOICE = tc.VoiceTasks()
    with contextlib.redirect_stdout(sync.io.StringIO()):
        q.init_db()
        ids = {}
        for title, status, actions in tasks:
            ids[title] = tid = q.enqueue(title, actions)
            with contextlib.closing(q._connect()) as c:
                c.execute("UPDATE tasks SET status = ? WHERE id = ?", (status, tid))
                c.commit()
    try:
        yield ids
    finally:
        q._DB_PATH = path


def state(tid):
    with contextlib.closing(q._connect()) as c:
        r = dict(c.execute("SELECT * FROM tasks WHERE id = ?", (tid,)).fetchone())
    return r["status"], r["approved"]


def say(*script, plans=None, engine=None, user="KAUSTAV", lock_at=None, guest=False, busy_engine=False, **over):
    """What he says, one turn after the other, through the real voice loop."""
    ran, plans = [], plans or {}

    async def execute(payload, *a, **kw):
        ran.append((payload["action_type"], bool(kw.get("governance_bypass"))))
        return {"result": engine(payload) if engine else "Done, Sir.", "success": True}

    async def stream(text, who, send, **kw):
        if text in plans:
            return {"mode": "action", "raw": json.dumps({"actions": plans[text]})}
        return {"mode": "spoken", "text": f"About {text}, Sir."}

    eng = guard.MagicMock(name="engine")
    eng._pending_notepad_decision = eng._pending_save_decision = None
    eng.execute_with_retry = execute
    asked, real_guest, real_locked = [], attention.guest_in_view, absence_lock.desk_locked
    attention.guest_in_view = lambda owner: guest
    turns = [0]

    def listen(cb=None, _real=sync.rig.recorder.listen_to_mic, **kw):
        turns[0] += 1
        got = _real(cb, **kw)
        if lock_at == turns[0]:
            absence_lock.desk_locked = lambda: True
        return got

    real_listen, sync.rig.recorder.listen_to_mic = sync.rig.recorder.listen_to_mic, listen
    real_bus, event_bus.get_bus = event_bus.get_bus, lambda: None
    frames = []

    async def stream_noted(text, who, send, **kw):
        asked.append(text)
        return await stream(text, who, send, **kw)

    ns = dict(task_queue=q, _read_confirmation_answer=ANSWER, _DESK_PENDING={"cid": None}, governance_manager=worker_loop.governance_manager,
              overnight_worker=types.SimpleNamespace(is_running=True, report_pending=_none), _QUEUE_STATUS_PHRASES=(),
              SILENT_PIPELINE_ACTIONS=set(), _sanitize_for_speech=lambda a, r: r, _ORCHESTRATOR=None)
    ns.update(over)
    try:
        with sync.rig.desk() as ear:
            async def go():
                if busy_engine:
                    await COMMAND_LOCK.acquire()
                try:
                    return await sync.rig.conversation(
                        ear, [(sync.rig.SPEECH, s) for s in script], frames=frames, user=user,
                        fast_path=guard.fast_path, _stream_voice_turn=stream_noted, engine=eng, absence_lock=absence_lock,
                        extract_and_store_memory=lambda *a: None, action_parser=guard.action_parser,
                        reasoning_guard=guard.reasoning_guard, speculator=None, DATA_ACTIONS={"web_search"},
                        _decision_words=(), _jarvis_command_words=(), _normalize_os_control_batch=lambda acts, text: acts,
                        _actions_include_satellite=lambda acts: False, _is_ghost_command=lambda *a: False,
                        answer_or_admission=lambda p: p or "?", _stream_synthesize_speak=_none, **ns)
                finally:
                    if busy_engine:
                        COMMAND_LOCK.release()
            said = asyncio.run(go())
    finally:
        sync.rig.recorder.listen_to_mic = real_listen
        event_bus.get_bus = real_bus
        attention.guest_in_view, absence_lock.desk_locked = real_guest, real_locked
    return types.SimpleNamespace(said=said, asked=asked, ran=ran, frames=frames)


async def _none(*a, **k):
    return None


W, R, P = q.NEEDS_CONFIRMATION, q.RUNNING, q.PENDING


# ── 1. his word on a task ───────────────────────────────────────────────────
def t_approve():
    with queue(("tell her I am late", W, [TELL])) as ids:
        tid = ids["tell her I am late"]
        r = say("approve")
        check(state(tid) == (W, 0), f"a bare 'approve' does not send anything yet ({state(tid)})")
        check(r.said and "I am late" in r.said[-1] and "go ahead" in r.said[-1],
              f"he hears the step, word for word, and is asked ({r.said})")
        for yes in ("approve", "yes", "go ahead", "confirm"):
            with queue(("tell her", W, [TELL])) as two:
                r = say("approve", yes)
                check(state(two["tell her"]) == (P, 1), f"'approve', then {yes!r}: it is authorised ({state(two['tell her'])})")
                check(r.said and "Authorised" in r.said[-1] and r.asked == [], f"...and he is told, without a model ({r.said}, {r.asked})")
    for no in ("no", "cancel", "deny", "don't"):
        with queue(("tell her", W, [TELL])) as ids:
            r = say("approve", no)
            check(state(ids["tell her"])[0] == q.CANCELLED, f"'approve', then {no!r}: it is dropped ({state(ids['tell her'])})")
    with queue(("tell her", W, [TELL])) as ids:
        r = say("approve", "what is the weather", "yes")
        check(state(ids["tell her"]) == (W, 0) and r.asked == ["what is the weather", "yes"],
              f"something else in between: a later 'yes' approves nothing ({state(ids['tell her'])}, {r.asked})")
    with queue(("tell her", W, [TELL])) as ids:
        short = ids["tell her"][:8]
        r = say(f"approve task {' '.join(short)}")
        check(state(ids["tell her"]) == (P, 1), "with the id, which is printed below the whole text, once is enough")


def t_deny_and_cancel():
    for words, status, title in (("deny", W, "tell her"), ("Deny it.", W, "tell her"), ("reject the task", W, "tell her"),
                                 ("cancel", W, "tell her"), ("cancel", R, "the autopilot build"), ("cancel", P, "a search"),
                                 ("cancel the task", R, "a search"), ("please cancel that task", R, "a search"),
                                 ("Jarvis, cancel the autopilot task.", R, "the autopilot build"),
                                 ("Yeah, cancel the task.", R, "a search"),         # run 020631, said three times
                                 ("stop the autopilot job", R, "the autopilot build"), ("abort the running task", R, "x")):
        with queue((title, status, [LOOK])) as ids:
            r = say(words)
            check(state(ids[title])[0] == q.CANCELLED and r.asked == [], f"{words!r} on a {status} task ({state(ids[title])}, {r.asked})")
            check(r.said and title in r.said[-1], f"...and it is named ({r.said})")
    with queue(("tell her", W, [TELL]), ("a search", R, [LOOK])) as ids:
        r = say("deny")
        check(state(ids["tell her"])[0] == q.CANCELLED and state(ids["a search"])[0] == R, "'deny' is about the one that asks")
    with queue(("the autopilot build", R, [BUILD]), ("a search", P, [LOOK])) as ids:
        r = say("cancel")
        check(state(ids["the autopilot build"])[0] == q.CANCELLED and state(ids["a search"])[0] == P,
              "'cancel' with one running and one queued is the one that runs")
    with queue(("tell her", W, [TELL]), ("the autopilot build", R, [BUILD])) as ids:
        r = say("cancel", "the autopilot")
        check("Which" in (r.said or [""])[0] and state(ids["tell her"])[0] == W, f"two it could be: he is asked which ({r.said})")
        check(state(ids["the autopilot build"])[0] == q.CANCELLED, f"...and a word of its name is an answer ({r.said})")
    with queue(("a", R, [LOOK]), ("b", P, [LOOK]), ("c", W, [TELL])) as ids:
        say("cancel all tasks")
        check(all(state(t)[0] == q.CANCELLED for t in ids.values()), "'cancel all tasks'")


def t_what_is_not_about_a_task():
    for words in ("cancel", "approve", "deny"):
        with queue():
            r = say(words)
            check(r.asked == [words], f"{words!r} with an empty queue goes where it went ({r.asked}, {r.said})")
    with queue(("a search", R, [LOOK])) as ids:
        for words in ("cancel the meeting tomorrow", "stop the music", "resume", "approve of my plan", "cancel my dentist appointment",
                      "yes", "no", "what is a task", "drop me a line", "cancel the alarm"):
            r = say(words)
            check(state(ids["a search"])[0] == R and r.asked == [words], f"{words!r} is not about the queue ({r.asked})")
    for words in ("stop", "Stop.", "resume", "please stop", "stop it"):
        check(tc.wants(words) is None, f"{words!r} is for his voice or the music, whatever is in the queue")
    with queue():
        r = say("cancel the autopilot task")
        check(r.asked == [] and r.said and "no such task" in r.said[-1], f"a task that is not there: he is told so ({r.said})")
    with queue(("a search", R, [LOOK])) as ids:
        pending = {"cid": "c1"}
        gov = guard.MagicMock()
        r = say("cancel", _DESK_PENDING=pending, governance_manager=gov, _partner_note_denial=lambda c: None)
        check(state(ids["a search"])[0] == R and gov.cancel_pending.called, "an open question keeps its 'cancel'")


def t_locked_and_guests():
    for words in ("approve", "deny", "cancel", "cancel the task", "approve task {id}"):
        with queue(("tell her", W, [TELL])) as ids:
            r = say(words.format(id=ids["tell her"][:8]), lock_at=1)
            check(state(ids["tell her"]) == (W, 0) and r.said == [], f"locked: {words!r} is refused in silence ({state(ids['tell her'])}, {r.said})")
            r = say(words.format(id=ids["tell her"][:8]), user="MOUSUMI")
            check(state(ids["tell her"]) == (W, 0) and r.said and "without direct authorization" in r.said[-1]
                  and "tell her" not in r.said[-1], f"a guest: {words!r} is refused, and names nothing ({r.said})")
    with queue(("tell her", W, [TELL])) as ids:
        r = say("approve", "yes", lock_at=2)
        check(state(ids["tell her"]) == (W, 0), "a lock between the question and the answer: the answer does not count")
    with queue(("tell her", W, [TELL])) as ids:
        r = say("approve", "yes", guest=True)
        check(state(ids["tell her"]) == (W, 0) and r.said and "I am late" not in str(r.said), f"somebody else in view: not aloud ({r.said})")
        r = say("cancel", guest=True)
        check(state(ids["tell her"])[0] == q.CANCELLED and "tell her" not in str(r.said), f"but he can always cancel ({r.said})")


async def _heard(v, text, **kw):
    kw = {"queue": q, "owner": True, "locked": lambda: False, "guest": lambda: False, "answer": ANSWER, **kw}
    with contextlib.redirect_stdout(sync.io.StringIO()):
        return await v.heard(text, **kw)


def t_the_offer():
    if not tc.VoiceTasks:
        return check(False, "there is no voice control of the queue")
    now = [100.0]
    with queue(("tell her", W, [TELL])) as ids:
        async def go():
            v = tc.VoiceTasks(clock=lambda: now[0])
            await _heard(v, "approve")
            now[0] += 91
            check(await _heard(v, "yes") is None and state(ids["tell her"]) == (W, 0), "91 s later 'yes' is about something else")
            await _heard(v, "approve")
            q.set_remaining_actions(ids["tell her"], [{**TELL, "target": "mousumi|something else"}])
            got = await _heard(v, "yes")
            check(state(ids["tell her"]) == (W, 0) and "something else" in str(got), f"the step changed meanwhile: read out again ({got!r})")
            locks = iter([False, True])
            got = await _heard(v, "yes", locked=lambda: next(locks))
            check(got == "" and state(ids["tell her"]) == (W, 0), "a lock in the last moment stops it")

            class Broken:
                NEEDS_CONFIRMATION = W

                def find_open(self, prefix):
                    raise OSError("disk")
            check(await _heard(v, "cancel", queue=Broken()) is None, "a queue that cannot be read costs a bare word nothing")
            check("queue" in str(await _heard(v, "cancel the task", queue=Broken())), "...and otherwise he is told")
        asyncio.run(go())


# ── 2. a long job ───────────────────────────────────────────────────────────
def t_spoken_autopilot():
    def never(payload):
        raise AssertionError("it ran inside the turn")
    with queue():
        r = say("build the design", plans={"build the design": [LOOK, {**BUILD, "target": "aBcD123||figd_not_a_real_token"}, TELL]},
                engine=lambda p: "found" if p["action_type"] == "web_search" else never(p))
        tasks = q.list_tasks()
        check(r.said and tc.ACK in r.said, f"he hears at once that it is on ({r.said})")
        check(r.ran == [("web_search", False)], f"nothing of it runs in the turn ({r.ran})")
        check(len(tasks) == 1 and [a["action_type"] for a in tasks[0]["actions"]] == ["run_autopilot", "message_partner"],
              f"the build is queued, and what was to follow it waits for it ({tasks})")
        check(tasks and tasks[0]["approved"] == 1 and "aBcD123" not in tasks[0]["title"], "it was his own request, and has a name one can say")
        with open(q._DB_PATH, "rb") as f:
            check(b"figd_not_a_real_token" not in f.read(), "a token is not written to the queue")
    with queue():
        r = say("build the design", plans={"build the design": [BUILD]}, user="MOUSUMI")
        check(q.list_tasks() == [] and r.ran == [] and "without direct authorization" in str(r.said), f"not for a guest ({r.said})")
    with queue():
        r = say("build it", plans={"build it": [{**BUILD, "target": ""}]}, engine=lambda p: "No Figma file key provided for the autopilot, Sir.")
        check(q.list_tasks() == [] and "file key" in str(r.said), f"without a file key he is told now, not later ({r.said})")
    with queue():
        r = say("build it", plans={"build it": [BUILD]}, overnight_worker=None)
        check([a for a, _ in r.ran] == ["run_autopilot"], "without a worker it runs as it did: a queue nobody empties is no promise")


def t_a_long_job_that_needs_his_yes():
    with queue():
        gov = guard.MagicMock()
        gov.consume_pending.return_value = {"action_type": "self_improve", "target": "tidy the logs"}
        r = say("confirm", governance_manager=gov, _DESK_PENDING={"cid": "c1"})
        tasks = q.list_tasks()
        check(tc.ACK in r.said and r.ran == [], f"'confirm' on a code proposal: queued, not run in the turn ({r.said}, {r.ran})")
        check(len(tasks) == 1 and tasks[0]["approved"] == 1, "...with the yes he has just given")


def t_the_engine_is_busy():
    if not hasattr(tc, "WAIT_AT_DESK_S"):
        return check(False, "the voice loop does not wait for the engine")
    real, tc.WAIT_AT_DESK_S = tc.WAIT_AT_DESK_S, 0.05
    tc.run.__kwdefaults__["wait_s"] = 0.05
    try:
        r = say("open it", plans={"open it": [{"action_type": "launch_app", "target": "notepad"}]}, busy_engine=True)
        check(r.ran == [] and r.said == [tc.BUSY], f"a queued step has the desk: he is told, and nothing runs beside it ({r.ran}, {r.said})")
        r = say("look it up", plans={"look it up": [LOOK]}, busy_engine=True)
        check([a for a, _ in r.ran] == ["web_search"], "a search does not wait")
        r = say("open it", plans={"open it": [{"action_type": "launch_app", "target": "notepad"}]})
        check([a for a, _ in r.ran] == ["native_app_launcher"] and not COMMAND_LOCK.locked(),
              f"free again, it runs, and lets go ({r.ran}, {r.said}, {COMMAND_LOCK})")
    finally:
        tc.WAIT_AT_DESK_S = real
        tc.run.__kwdefaults__["wait_s"] = real


def t_the_other_doors():
    plan = json.dumps({"actions": [BUILD]})
    worker = types.SimpleNamespace(is_running=True)

    async def go(name, *args, **over):
        ran = []

        async def execute(payload, *a, **k):
            ran.append(payload["action_type"])
            return {"result": "Autopilot complete.", "success": True}
        engine = guard.MagicMock()
        engine._pending_notepad_decision = engine._pending_save_decision = None
        engine.execute_with_retry = execute
        door = sync.lifted(name, process_command=lambda *a: plan, engine=engine, task_queue=q, overnight_worker=worker, **over)
        await door(*args)
        return ran

    with queue(), contextlib.redirect_stdout(sync.io.StringIO()):
        req = types.SimpleNamespace(client=types.SimpleNamespace(host="127.0.0.1"))
        ran = asyncio.run(go("backdoor_command", types.SimpleNamespace(command="build the design"), req))
        check(ran == [] and len(q.list_tasks()) == 1, f"typed: it goes to the queue ({ran})")
    with queue(), contextlib.redirect_stdout(sync.io.StringIO()):
        heard = []

        async def out(text):
            heard.append(text)
        ch = types.SimpleNamespace(user="KAUSTAV", kind="telegram", permission_tier="admin", honorific="Sir", session_key="s", reply=out, notify=out)
        ran = asyncio.run(go("run_remote_command", "build the design", ch, synthesize_info=lambda *a: ""))
        check(ran == [] and len(q.list_tasks()) == 1 and tc.ACK in heard, f"from his phone: the same ({ran}, {heard})")
    with queue(("the build", R, [BUILD])) as ids:
        from modules import agent_yield
        said = asyncio.run(agent_yield.apply_approval("cancel", ids["the build"][:8], queue=q))
        check(state(ids["the build"])[0] == q.CANCELLED and "cancelled" in said, f"'cancel task <id>' stops a running one too ({said!r})")
        said = asyncio.run(agent_yield.apply_approval("approve", ids["the build"][:8], queue=q))
        check("No task awaiting" in said, f"and approves none that does not ask ({said!r})")


# ── 3. the end of a build he started from the HUD ───────────────────────────
def t_autopilot_news():
    node = next(n for n in MAIN.body if getattr(n, "name", None) == "start_autopilot")
    node = ast.parse(ast.unparse(node)).body[0]
    node.decorator_list = []

    async def run(room, away):
        hooks, direct = {}, []

        async def speaker_direct(text):
            direct.append(text)

        def launch(key, **kw):
            hooks.update(kw)

        async def speak(text):                       # what lifespan hands the worker (report_speak)
            return await room.orch.deliver(text, kind="task_report", priority=gate.Priority.TASK, ttl_s=120.0, private=True)
        w = worker_loop.OvernightWorker(None, room._broadcast, speak, lambda: True, lambda: "KAUSTAV",
                                        owner_absent_fn=lambda: away)
        saved = sys.modules.get("modules.agent_worker")
        sys.modules["modules.agent_worker"] = types.SimpleNamespace(launch_autopilot=launch)
        import modules
        had = modules.__dict__.pop("agent_worker", None)
        try:
            ns = {"AutopilotRequest": object, "_refused_while_locked": lambda w: None, "overnight_worker": w,
                  "speaker": types.SimpleNamespace(speak_text=speaker_direct), "send_ui_update": _none}
            exec(compile(ast.Module(body=[node], type_ignores=[]), "main.py", "exec"), ns)
            await ns["start_autopilot"](types.SimpleNamespace(out_dir="autopilot_output", file_key="k", token=None))
        finally:
            sys.modules.pop("modules.agent_worker", None)
            if saved is not None:
                sys.modules["modules.agent_worker"] = saved
            if had is not None:
                modules.agent_worker = had
        with contextlib.redirect_stdout(room.log):
            await hooks["speak"]("Overnight build complete, Sir.")
        return direct

    for hour, away, heard, phone in ((14, False, 1, 0), (3, False, 0, 0), (14, True, 0, 1)):
        with gate.Room(gate.at(hour)) as r:
            quiet_budget(r, hour)
            direct = asyncio.run(run(r, away))
            check(direct == [], f"{hour}:00, away={away}: nobody calls the speaker directly ({direct})")
            check(len(r.said) == heard and len(r.phone) == phone, f"{hour}:00, away={away}: said {r.said}, phone {r.phone}")


def quiet_budget(room, hour):
    from modules.interruption_budget import InterruptionBudget
    room.orch.budget = InterruptionBudget(wall=lambda: gate.at(hour), clock=time.monotonic, quiet_hours="00:30-08:00")


if __name__ == "__main__":
    for _name, _fn in [(n, f) for n, f in list(globals().items()) if n.startswith("t_")]:
        try:
            _fn()
        except Exception:  # noqa: BLE001
            _checks += 1
            _fails.append(_name)
            print(f"FAIL  {_name} raised", file=sys.__stdout__)
            traceback.print_exc(file=sys.__stdout__)
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    sys.exit(1 if _fails else 0)
