"""M4A.1, fixes 2 and 6: a busy disk does not hide the task list, and "yeah" does not hide the task.

    venv/Scripts/python.exe test_m4a1_task_db.py

Run 020631 (2026-12-29): twice GET /api/tasks answered with a stack trace, "database is
locked", while the worker committed to a slow hard disk. And "yeah cancel the task", said
three times, was sent to the model. Temporary databases only, no .env, no network.
"""
import ast
import asyncio
import contextlib
import io
import os
import re
import sqlite3
import sys
import tempfile
import threading
import time
import traceback
import types
from pathlib import Path

HERE = Path(__file__).resolve().parent
_TMP = tempfile.TemporaryDirectory(prefix="jarvis-m4a1-db-", ignore_cleanup_errors=True)
os.environ["JARVIS_LOG_DIR"] = _TMP.name
os.environ["JARVIS_LOG_JSONL"] = "false"
os.environ["JARVIS_TASKS_DB"] = os.path.join(_TMP.name, "imported.db")
_dot = types.ModuleType("dotenv")
_dot.load_dotenv = lambda *a, **k: False
_dot.find_dotenv = lambda *a, **k: ""
_dot.dotenv_values = lambda *a, **k: {}
sys.modules["dotenv"] = _dot
sys.path.insert(0, str(HERE))
from modules import config as _config  # noqa: E402

_config.Settings.model_config["env_file"] = None
_config.get_settings.cache_clear()
from modules import task_control, task_queue as q  # noqa: E402

_checks, _fails = 0, []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}", file=sys.__stdout__)


@contextlib.contextmanager
def database(name, make=True):
    old, q._DB_PATH = q._DB_PATH, os.path.join(_TMP.name, name)
    try:
        if make:
            q.init_db()
        yield q._DB_PATH
    finally:
        q._DB_PATH = old


@contextlib.contextmanager
def another_program(path, *statements):
    """A second connection that holds what it took."""
    c = sqlite3.connect(path, timeout=1.0, isolation_level=None)
    try:
        for s in statements:
            c.execute(s)
        yield c
    finally:
        with contextlib.suppress(sqlite3.Error):
            c.execute("ROLLBACK")
        c.close()


def in_time(fn, wait):
    """(finished?, its result or its exception, seconds)."""
    box = {}

    def run():
        try:
            box["r"] = fn()
        except Exception as e:  # noqa: BLE001
            box["r"] = e
    t = time.perf_counter()
    th = threading.Thread(target=run, daemon=True)
    th.start()
    th.join(wait)
    return not th.is_alive(), box.get("r"), time.perf_counter() - t


# ── the database ────────────────────────────────────────────────────────────
def t_a_test_never_opens_his():
    check(q._DB_PATH == os.path.abspath(os.environ["JARVIS_TASKS_DB"]) and os.path.exists(q._DB_PATH),
          f"JARVIS_TASKS_DB decides which file ({os.path.basename(q._DB_PATH)})")
    runner = (HERE / "run_harnesses.py").read_text(encoding="utf-8")
    check('_CHILD_ENV["JARVIS_TASKS_DB"] = os.path.join(log_dir.name' in runner, "and the suite sets it for every harness")


def t_how_it_is_opened():
    with database("modes.db"):
        with contextlib.closing(q._connect()) as c:
            ask = lambda name: c.execute(f"PRAGMA {name}").fetchone()[0]  # noqa: E731
            check(ask("journal_mode") == "wal", f"write-ahead log ({ask('journal_mode')})")
            check(ask("synchronous") == 2, f"FULL: a spent approval outlives a power cut ({ask('synchronous')})")
            check(ask("busy_timeout") == 10000, f"ten seconds of patience ({ask('busy_timeout')})")


