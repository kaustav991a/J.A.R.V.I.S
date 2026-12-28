import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_m4a_worker.py - a queued step can be stopped, ends by itself, and never happens twice (M4A).

WHY THIS EXISTS
---------------
The audit of 87aaff5 ran the real queue and found three things:

  * "cancel" changed the row and nothing else. The step went on, and when it returned the task
    was marked done and announced as completed;
  * a step had no time limit. One that hung took the whole queue with it, for good;
  * after a crash the plan started again from its first step, with his approval still in place.
    A message to a person that he had approved once would have been sent twice.

The queue (a real SQLite file in a temp folder), the worker, the governance rules and the crash
are real: the process is killed inside the step. What the steps do is not. No network, no
model, no .env, and no row in logs/.

Run: venv\\Scripts\\python.exe test_m4a_worker.py
"""
import asyncio
import contextlib
import io
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import types
from pathlib import Path

_TMP = tempfile.TemporaryDirectory(prefix="jarvis-m4a-", ignore_cleanup_errors=True)
os.environ["JARVIS_LOG_DIR"] = _TMP.name
os.environ["JARVIS_LOG_JSONL"] = "false"
_dot = types.ModuleType("dotenv")
_dot.load_dotenv = lambda *a, **k: False
_dot.find_dotenv = lambda *a, **k: ""
_dot.dotenv_values = lambda *a, **k: {}
sys.modules["dotenv"] = _dot
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from modules import config as _config  # noqa: E402

_config.Settings.model_config["env_file"] = None
_config.get_settings.cache_clear()

from modules import session_manager, task_queue as q, worker_loop  # noqa: E402

LOOK = {"action_type": "web_search", "target": "standing desks"}
TELL = {"action_type": "message_partner", "target": "mousumi|I am late"}
TYPE = {"action_type": "tv_type", "target": "hello"}                       # allowed, and not harmless twice
_checks = 0
_fails: list[str] = []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}", file=sys.__stdout__)


class Desk:
    """An empty queue and the real worker. `do` is what the engine does with an action."""

    def __init__(self, do=None, *, replan=None, away=False, **limits):
        self.did, self.said, self.frames, self.phone, self.log = [], [], [], [], io.StringIO()
        self.do = do

        async def execute(action, meta=True, trace=None, **kw):
            self.did.append((action["action_type"], bool(kw.get("governance_bypass"))))
            out = self.do(action) if self.do else "found it"
            out = await out if asyncio.iscoroutine(out) else out
            return out if isinstance(out, dict) else {"result": out, "state": "COMPLETED"}

        async def speak(line):
            self.said.append(line)

        async def broadcast(frame):
            self.frames.append(frame)

        async def phone(line):
            self.phone.append(line)
            return True

        args = (execute, broadcast, speak, lambda: True, lambda: "KAUSTAV")
        kw = {"poll_interval": 0.03, "replan_fn": replan, "owner_absent_fn": lambda: away}
        try:
            self.worker = worker_loop.OvernightWorker(*args, **kw, **limits)
        except TypeError:                              # 87aaff5 has no limits
            self.worker = worker_loop.OvernightWorker(*args, **kw)
        self.worker._phone = phone

    def __enter__(self):
        self.path = q._DB_PATH
        q._DB_PATH = os.path.join(_TMP.name, f"q{time.monotonic_ns()}.db")
        q.init_db()
        self._quiet = contextlib.redirect_stdout(self.log)
        self._quiet.__enter__()
        return self

    def __exit__(self, *exc):
        self._quiet.__exit__(*exc)
        q._DB_PATH = self.path

    def row(self, tid):
        with contextlib.closing(q._connect()) as c:
            return dict(c.execute("SELECT * FROM tasks WHERE id = ?", (tid,)).fetchone())

    def drain(self, until, *also, limit=4.0, settle=True):
        """The worker as the desk runs it, until `until()` or for `limit` seconds. `settle`:
        and until it has said what there is to say about it."""
        async def go():
            self.worker.is_running, self.worker._wake = True, asyncio.Event()      # a new loop
            running = asyncio.create_task(self.worker.start())
            others = [asyncio.create_task(a()) for a in also]
            t0 = time.monotonic()
            while not until() and time.monotonic() - t0 < limit:
                await asyncio.sleep(0.01)
            took = time.monotonic() - t0
            await asyncio.sleep(0.05 if settle else 0)
            while settle and getattr(self.worker, "_active", None) and time.monotonic() - t0 < limit:
                await asyncio.sleep(0.01)
            self.worker.is_running = False
            running.cancel()
            await asyncio.gather(running, *others, return_exceptions=True)
            return took
        return asyncio.run(go())

    def is_(self, tid, *status):
        return lambda: self.row(tid)["status"] in status


# ── 1. cancel ───────────────────────────────────────────────────────────────
def t_cancel_stops_the_step_that_runs():
    ended = []

    async def forever(action):
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            ended.append("cancelled")
            raise

    with Desk(forever) as d:
        tid = q.enqueue("the long one", [LOOK, LOOK])
        nxt = q.enqueue("the next one", [])

        async def he_cancels():
            while not d.did:
                await asyncio.sleep(0.01)
            t0 = time.monotonic()
            check(await asyncio.to_thread(q.cancel, tid) is True, "cancel says that it did it")
            while not ended and time.monotonic() - t0 < 2:
                await asyncio.sleep(0.005)
            check(ended == ["cancelled"] and time.monotonic() - t0 < 1.0, f"the step itself is stopped, at once ({ended})")

        d.drain(d.is_(nxt, q.DONE), he_cancels)
        row = d.row(tid)
        check(row["status"] == q.CANCELLED, f"the task is cancelled and stays it ({row['status']})")
        check(len(d.did) == 1, f"its second step never starts ({d.did})")
        check(d.row(nxt)["status"] == q.DONE, "and the next task gets its turn")
        check(not any("the long one" in s for s in d.said + d.phone), f"nobody says it is completed ({d.said})")
        check("cancelled" in str(row["result"]) and "step 1" in str(row["result"]), f"the row says how far it got ({row['result']!r})")


def t_a_result_that_comes_late_changes_nothing():
    with Desk() as d:
        for after in (lambda t: q.mark_done(t, "x"), lambda t: q.mark_failed(t, "x"),
                      lambda t: q.mark_needs_confirmation(t, "x")):
            tid = q.enqueue("one", [LOOK])
            q.claim_next_pending()
            q.cancel(tid)
            told = after(tid)
            check(d.row(tid)["status"] == q.CANCELLED, f"cancelled is the last word ({d.row(tid)['status']})")
            check(told is False, "and the worker is told so")
        tid = q.enqueue("two", [LOOK])
        q.claim_next_pending()
        check(q.mark_done(tid, "x") is not False and d.row(tid)["status"] == q.DONE, "a task he did not cancel is done")
        check(q.cancel(tid) is False and d.row(tid)["status"] == q.DONE, "a finished one cannot be cancelled")

    def ends_as_he_cancels(action):               # in the moment between the step and its result
        q.cancel(tids[0])
        return "all done"
    with Desk(ends_as_he_cancels) as d:
        tids = [q.enqueue("three", [LOOK, LOOK])]
        d.drain(d.is_(tids[0], q.CANCELLED, q.DONE), limit=2.0)
        check(d.row(tids[0])["status"] == q.CANCELLED and len(d.did) == 1 and d.said == [],
              f"cancelled as the step ended: no second step and no 'completed' ({d.did}, {d.said})")


def t_a_step_in_a_thread_is_asked_to_stop():
    seen = []

    def work():
        from modules import tool_events
        t0 = time.monotonic()
        while time.monotonic() - t0 < 3 and not tool_events.stop_requested():
            time.sleep(0.01)
        seen.append(tool_events.stop_requested())

    with Desk(lambda a: asyncio.to_thread(work)) as d:
        tid = q.enqueue("in a thread", [TYPE])

        async def he_cancels():
            while not d.did:
                await asyncio.sleep(0.01)
            await asyncio.to_thread(q.cancel, tid)

        d.drain(lambda: bool(seen), he_cancels)
        check(seen == [True], f"the thread sees it and stops ({seen})")
        check("may have taken effect" in str(d.row(tid)["result"]),
              f"a step that does something: he is told it may have ({d.row(tid)['result']!r})")


def t_a_step_that_will_not_be_cancelled():
    async def deaf(action):
        for _ in range(60):
            try:
                await asyncio.sleep(0.1)
            except asyncio.CancelledError:
                pass
        return "at last"

    with Desk(lambda a: deaf(a) if a is not None and a["target"] == "deaf" else "ok", step_timeout_s=0.1) as d:
        d.worker.CANCEL_GRACE_S = 0.1
        bad = q.enqueue("deaf", [{"action_type": "web_search", "target": "deaf"}])
        nxt = q.enqueue("next", [LOOK])
        took = d.drain(d.is_(nxt, q.DONE), limit=3.0)
        check(d.row(nxt)["status"] == q.DONE and took < 1.5, f"the queue leaves it behind ({took:.2f} s)")
        check(d.row(bad)["status"] == q.FAILED, "and the task has failed")


# ── 2. time ─────────────────────────────────────────────────────────────────
def t_a_hung_step_ends():
    asked = []

    async def replan(goal, step, err):
        asked.append(goal)
        return [LOOK]

    with Desk(lambda a: asyncio.sleep(30) if a["action_type"] == "tv_type" else "ok",
              replan=replan, step_timeout_s=0.2, long_step_timeout_s=9) as d:
        hung = q.enqueue("type it", [TYPE, LOOK])
        nxt = q.enqueue("the next one", [LOOK])
        took = d.drain(d.is_(nxt, q.DONE), limit=3.0)
        row = d.row(hung)
        check(row["status"] == q.FAILED and "timed out after 0.2 s" in str(row["result"]),
              f"it fails, and says why ({row['status']}, {row['result']!r})")
        check(d.row(nxt)["status"] == q.DONE and took < 2, f"the queue goes on ({took:.2f} s)")
        check([a for a, _ in d.did] == ["tv_type", "web_search"], f"the rest of its plan does not run ({d.did})")
        check(asked == [], "it is not tried another way: it may have done its work")
        line = next((s for s in d.said if "type it" in s), "")
        check("did not come back" in line and "may have taken effect" in line, f"he is told both ({line!r})")

    def own(action):
        raise TimeoutError("the site did not answer")
    with Desk(own, replan=replan, step_timeout_s=2) as d:
        tid = q.enqueue("look it up", [LOOK])
        d.drain(d.is_(tid, q.FAILED, q.DONE))
        check(set(asked) == {"look it up"}, f"a step's own timeout is an ordinary failure, and is replanned ({asked})")

    async def no_answer(goal, step, err):
        await asyncio.sleep(30)
    with Desk(lambda a: "error: no", replan=no_answer, step_timeout_s=0.2) as d:
        tid = q.enqueue("no model", [LOOK])
        took = d.drain(d.is_(tid, q.FAILED, q.DONE), limit=3.0)
        check(d.row(tid)["status"] == q.FAILED and took < 2, "a model that does not answer does not hold it up either")


def t_the_limits_are_settings():
    def got(**env):
        saved = {k: os.environ.pop(k, None) for k in ("JARVIS_WORKER_STEP_TIMEOUT_SECS", "JARVIS_WORKER_LONG_STEP_TIMEOUT_SECS")}
        os.environ.update(env)
        try:
            s = _config.Settings()
            return (getattr(s, "jarvis_worker_step_timeout_secs", None), getattr(s, "jarvis_worker_long_step_timeout_secs", None))
        finally:
            for k in saved:
                os.environ.pop(k, None)
                if saved[k] is not None:
                    os.environ[k] = saved[k]
    check(got() == (90, 1800), f"90 s, and half an hour for a long tool ({got()})")
    check(got(JARVIS_WORKER_STEP_TIMEOUT_SECS="20")[0] == 20, "his number counts")
    check(got(JARVIS_WORKER_STEP_TIMEOUT_SECS="soon")[0] == 90, "a typo costs the setting, not the boot")
    with Desk(lambda a: asyncio.sleep(0.4, "Autopilot complete."), step_timeout_s=0.1, long_step_timeout_s=5) as d:
        tid = q.enqueue("the build", [{"action_type": "run_autopilot", "target": "k"}])
        d.drain(d.is_(tid, q.NEEDS_CONFIRMATION))
        q.approve_task(tid)
        d.drain(d.is_(tid, q.DONE, q.FAILED))
        check(d.row(tid)["status"] == q.DONE, f"a long tool has the long limit ({d.row(tid)['result']!r})")


# ── 3. a crash ──────────────────────────────────────────────────────────────
CRASH = r"""
import asyncio, os, sys
sys.path.insert(0, sys.argv[1])
import modules.utf8_stdout
import types
d = types.ModuleType("dotenv"); d.load_dotenv = lambda *a, **k: False; d.find_dotenv = lambda *a, **k: ""
d.dotenv_values = lambda *a, **k: {}; sys.modules["dotenv"] = d
from modules import task_queue as q, worker_loop
q._DB_PATH = sys.argv[2]; q.init_db()
async def execute(action, meta=True, trace=None, **kw):
    with open(sys.argv[3], "a") as f:
        f.write(action["action_type"] + "\n"); f.flush(); os.fsync(f.fileno())
    if action["action_type"] == sys.argv[4]:
        os._exit(3)                                  # the power goes: no cleanup, no finally
    return {"result": "ok", "state": "COMPLETED"}
