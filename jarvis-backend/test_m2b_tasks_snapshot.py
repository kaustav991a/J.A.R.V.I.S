import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_m2b_tasks_snapshot.py - his tasks and reminders on his phone, while the PC is off (M2B, task 2).

The desk sends the cloud a small sealed list: a title, a time and a status each. "What are my
tasks?" is answered from it, with the time it was sent. What is proved here:

  * the list has his open tasks and the next seven days of his calendar, and nothing else of them;
  * it goes out on connect and after every change, sealed;
  * he gets it in his own chat, without a model. A guest, a group and /health get none of it, and
    a wish to add or change something is answered as it was before.

Real: the task queue (a database in a temp directory), the calendar agent, the bridge's sender,
desk_sync, the gateway's Telegram handler and /health. Not real: Google, the models, the gateway's
database, the socket, Telegram. No network, no .env, no row in logs/.

Run: venv\\Scripts\\python.exe test_m2b_tasks_snapshot.py
"""
import asyncio
import datetime
import json
import os
import sys
import time
import traceback
import types

import test_m2b_desk_sync as sync        # first: it isolates .env and logs/, and has both rigs

from modules import calendar_agent, task_queue  # noqa: E402

cg, cloud_bridge, ds, rig = sync.cg, sync.cloud_bridge, sync.ds, sync.rig
Cloud, Desk, OWNER, GUEST_ID = sync.Cloud, sync.Desk, sync.OWNER, sync.GUEST_ID
UTC, HOUR = datetime.timezone.utc, datetime.timedelta(hours=1)
_checks = 0
_fails: list[str] = []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}", file=sys.__stdout__)


class Google:
    """The calendar service, as far as the agent uses it."""

    def __init__(self, *events, broken=False):
        self.items, self.broken, self.asked, self.added, self.gone = list(events), broken, [], [], []

    def events(self):
        return self

    def list(self, **kw):
        self.asked.append(kw)
        return types.SimpleNamespace(execute=lambda: self._items())

    def _items(self):
        if self.broken:
            raise OSError("no route to Google, asked for 'Dentist'")
        return {"items": self.items}

    def insert(self, **kw):
        self.added.append(kw)
        return types.SimpleNamespace(execute=lambda: {})

    def delete(self, **kw):
        self.gone.append(kw)
        return types.SimpleNamespace(execute=lambda: {})


class Home(Desk):
    """The desk with an empty queue and a calendar of its own."""

    def __init__(self, google=None):
        self.google = google or Google()

    def __enter__(self):
        super().__enter__()
        self.real = (task_queue._DB_PATH, calendar_agent._get_service, calendar_agent.is_calendar_available)
        task_queue._DB_PATH = os.path.join(rig._TMP.name, f"tasks_{time.time_ns()}.db")
        task_queue.init_db()
        calendar_agent._get_service = lambda: self.google
        calendar_agent.is_calendar_available = lambda: True
        cloud_bridge._last_reminders = None
        return self

    def __exit__(self, *exc):
        task_queue._DB_PATH, calendar_agent._get_service, calendar_agent.is_calendar_available = self.real
        for m in (task_queue, calendar_agent):
            getattr(m, "set_change_hook", lambda fn: None)(None)
        super().__exit__(*exc)


def event(title, start, **more):
    return {"id": "ev1", "summary": title, "start": start, "description": "bring the X-ray", "location": "12 Lake Road",
            "attendees": [{"email": "a@mail.example"}], **more}


def at(hours):
    return (datetime.datetime.now(UTC) + hours * HOUR).isoformat()


# ── the desk ─────────────────────────────────────────────────────────────────

def t_the_open_tasks():
    with Home():
        ids = [task_queue.enqueue(f"task {i}", [{"action_type": "web_search", "target": "a private thing"}], OWNER) for i in range(5)]
        task_queue.enqueue("her task", [], "MOUSUMI")
        claimed = task_queue.claim_next_pending()
        task_queue.mark_needs_confirmation(ids[3], "the mail that he has to approve")
        task_queue.mark_done(ids[2], "a long result")
        task_queue.cancel(ids[4])
        got = task_queue.open_tasks(OWNER)
        check(claimed["id"] == ids[0], "the first one runs")
        check([(t["title"], t["status"]) for t in got] == [("task 3", "needs_confirmation"), ("task 0", "running"), ("task 1", "pending")],
              f"what is open, what waits for him first ({got})")
        check(all(set(t) == {"title", "due", "status"} for t in got), "a title, a time and a status")
        for i in range(30):
            task_queue.enqueue(f"more {i}", [], OWNER)
        check(len(task_queue.open_tasks(OWNER)) == 20, "twenty at most")


def t_a_change_is_told():
    with Home() as h:
        told = []
        task_queue.set_change_hook(lambda: told.append(1))
        calendar_agent.set_change_hook(lambda: told.append(2))

        def tells(what, fn, n=1):
            told.clear()
            got = fn()
            check(len(told) == n, f"{what} ({told})")
            return got
        a = tells("a new task", lambda: task_queue.enqueue("one", [], OWNER))
        b = task_queue.enqueue("two", [], OWNER)
        tells("it starts", task_queue.claim_next_pending)
        tells("it waits for him", lambda: task_queue.mark_needs_confirmation(a, "?"))
        tells("he approves it", lambda: task_queue.approve_task(a))
        tells("it is done", lambda: task_queue.mark_done(a, "x"))
        tells("one is cancelled", lambda: task_queue.cancel(b))
        tells("one that is gone cannot be", lambda: task_queue.cancel(b), 0)
        tells("reading tells nobody", lambda: task_queue.open_tasks(OWNER), 0)
        cal = calendar_agent.CalendarAgent()
        said = tells("an event is added", lambda: cal.create_event("Dentist tomorrow at 5 pm"))
        check(h.google.added and "scheduled" in said, f"it is in the calendar ({said})")
        h.google.items = [event("Dentist", {"dateTime": at(3)})]
        tells("the day is cleared", cal.clear_today_schedule)
        h.google.broken = True
        tells("nothing was cleared", cal.clear_today_schedule, 0)

        def broken():
            raise RuntimeError("nobody is there")
        task_queue.set_change_hook(broken)
        calendar_agent.set_change_hook(broken)
        check(task_queue.enqueue("three", [], OWNER) and "scheduled" in cal.create_event("Dentist tomorrow at 5 pm"),
              "a listener that fails costs neither the task nor the event")


def t_the_reminders():
    with Home() as h:
        h.google.items = [event("Dentist", {"dateTime": at(30)}), event("Rent", {"date": "2030-01-05"}), {"start": {"dateTime": at(40)}},
                          {"summary": "no start"}]
        got = calendar_agent.CalendarAgent().get_reminders()
        check([(r["title"], r["due"][:4]) for r in got] == [("Dentist", at(30)[:4]), ("Rent", "2030"), ("Untitled Event", at(40)[:4])], f"({got})")
        check("X-ray" not in str(got) and "Lake Road" not in str(got) and "mail.example" not in str(got), "no description, place or guest")
        asked = h.google.asked[-1]
        check(asked["fields"] == "items(summary,start)", "Google is not even asked for the rest")
        days = datetime.datetime.fromisoformat(asked["timeMax"]) - datetime.datetime.fromisoformat(asked["timeMin"])
        check(days == datetime.timedelta(days=7) and asked["maxResults"] == 20, f"seven days, twenty events ({days})")
        h.google.items = []
        check(calendar_agent.CalendarAgent().get_reminders() == [], "an empty week is empty")
        h.google.broken = True
        check(calendar_agent.CalendarAgent().get_reminders() is None, "and a calendar that cannot be read is not")
        check("Dentist" not in h.log.getvalue().split("Error reading")[-1], "the error is not quoted")
        calendar_agent.is_calendar_available = lambda: False
        check(calendar_agent.CalendarAgent().get_reminders() is None, "nor one that was never set up")


def sends(steps):
    """The bridge's own sender on a fake socket. `steps` are run one after the other, each
    after the frames of the one before. Returns (frames, the raw text of all of them)."""
    raw = []

    class Ws:
        async def send(self, text):
            raw.append(text)

    async def go():
        ds.configure(sync.SECRET)
        task = asyncio.create_task(cloud_bridge._sync_desk(Ws(), asyncio.Lock(), ds.public_key()))
        await asyncio.sleep(0.25)
        for step in steps:
            await asyncio.to_thread(step)
            await asyncio.sleep(0.25)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    real, cloud_bridge._SYNC_SETTLE_S = cloud_bridge._SYNC_SETTLE_S, 0.02
    try:
        asyncio.run(go())
    finally:
        cloud_bridge._SYNC_SETTLE_S = real
    return [json.loads(r) for r in raw], "\n".join(raw)


def opened(frame):
    return ds.fact_seal.open_envelope(frame["tasks"], ds._private)


def t_it_goes_out():
    with Home(Google(event("Dentist", {"dateTime": at(30)}))) as h:
        task_queue.enqueue("Compare two standing desks", [{"action_type": "web_search", "target": "secret target"}], OWNER)

        def google_is_down():
            h.google.broken = True
            task_queue.enqueue("Find a plumber", [], OWNER)

        frames, raw = sends([lambda: None,
                             lambda: task_queue.enqueue("Order the paint", [], OWNER),
                             lambda: ds.finish(ds.begin(OWNER, sync.ASKED), sync.SAID),
                             google_is_down,
                             ds.tasks_changed])
        kinds = [sorted(set(f) - {"type"}) for f in frames]
        check(kinds == [["tasks"], ["tasks"], ["turns"], ["tasks"]],
              f"on connect, after a change, a turn by itself, after a change, and nothing when nothing changed ({kinds})")
        first, second, last = (opened(frames[i]) for i in (0, 1, 3))
        check([t["title"] for t in first["tasks"]] == ["Compare two standing desks"] and first["reminders"][0]["title"] == "Dentist",
              f"both lists are in it ({first})")
        check(set(first) == {"v", "id", "ts", "who", "tier", "user_text", "reply", "kind", "tasks", "reminders"}
              and set(first["tasks"][0]) == set(first["reminders"][0]) == {"title", "due", "status"}, f"and nothing else ({sorted(first)})")
        check([t["title"] for t in second["tasks"]] == ["Compare two standing desks", "Order the paint"], "the new task")
        check(last["reminders"] == first["reminders"] and len(last["tasks"]) == 3, "a calendar that fails keeps what it said last")
        check([w for w in ("standing desks", "Dentist", "paint", "secret target", "plumber") if w in raw] == [], "all of it is sealed")
        check(ds._waker is None, "a link that is gone is not told any more")
    with Home() as h:
        task_queue.enqueue("Order the paint", [], OWNER)
        real = task_queue.open_tasks

        def locked(*a):
            raise OSError("database is locked: Order the paint")

        def a_turn_while_it_is_locked():
            task_queue.open_tasks = locked
            ds.tasks_changed()
            ds.finish(ds.begin(OWNER, sync.ASKED), sync.SAID)

        def and_a_task_after_it():
            task_queue.open_tasks = real
            task_queue.enqueue("Find a plumber", [], OWNER)
        try:
            frames, _ = sends([a_turn_while_it_is_locked, and_a_task_after_it])
        finally:
            task_queue.open_tasks = real
        check([sorted(set(f) - {"type"}) for f in frames] == [["tasks"], ["turns"], ["tasks"]],
              f"a queue that cannot be read stops neither the turns nor the next list ({[sorted(f) for f in frames]})")
        check("tasks not read: OSError" in h.log.getvalue() and "locked:" not in h.log.getvalue(), "and the error is not quoted")
    with Home() as h:
        task_queue.enqueue("the password is swordfish", [], OWNER)
        task_queue.enqueue("read https://a.example/x?token=1 " + "and " * 60, [], OWNER)
        frames, _ = sends([])
        titles = [t["title"] for t in opened(frames[0])["tasks"]]
        check(titles[0] == "(private)" and titles[1].startswith("read (link) and") and len(titles[1]) <= 100, f"titles are cleaned like turns ({titles})")


# ── the cloud ────────────────────────────────────────────────────────────────

TASKS = [{"title": "Order the paint", "due": "", "status": "needs_confirmation"},
         {"title": "Compare two standing desks", "due": "", "status": "pending"}]


def snapshot(key, tasks=TASKS, reminders=(), hours=0.0):
    """What the desk sealed `hours` ago."""
    real = ds.fact_seal.new_fact
    stamp = (datetime.datetime.now(UTC) - hours * HOUR).isoformat()
    ds.fact_seal.new_fact = lambda text, **kw: real(text, **{**kw, "ts": stamp})
    try:
        return {"type": "desk_sync", "tasks": ds.sealed_tasks(key, OWNER, tasks, reminders)}
    finally:
        ds.fact_seal.new_fact = real


BOTH = ["what are my tasks and reminders", "list my tasks and reminders", "show me my pending tasks or reminders"]
FOR_TASKS = ["what are my tasks?", "What are my tasks", "what's my task list", "list my tasks", "Jarvis, list my pending tasks please.",
             "show me my tasks", "my tasks", "tasks", "/tasks", "do I have any pending tasks?", "what tasks do i have", "which tasks are left",
             "how many tasks do I have", "what are my to-dos", "show my to do list", "tell me my tasks", "can you list my tasks",
             "amar task gulo ki", "amar pending tasks bolo"]
FOR_REMINDERS = ["what reminders do I have?", "list my reminders", "do I have any reminders", "my upcoming reminders",
                 "what are my reminders for today", "what reminders do I have tomorrow", "read out my reminders, sir", "amar reminder ki ki ache"]
NOT_A_LIST = ["add a task to call the bank", "remind me to call the bank at 5", "set a reminder for tomorrow", "create a task", "delete my tasks",
              "cancel my reminders", "list my tasks and delete the first", "mark the first task as done", "what is a reminder",
              "change my reminder to 6 pm", "clear my tasks", "what are my tasks worth to you", "remind me of my tasks tomorrow",
              "new task", "task: buy milk", "move my dentist reminder", "approve task ab12cd34", "what is the weather", "", "reminder to pay rent"]


def t_what_is_a_question_for_the_list():
    for text in BOTH + FOR_TASKS + FOR_REMINDERS:
        got = ds.asks_for_list(text)
        want = (text in BOTH or text in FOR_TASKS, text in BOTH or text in FOR_REMINDERS)
        check(got is not None and got[:2] == want, f"{text!r} asks for {want} ({got})")
    for text in NOT_A_LIST:
        check(ds.asks_for_list(text) is None, f"{text!r} does not ({ds.asks_for_list(text)})")


def t_he_asks_and_the_pc_is_off():
    tz = cg._OPERATOR_TZ
    noon = datetime.datetime.now(tz).replace(hour=12, minute=30, second=0, microsecond=0)
    late = datetime.datetime.now(tz).replace(hour=23, minute=59, second=0, microsecond=0)
    reminders = [{"title": "Yesterday's call", "due": (noon - 24 * HOUR).isoformat(), "status": "upcoming"},
                 {"title": "Bins", "due": late.astimezone(UTC).isoformat(), "status": "upcoming"},
                 {"title": "Dentist", "due": (noon + 24 * HOUR).astimezone(UTC).isoformat(), "status": "upcoming"},
                 {"title": "Rent", "due": (noon + 72 * HOUR).date().isoformat(), "status": "upcoming"},
                 {"title": "odd", "due": "soon", "status": ""}]
    with Cloud() as c:
        c.take(snapshot(c.key(), TASKS, reminders))
        got = c.telegram("what are my tasks?")
        synced = f"{datetime.datetime.fromtimestamp(ds._tasks.at, tz):%I:%M %p}"
        check(c.asked == [], "no model is asked")
        check("1. Order the paint (waits for your approval)" in got and "2. Compare two standing desks (waiting)" in got, f"his tasks ({got!r})")
        check(synced in got and "not change it" in got and "Dentist" not in got, f"when it was sent, and that it is read only ({got!r})")
        got = c.telegram("list my reminders")
        check("1. Bins" in got and "2. Dentist, " + f"{noon + 24 * HOUR:%a %d %b}, 12:30 PM" in got and "3. Rent, " in got and "all day" in got,
              f"his reminders, in his own time ({got!r})")
        check("Yesterday" not in got and "odd" not in got and "paint" not in got, "what is over is not a reminder")
        got = c.telegram("what reminders do I have tomorrow?")
        check("Dentist" in got and "Bins" not in got and "Rent" not in got, f"tomorrow's ({got!r})")
        got = c.telegram("what are my reminders for today")
        check("Bins" in got and "Dentist" not in got, f"today's ({got!r})")
        got = c.telegram("what are my tasks and reminders")
        check("Order the paint" in got and "Dentist" in got, "both")

        check(c.db.holds("paint", "standing desks", "Dentist", "Bins", "Rent") == [], f"none of it is in the database as text ({c.db.holds('paint', 'Dentist')})")
        row = c.db.get("desk_sync")
        check(set(row["tasks"]) == {"v", "id", "sealed"}, f"the list is one sealed record ({sorted(row['tasks'])})")
        check([w for w in ("paint", "Dentist") if w in c.log.getvalue()] == [], "nor in the log")
        c.telegram("and which of them comes first")
        check("Order the paint" in c.prompt(), "the next question can go on from it")
        check(c.db.holds("paint") == [], "...and its answer is sealed")

        n = len(c.asked)
        for text in NOT_A_LIST[:6]:
            check(c.telegram(text) == c.reply, f"{text!r} is answered by the brain, as before")
        check(len(c.asked) == n + 6, "all of them")


def t_an_old_an_empty_and_a_missing_list():
    with Cloud() as c:
        got = c.telegram("what are my tasks?")
        check("has not left me a list" in got and c.asked == [], f"no list: he is told, and nothing is made up ({got!r})")
        c.take(snapshot(c.key(), [], None, hours=30))
        got = c.telegram("list my tasks and reminders")
        day = f"{datetime.datetime.now(cg._OPERATOR_TZ) - 30 * HOUR:%a %d %b}"
        check("Tasks: none open." in got and "could not read your calendar" in got and day in got, f"an empty one, of {day} ({got!r})")
        c.take(snapshot(c.key(), hours=40))
        check("none open" in c.telegram("list my tasks"), "an older list does not replace a newer one")
        c.take(snapshot(c.key(), hours=2))
        check("Order the paint" in c.telegram("list my tasks"), "a newer one does")
    with Cloud() as c:
        c.take(snapshot(c.key(), hours=24 * 7 + 1))
        check(ds._tasks is None and "has not left me" in c.telegram("my tasks"), "after seven days it is worth nothing")
    db = sync.Database()
    with Cloud(db) as c:
        c.take(snapshot(c.key(), hours=1))
    with Cloud(db) as c:
        c.run(cg._restore_state)
        check("Order the paint" in c.telegram("my tasks"), "a deploy does not lose it")
    with Cloud() as c:
        os.environ[sync.FLAG] = "false"
        check(c.telegram("what are my tasks?") == c.reply and len(c.asked) == 1, "switched off: he is answered as before")


def t_nobody_else():
    with Cloud() as c:
        c.take(snapshot(c.key(), TASKS, [{"title": "Dentist", "due": at(20), "status": "upcoming"}]))
        for text in ("what are my tasks?", "list my reminders", "what are the tasks and reminders", "/tasks"):
            got = c.telegram(text, uid=GUEST_ID)
            check(got == c.reply and "paint" not in c.prompt() and "Dentist" not in c.prompt(), f"a guest who asks {text!r} ({got!r})")
            got = c.telegram(text, chat=-100200300)
            check(got == c.reply and "paint" not in c.prompt(), f"the owner in a group ({got!r})")
        n = len(c.asked)
        check(c.telegram("what are my tasks?", uid=666) == "" and len(c.asked) == n, "a stranger gets no answer")
        from fastapi.testclient import TestClient
        for path in ("/health", "/"):
            raw = TestClient(cg.app).get(path).text.lower()
            check([w for w in ("paint", "standing", "dentist", "reminder", "tasks") if w in raw] == [], f"GET {path} does not know of a list")


def t_the_desk_is_on():
    with Cloud() as c:
        c.take(snapshot(c.key()))
        sent = []

        class Ws:
            async def send_json(self, frame):
                sent.append(frame)
                cg._pending_reqs[frame["req_id"]]["evt"].set() if frame["req_id"] in cg._pending_reqs else None
        cg._desk_ws, real, cg._DESK_REPLY_TIMEOUT = Ws(), cg._DESK_REPLY_TIMEOUT, 0.2

        async def answered():
            for entry in list(cg._pending_reqs.values()):
                entry["evt"].set()
        said = []

        async def answer(t):
            said.append(t)

        async def action(*a):
            return None
        message = types.SimpleNamespace(from_user=types.SimpleNamespace(id=sync.OWNER_ID), chat=types.SimpleNamespace(id=sync.OWNER_ID),
                                        text="what are my tasks?", answer=answer, bot=types.SimpleNamespace(send_chat_action=action))
        router = cg._build_dispatcher().sub_routers[0]
        on_text = next(h.callback for h in router.message.handlers if h.callback.__name__ == "on_text")
        try:
            c.run(on_text(message), answered)
        finally:
            cg._desk_ws, cg._DESK_REPLY_TIMEOUT = None, real
        check([f["text"] for f in sent] == ["what are my tasks?"] and said == [] and c.asked == [], f"the desk answers for itself ({sent}, {said})")


if __name__ == "__main__":
    for _name, _fn in [(n, f) for n, f in list(globals().items()) if n.startswith("t_")]:
        try:
            _fn()
        except BaseException:  # noqa: BLE001 -- a raising test is one failed check
            _checks += 1
            _fails.append(_name)
            print(f"FAIL  {_name} raised")
            traceback.print_exc(file=sys.stdout)
    check(str(rig._config.get_settings().jarvis_log_dir) == rig._TMP.name, "log rows go to a temp dir, not logs/")
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    sys.exit(1 if _fails else 0)