def t_a_reader_does_not_wait_for_a_writer():
    with database("busy.db") as path:
        tid = q.enqueue("a search", [{"action_type": "web_search", "target": "x"}])
        with another_program(path, "BEGIN EXCLUSIVE", "UPDATE tasks SET title = 'half written'"):
            done, got, took = in_time(q.list_tasks, 2.0)
            check(done and isinstance(got, list) and [t["title"] for t in got] == ["a search"] and took < 1.0,
                  f"the list, as it was before the write ({got if not isinstance(got, list) else len(got)}, {took:.2f} s)")
            done, got, _ = in_time(lambda: q.find_open(tid[:6]), 2.0)
            check(done and isinstance(got, list) and len(got) == 1, "his voice finds the task as well")


def t_a_database_from_before():
    with database("old.db", make=False) as path:
        with contextlib.closing(sqlite3.connect(path)) as c:
            c.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT NOT NULL, actions TEXT NOT NULL, status TEXT NOT NULL, "
                      "result TEXT, attempts INTEGER NOT NULL DEFAULT 0, user TEXT NOT NULL DEFAULT 'KAUSTAV', "
                      "reported INTEGER NOT NULL DEFAULT 0, approved INTEGER NOT NULL DEFAULT 0, created_at TEXT, "
                      "started_at TEXT, finished_at TEXT)")
            c.execute("INSERT INTO tasks (id, title, actions, status) VALUES ('abc', 'kept', '[]', 'done')")
            c.commit()
        q.init_db()
        with contextlib.closing(sqlite3.connect(path)) as c:
            check(c.execute("PRAGMA journal_mode").fetchone()[0] == "wal", "it is changed once, in the file")
        check([t["title"] for t in q.list_tasks()] == ["kept"], "and nothing in it is lost")


def t_many_at_once():
    """Whoever loses the race to change the journal gets "locked" at once, whatever the timeout."""
    for round_ in range(6):
        many(f"many{round_}.db")


def many(name):
    with database(name, make=False):
        out, start = [], threading.Barrier(6)

        def one(n):
            try:
                start.wait(10)
                q.init_db()
                for i in range(5):
                    q.enqueue(f"{n}-{i}", [])
                    q.list_tasks()
            except Exception as e:  # noqa: BLE001
                out.append(repr(e))
        ts = [threading.Thread(target=one, args=(n,)) for n in range(6)]
        for t in ts:
            t.start()
        for t in ts:
            t.join(30)
        check(out == [] and len(q.list_tasks(limit=100)) == 30, f"six threads on a new file, 30 tasks ({out[:2]})")


# ── the door ────────────────────────────────────────────────────────────────
def door():
    """main.py's own three task routes on a small app."""
    from fastapi import FastAPI, Request
    from fastapi.responses import JSONResponse
    from pydantic import BaseModel
    names = {"TaskRequest", "_task_db", "create_task", "list_tasks", "cancel_task"}
    body = [n for n in ast.parse((HERE / "main.py").read_text(encoding="utf-8")).body if getattr(n, "name", "") in names]
    app = FastAPI()
    ns = dict(app=app, Request=Request, JSONResponse=JSONResponse, BaseModel=BaseModel, asyncio=asyncio, re=re,
              task_queue=q, _refused_while_locked=lambda *a, **k: None)
    exec(compile(ast.Module(body=body, type_ignores=[]), "main.py", "exec"), ns)
    return app