async def nothing(*a): pass
w = worker_loop.OvernightWorker(execute, nothing, nothing, lambda: True, lambda: "KAUSTAV", poll_interval=0.05)
async def go():
    await asyncio.wait_for(w.start(), 5)
asyncio.run(go())
"""


def crash(d, at):
    """The worker in a process of its own, that dies inside the step `at`. What was done, in order."""
    done = q._DB_PATH + ".done"
    p = subprocess.run([sys.executable, "-X", "utf8", "-c", CRASH, str(HERE), q._DB_PATH, done, at],
                       capture_output=True, timeout=60, cwd=str(HERE))
    check(p.returncode == 3, f"the process died in {at} ({p.returncode}, {p.stderr[-300:]!r})")
    return Path(done).read_text().split() if os.path.exists(done) else []


def t_an_approved_step_never_happens_twice():
    with Desk() as d:
        tid = q.enqueue("tell her", [LOOK, TELL, LOOK])
        d.drain(d.is_(tid, q.NEEDS_CONFIRMATION))
        check([a for a, _ in d.did] == ["web_search"], f"it stops in front of the message ({d.did})")
        check(q.approve_task(tid), "he approves it")
        did = crash(d, "message_partner")
        check(did == ["message_partner"], f"the message goes out, and the power with it ({did})")
        row = d.row(tid)
        check(row["status"] == q.RUNNING and row["approved"] == 0,
              f"the approval was spent before the message, not after it ({row['approved']})")
        d.did.clear()
        d.drain(lambda: bool(d.did), limit=0.6)
        row = d.row(tid)
        check(d.did == [], f"after the restart NOTHING of it runs by itself ({d.did})")
        check(row["status"] == q.NEEDS_CONFIRMATION and row.get("step_state") == "needs_reconfirm",
              f"it waits for him ({row['status']}, {row.get('step_state')!r})")
        check("interrupted by a restart" in str(row["result"]) and "step 2" in str(row["result"]), f"and says why ({row['result']!r})")
        asked = " ".join(d.said + d.phone)
        check("A restart cut this off" in asked and "I am late" in asked and f"approve task {tid[:8]}" in asked,
              f"he is asked, with the words that may have gone out already ({asked[-300:]!r})")
        check(q.approve_task(tid), "only his word sends it again")
        d.drain(d.is_(tid, q.DONE, q.FAILED))
        check([a for a, _ in d.did] == ["message_partner", "web_search"], f"...once, and the plan ends ({d.did})")
        check(str(d.row(tid)["result"]).count("web_search") == 2 and "step 3 [web_search]" in d.row(tid)["result"],
              f"the report has all three steps, under their own numbers ({d.row(tid)['result']!r})")


def t_finished_steps_are_not_replayed():
    with Desk() as d:
        tid = q.enqueue("a plan", [LOOK, TYPE, {"action_type": "check_email", "target": ""}, LOOK])
        check(crash(d, "check_email") == ["web_search", "tv_type", "check_email"], "it dies in the third step")
        d.drain(d.is_(tid, q.DONE, q.FAILED))
        check([a for a, _ in d.did] == ["check_email", "web_search"],
              f"after the restart: the third, which only reads, and the fourth ({d.did})")
        check(d.row(tid)["status"] == q.DONE, "and it is done")
    with Desk() as d:
        tid = q.enqueue("type it", [LOOK, TYPE])
        crash(d, "tv_type")
        d.drain(lambda: bool(d.did), limit=0.5)
        check(d.did == [] and d.row(tid)["status"] == q.NEEDS_CONFIRMATION,
              f"an allowed step that does something is not repeated unasked either ({d.did}, {d.row(tid)['status']})")


def t_the_moments_around_a_crash():
    if not hasattr(q, "begin_step"):
        check(False, "a step is written down before it runs (begin_step)")
        return
    with Desk() as d:
        tid = q.enqueue("nearly over", [TELL])          # it ran, was noted, and the end was not
        q.claim_next_pending()
        q.begin_step(tid, 0)
        q.finish_step(tid, 0, ["step 1 [message_partner]: sent"])
        d.drain(d.is_(tid, q.DONE, q.NEEDS_CONFIRMATION))
        check(d.did == [] and d.row(tid)["status"] == q.DONE and "sent" in d.row(tid)["result"],
              f"all steps finished: it is closed, not run ({d.did}, {d.row(tid)['result']!r})")
    with Desk() as d:
        tid = q.enqueue("not yet", [TELL])              # approved and claimed, and the step not begun
        q.claim_next_pending()
        q.mark_needs_confirmation(tid, "?")
        q.approve_task(tid)
        q.claim_next_pending()
        d.drain(d.is_(tid, q.DONE, q.NEEDS_CONFIRMATION))
        check(d.did == [("message_partner", True)], f"an approval that was not used yet is still good, once ({d.did})")
    with Desk() as d:                                   # approved, but the first step did not need it
        tid = q.enqueue("look, then tell", [LOOK, TELL], approved=True)
        q.claim_next_pending()
        q.begin_step(tid, 0)
        q.finish_step(tid, 0, ["step 1 [web_search]: found it"])
        d.drain(d.is_(tid, q.DONE, q.NEEDS_CONFIRMATION))
        check(d.did == [] and d.row(tid)["status"] == q.NEEDS_CONFIRMATION,
              f"power gone between two steps: the approval of the first is not left over for the second ({d.did})")
    with Desk() as d:
        tid = q.enqueue("once", [TELL, TELL], approved=True)
        check(q.begin_step(tid, 0, True) is False, "a task that is not running starts nothing")
        q.claim_next_pending()
        check(q.begin_step(tid, 1, True) is False, "nor does a step that is not the next one")
        check(q.begin_step(tid, 0, True) is True and q.begin_step(tid, 0, True) is False, "an approval is good for one step, once")
        check(d.row(tid)["step_state"] == "executing_approved", "the row says that it was used")
        q.cancel(tid)
        check(q.begin_step(tid, 0) is False and q.finish_step(tid, 0, []) is False, "a cancelled task goes no further")
        two = q.enqueue("both", [TELL, TELL], approved=True)
        d.drain(d.is_(two, q.NEEDS_CONFIRMATION, q.DONE))
        check(d.did == [("message_partner", True)], f"asking for a job at the desk covers its first step only ({d.did})")
        waiting = q.enqueue("waits", [TELL])
        q.mark_needs_confirmation(waiting, "?")
        q.approve_task(waiting)
        q.cancel(waiting)
        check(d.row(waiting)["approved"] == 0, "a cancelled task keeps no approval")


def t_the_desk_shuts_down_in_the_middle():
    with Desk(lambda a: asyncio.sleep(30)) as d:
        tid = q.enqueue("type it", [TYPE])
        d.drain(lambda: bool(d.did), settle=False)
        check(d.row(tid)["status"] == q.RUNNING, "an orderly shutdown leaves the row as a crash does")
        q.requeue_stuck_running()
        check(d.row(tid)["status"] == q.NEEDS_CONFIRMATION, "so the next start asks as well")


def t_an_old_database_gets_the_new_columns():
    with Desk() as d:
        with contextlib.closing(sqlite3.connect(q._DB_PATH)) as c:
            c.execute("DROP TABLE tasks")
            c.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT NOT NULL, actions TEXT NOT NULL, status TEXT NOT NULL,"
                      " result TEXT, attempts INTEGER NOT NULL DEFAULT 0, user TEXT NOT NULL DEFAULT 'KAUSTAV',"
                      " reported INTEGER NOT NULL DEFAULT 0, created_at TEXT, started_at TEXT, finished_at TEXT)")
            c.execute("INSERT INTO tasks (id, title, actions, status) VALUES ('old1', 'from before', '[{\"action_type\": \"web_search\"}]', 'pending')")
            c.commit()
        q.init_db()
        q.init_db()
        d.drain(d.is_("old1", q.DONE, q.FAILED))
        check(d.row("old1")["status"] == q.DONE, "a task from before runs as it did")


# ── 4. what he is told ──────────────────────────────────────────────────────
def t_a_failure_is_not_called_completed():
    for do, label in ((lambda a: "error: no route", "a failed step"),
                      (lambda a: {"result": "the thing broke", "state": "FAILED"}, "one the engine calls failed")):
        with Desk(do) as d:
            tid = q.enqueue("the search", [LOOK])
            d.drain(d.is_(tid, q.DONE, q.FAILED))
            check(d.row(tid)["status"] == q.FAILED and not any("completed" in s for s in d.said)
                  and any("did not work out" in s for s in d.said), f"{label}: he hears that it failed ({d.said})")
    healed = []

    async def replan(goal, step, err):
        healed.append(goal)
        return [{"action_type": "run_autopilot", "target": "k"}] if len(healed) == 1 else [LOOK]
    with Desk(lambda a: "error: no" if a["target"] == "first" else "found it", replan=replan) as d:
        tid = q.enqueue("another way", [{"action_type": "web_search", "target": "first"}])
        d.drain(d.is_(tid, q.DONE, q.FAILED))
        check(d.row(tid)["status"] == q.DONE, "a step that worked another way counts")
        check([a for a, _ in d.did] == ["web_search", "web_search"],
              f"but a model cannot start an autopilot run on its own that way ({d.did})")


def t_the_engine_is_shared():
    with Desk() as d:
        tid = q.enqueue("type it", [LOOK, TYPE])

        async def somebody_else():
            async with session_manager.COMMAND_LOCK:
                while len(d.did) < 1:
                    await asyncio.sleep(0.01)
                await asyncio.sleep(0.15)
                check([a for a, _ in d.did] == ["web_search"], f"a search runs beside him, typing waits ({d.did})")

        d.drain(d.is_(tid, q.DONE), somebody_else)
        check(d.row(tid)["status"] == q.DONE and not session_manager.COMMAND_LOCK.locked(), "it goes on, and leaves the lock open")


def t_what_the_hud_gets():
    with Desk(lambda a: "the text of a private mail") as d:
        tid = q.enqueue("read my mail", [LOOK])
        d.drain(d.is_(tid, q.DONE))
        asyncio.run(d.worker.report_pending())
        check(any(f["status"] == "task_done" for f in d.frames), "it hears that something is done")
        check("private mail" not in str(d.frames), f"the result is asked for, not sent around ({d.frames})")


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