def t_a_locked_database_is_a_503():
    from fastapi.testclient import TestClient
    from modules import absence_lock, local_origin
    real = absence_lock.desk_locked, getattr(q, "BUSY_S", None), local_origin.cross_site_problem
    absence_lock.desk_locked, q.BUSY_S, local_origin.cross_site_problem = (lambda: False), 0.3, (lambda r: None)
    log = io.StringIO()
    try:
        with database("door.db") as path, contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
            web = TestClient(door(), raise_server_exceptions=False)
            tid = q.enqueue("a search", [])
            # A reader waits for nobody but a program that has the whole file to itself.
            with another_program(path, "PRAGMA locking_mode=EXCLUSIVE", "BEGIN EXCLUSIVE", "UPDATE tasks SET attempts = 0"):
                got = [web.get("/api/tasks"), web.post("/api/tasks", json={"title": "x"}),
                       web.post(f"/api/tasks/{tid}/cancel")]
            for name, r in zip(("the list", "a new task", "a cancel"), got):
                check(r.status_code == 503 and "application/json" in r.headers.get("content-type", ""),
                      f"{name}: 503 and JSON ({r.status_code})")
            check(all(r.status_code == 503 and r.json().get("reason") == "tasks_busy" and r.headers.get("retry-after")
                      for r in got), "each says why, and when to ask again")
            r = web.get("/api/tasks")
            check(r.status_code == 200 and r.json()["count"] == 1 and r.json()["tasks"][0]["title"] == "a search",
                  f"let go: the list is back, and the refused task is not in it ({r.status_code})")
            check(web.post("/api/tasks", json={"title": "y"}).json().get("success") is True
                  and web.post(f"/api/tasks/{tid}/cancel").json() == {"cancelled": True}, "and the other two work")
            check("Traceback" not in log.getvalue(), "no stack trace in the log")
            busy = [l for l in log.getvalue().splitlines() if "database busy" in l]
            check(len(busy) == 3 and not any("a search" in l for l in busy), f"one line each, without a title ({busy})")
            with contextlib.closing(sqlite3.connect(path)) as c:
                c.execute("DROP TABLE tasks")
                c.commit()
            check(web.get("/api/tasks").status_code == 500, "a broken database is not called a busy one")
    finally:
        absence_lock.desk_locked, q.BUSY_S, local_origin.cross_site_problem = real


# ── "yeah cancel the task" ──────────────────────────────────────────────────
def t_a_run_up_before_the_command():
    for words, verb, about, named in (
            ("yeah cancel the task", "cancel", set(), True), ("yeah, cancel the task.", "cancel", set(), True),
            ("ok please cancel", "cancel", set(), False), ("hey jarvis can you approve", "approve", set(), False),
            ("hey jarvis can you approve the task", "approve", set(), True), ("yes cancel that task please", "cancel", set(), True),
            ("um so cancel the autopilot task", "cancel", {"autopilot"}, True), ("okay jarvis please deny the task", "deny", set(), True),
            ("so can you please stop the running task", "cancel", set(), True), ("jarvis cancel the task", "cancel", set(), True),
            ("please go ahead and approve it", "approve", set(), False), ("yeah ok hey jarvis cancel the task", "cancel", set(), True)):
        got = task_control.wants(words)
        check(got is not None and (got[0], got[2], got[3]) == (verb, about, named), f"{words!r} is {verb} ({got})")
    got = task_control.wants("yeah approve task 3 f a 9 c 2 d 1")
    check(got is not None and got[:2] == ("approve", "3fa9c2d1"), f"an id after it is still read ({got})")


def t_and_what_it_still_is_not():
    for words in ("yeah", "yes", "ok", "okay jarvis", "hey jarvis", "so", "um yeah", "yes please", "yeah stop", "ok stop", "hey jarvis stop",
                  "so resume", "yeah cancel the meeting tomorrow", "ok cancel my dentist appointment", "can you cancel the alarm",
                  "yeah stop the music", "so what is a task", "yeah that task was hard", "can you tell me about the task",
                  "yes i approve of my plan", "please drop me a line", "so i had to cancel the task yesterday",
                  "yeah yeah yeah yeah yeah cancel the task", "can you help me approve", "hey can you", "um can you please"):
        check(task_control.wants(words) is None, f"{words!r} is not about the queue ({task_control.wants(words)})")


if __name__ == "__main__":
    for _n, _f in [(n, f) for n, f in list(globals().items()) if n.startswith("t_")]:
        try:
            _f()
        except Exception:  # noqa: BLE001
            check(False, f"{_n} raised")
            traceback.print_exc(file=sys.stdout)
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    sys.exit(1 if _fails else 0)
