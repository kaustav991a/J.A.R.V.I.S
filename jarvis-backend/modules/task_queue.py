"""
task_queue.py — Durable Task/Goal Queue (Roadmap §1.1: Continuous Autonomous Agency)
====================================================================================

A persistent SQLite-backed queue of goals J.A.R.V.I.S. should pursue on his own
(the "Overnight Worker Loop"). Tasks survive restarts, so a goal queued at night
is still there in the morning.

Each task carries a list of action payloads (the same {"action_type","target"}
shape the brain emits). The OvernightWorker (modules/worker_loop.py) drains this
queue, executes each task, and writes the result back here.

A PLAN IS NEVER REPLAYED (M4A). `begin_step` is written before a step runs and `finish_step`
after it, each in one statement that also asks whether the task is still running. So a restart
continues behind the last finished step, and a step that was under way when the power went is
either one that can be read twice (REPEAT_SAFE) or goes back to him with a question. His
approval is spent by `begin_step`, before anything happens, not by whatever comes after.

PURE SYNCHRONOUS SQLite — every function is blocking and MUST be called from async
code via `asyncio.to_thread(...)` so the event loop is never stalled (the
non-blocking pattern used across the backend).
"""

import os
import json
import sqlite3
import uuid
import datetime

#: JARVIS_TASKS_DB: another file. The test suite sets it, because importing this
#: module opens the database.
_DB_PATH = os.path.abspath(
    os.getenv("JARVIS_TASKS_DB")
    or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "jarvis_tasks.db")
)

#: How long one statement waits for somebody else's lock.
BUSY_S = 10.0

# --- Status lifecycle -------------------------------------------------------
PENDING            = "pending"
RUNNING            = "running"
DONE               = "done"
FAILED             = "failed"
CANCELLED          = "cancelled"
NEEDS_CONFIRMATION = "needs_confirmation"

# Where the current step of a running task is (`step_state`; "" = between two steps).
EXECUTING          = "executing"
EXECUTING_APPROVED = "executing_approved"   # his approval is spent on this step
NEEDS_RECONFIRM    = "needs_reconfirm"      # cut off by a restart: it may have happened

# The steps that only look. One of these may run again after a restart; every other step,
# known or not, may have done something the first time.
REPEAT_SAFE = frozenset({
    "web_search", "tavily_search", "web_search_image", "search_documents", "memory_recall",
    "check_email", "read_email", "search_email", "gmail_read_unread", "gmail_read",
    "check_calendar", "check_vitals", "system_status", "get_telemetry", "morning_briefing",
    "find_file", "list_directory", "list_processes", "workspace_read", "read_screen", "look",
    "github_status", "github_log", "github_diff", "summarize_partner_chat",
    "partner_contact_status", "hud_retrieve_sensors",
})

# Statuses that represent a finished task whose outcome may need surfacing.
_FINISHED = (DONE, FAILED, NEEDS_CONFIRMATION)

# Phase 4 item 10: a task that has been claimed this many times is dead-lettered
# instead of re-served. Without this cap, a task that crashes the worker (or the
# server, via requeue_stuck_running) is re-claimed oldest-first forever and
# wedges the whole queue behind it.
MAX_ATTEMPTS = 3


# Told after every change to the queue. The bridge listens: his phone has a copy of the list.
_on_change = None


def set_change_hook(fn) -> None:
    global _on_change
    _on_change = fn


def _changed() -> None:
    if _on_change is None:
        return
    try:
        _on_change()
    except Exception as e:  # noqa: BLE001 -- the queue does not fail for its audience
        print(f"[TASK_QUEUE] change hook failed: {type(e).__name__}", flush=True)


# The worker that is running now: told at once when there is work, or when a task is cancelled.
_on_work = None
_on_cancel = None


def set_worker_hooks(work=None, cancelled=None) -> None:
    """`work()` and `cancelled(task_id)`. Both may be called from any thread."""
    global _on_work, _on_cancel
    _on_work, _on_cancel = work, cancelled


def _tell_worker(hook, *args) -> None:
    if hook is None:
        return
    try:
        hook(*args)
    except Exception as e:  # noqa: BLE001 -- the worker also looks for itself, a little later
        print(f"[TASK_QUEUE] worker hook failed: {type(e).__name__}", flush=True)


def _connect() -> sqlite3.Connection:
    """Write-ahead log: a reader never waits for a writer. With the old journal the
    HUD's four-second poll got "database is locked" while the worker was still
    committing to a slow disk (run 020631). synchronous stays FULL: a used-up
    one-time approval must still be used up after a power cut.
    """
    conn = sqlite3.connect(_DB_PATH, timeout=BUSY_S)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute(f"PRAGMA busy_timeout={int(BUSY_S * 1000)}")
        if conn.execute("PRAGMA journal_mode").fetchone()[0] != "wal":      # once: the file remembers
            try:
                conn.execute("PRAGMA journal_mode=WAL")
            except sqlite3.OperationalError:
                pass        # another connection is changing it now. SQLite does not wait for that.
        conn.execute("PRAGMA synchronous=FULL")
    except BaseException:
        conn.close()
        raise
    return conn


def init_db() -> None:
    """Create the tasks table if it doesn't exist. Idempotent; safe at import."""
    conn = _connect()
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS tasks (
                id          TEXT PRIMARY KEY,
                title       TEXT NOT NULL,
                actions     TEXT NOT NULL,          -- JSON-encoded list of action payloads
                status      TEXT NOT NULL,
                result      TEXT,
                attempts    INTEGER NOT NULL DEFAULT 0,
                user        TEXT NOT NULL DEFAULT 'KAUSTAV',
                reported    INTEGER NOT NULL DEFAULT 0,
                approved    INTEGER NOT NULL DEFAULT 0,
                created_at  TEXT,
                started_at  TEXT,
                finished_at TEXT
            )
            """
        )
        # Phase 4 item 5: migrate pre-existing databases. `approved=1` means the
        # owner authorised this task's CONFIRM-tier steps to run unattended.
        try:
            conn.execute("ALTER TABLE tasks ADD COLUMN approved INTEGER NOT NULL DEFAULT 0")
        except sqlite3.OperationalError:
            pass  # column already exists
        # M4A, the checkpoint of a plan: how many of `actions` are finished, how many were
        # finished before `actions` was cut down to the rest, what they said, and the step
        # that is under way.
        for column in ("done_steps INTEGER NOT NULL DEFAULT 0", "step_base INTEGER NOT NULL DEFAULT 0",
                       "step_state TEXT NOT NULL DEFAULT ''", "step_log TEXT NOT NULL DEFAULT '[]'"):
            try:
                conn.execute(f"ALTER TABLE tasks ADD COLUMN {column}")
            except sqlite3.OperationalError:
                pass  # column already exists
        conn.commit()
    finally:
        conn.close()


def _row_to_dict(row: sqlite3.Row) -> dict:
    d = dict(row)
    for key in ("actions", "step_log"):
        try:
            d[key] = json.loads(d.get(key) or "[]")
        except (json.JSONDecodeError, TypeError):
            d[key] = []
    return d


def enqueue(title: str, actions: list[dict], user: str = "KAUSTAV", *,
            approved: bool = False) -> str:
    """
    Add a new goal to the queue. `actions` is a list of action payloads, e.g.
    [{"action_type": "web_search", "target": "AI papers this week"}].
    `approved`: he has just asked for the FIRST step himself, at the desk. As after an
    "approve task", that covers one run of that one step.
    Returns the new task id.
    """
    tid = uuid.uuid4().hex[:12]
    conn = _connect()
    try:
        conn.execute(
            "INSERT INTO tasks (id, title, actions, status, user, created_at, approved) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                tid,
                str(title)[:300],
                json.dumps(actions or []),
                PENDING,
                user,
                datetime.datetime.now().isoformat(),
                1 if approved else 0,
            ),
        )
        conn.commit()
    finally:
        conn.close()
    print(f"[TASK_QUEUE] Enqueued task {tid}: {title}", flush=True)
    _changed()
    _tell_worker(_on_work)
    return tid


def claim_next_pending() -> dict | None:
    """
    Atomically claim the oldest pending task and mark it RUNNING.
    Returns the task dict (with `actions` decoded) or None if the queue is empty.
    BEGIN IMMEDIATE guards against a second worker grabbing the same row.
    """
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        while True:
            row = conn.execute(
                "SELECT * FROM tasks WHERE status = ? ORDER BY created_at ASC LIMIT 1",
                (PENDING,),
            ).fetchone()
            if row is None:
                conn.commit()
                return None
            tid = row["id"]
            # Phase 4 item 10: dead-letter a poison task instead of re-serving
            # it forever (attempts increments on every claim, so >= MAX means
            # it already ran/crashed that many times).
            if (row["attempts"] or 0) >= MAX_ATTEMPTS:
                conn.execute(
                    "UPDATE tasks SET status = ?, result = ?, finished_at = ?, reported = 0 WHERE id = ?",
                    (
                        FAILED,
                        f"Dead-lettered after {row['attempts']} attempts — the task kept "
                        f"crashing or being interrupted (crash-loop guard).",
                        datetime.datetime.now().isoformat(),
                        tid,
                    ),
                )
                print(f"[TASK_QUEUE] ☠ Task {tid} dead-lettered after {row['attempts']} attempts.", flush=True)
                continue  # look at the next-oldest pending task
            conn.execute(
                "UPDATE tasks SET status = ?, started_at = ?, attempts = attempts + 1 WHERE id = ?",
                (RUNNING, datetime.datetime.now().isoformat(), tid),
            )
            conn.commit()
            _changed()
            task = _row_to_dict(row)
            task["status"] = RUNNING
            task["attempts"] = (row["attempts"] or 0) + 1
            return task
    finally:
        conn.close()


def _update(sql: str, params: tuple) -> bool:
    """One statement, one transaction. Did it change a row?"""
    conn = _connect()
    try:
        cur = conn.execute(sql, params)
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def _finish(tid: str, status: str, result: str) -> bool:
    """False: he cancelled it meanwhile, and cancelled it stays."""
    ok = _update(
        "UPDATE tasks SET status = ?, result = ?, finished_at = ?, reported = 0, step_state = '' "
        "WHERE id = ? AND status != ?",
        (status, (result or "")[:4000], datetime.datetime.now().isoformat(), tid, CANCELLED))
    if ok:
        _changed()
    return ok


def mark_done(tid: str, result: str) -> bool:
    return _finish(tid, DONE, result)


def mark_failed(tid: str, error: str) -> bool:
    return _finish(tid, FAILED, error)


def mark_needs_confirmation(tid: str, note: str) -> bool:
    return _finish(tid, NEEDS_CONFIRMATION, note)


def begin_step(tid: str, index: int, spend_approval: bool = False) -> bool:
    """Write down that step `index` is about to run. False = it must not: the task was
    cancelled, the step is not the next one, or the approval is not there (any more).

    `spend_approval` takes the approval in the same statement. If the power goes one moment
    later, the approval is gone and the step is not repeated without asking him."""
    if spend_approval:
        return _update(
            "UPDATE tasks SET step_state = ?, approved = 0 "
            "WHERE id = ? AND status = ? AND done_steps = ? AND approved = 1",
            (EXECUTING_APPROVED, tid, RUNNING, index))
    return _update(
        "UPDATE tasks SET step_state = ? WHERE id = ? AND status = ? AND done_steps = ?",
        (EXECUTING, tid, RUNNING, index))


def finish_step(tid: str, index: int, log: list[str]) -> bool:
    """Step `index` is over and never runs again. `log` is what all steps have said so far.
    An approval was for this step: one that it did not need is not left over for the next.
    False = the task was cancelled while it ran."""
    return _update(
        "UPDATE tasks SET done_steps = ?, step_state = '', step_log = ?, approved = 0 "
        "WHERE id = ? AND status = ? AND done_steps = ?",
        (index + 1, json.dumps([str(line) for line in log]), tid, RUNNING, index))


def note_cancelled(tid: str, note: str) -> bool:
    """How far a cancelled task had got."""
    return _update("UPDATE tasks SET result = ? WHERE id = ? AND status = ?",
                   ((note or "")[:4000], tid, CANCELLED))


def set_remaining_actions(tid: str, actions: list[dict]) -> None:
    """Phase 4 item 5: replace a task's action list with only its UNEXECUTED
    steps (called when the worker pauses at a CONFIRM-tier step). An approved
    resume then re-runs nothing that already succeeded — the idempotency gap
    the audit flagged."""
    # The finished ones move to `step_base`, so step 3 of 4 is still step 3 when it resumes.
    _update("UPDATE tasks SET actions = ?, step_base = step_base + done_steps, done_steps = 0 "
            "WHERE id = ?", (json.dumps(actions or []), tid))


def clear_approval(tid: str) -> None:
    """Withdraw a task's authorisation. Called whenever the worker pauses.

    Review finding C1: `approved` is per-TASK, so one "approve task ab12cd34"
    used to authorise every LATER CONFIRM step in the same plan — steps the
    owner was never shown. The worker now honours an approval for the single
    step it paused on, and clears it again the moment it pauses on the next one,
    so the flag can never outlive the thing it was granted for.
    """
    conn = _connect()
    try:
        conn.execute("UPDATE tasks SET approved = 0 WHERE id = ?", (tid,))
        conn.commit()
    finally:
        conn.close()


def approve_task(tid: str) -> bool:
    """Phase 4 item 5: owner authorised a paused task's CONFIRM-tier steps.
    Flips needs_confirmation → pending with approved=1 and resets the attempt
    counter (the pause attempts shouldn't count against the dead-letter cap).
    Returns True if a task was resumed."""
    conn = _connect()
    try:
        cur = conn.execute(
            "UPDATE tasks SET status = ?, approved = 1, attempts = 0, step_state = '' "
            "WHERE id = ? AND status = ?",
            (PENDING, tid, NEEDS_CONFIRMATION),
        )
        conn.commit()
        if cur.rowcount > 0:
            print(f"[TASK_QUEUE] ✅ Task {tid} approved — re-queued with authorisation.", flush=True)
            _changed()
            _tell_worker(_on_work)
        return cur.rowcount > 0
    finally:
        conn.close()


def find_awaiting_confirmation(prefix: str | None = None) -> list[dict]:
    """Tasks paused on a CONFIRM step. With a prefix, match ids starting with it
    (lets the owner type the short id from the report message)."""
    conn = _connect()
    try:
        if prefix:
            rows = conn.execute(
                "SELECT * FROM tasks WHERE status = ? AND id LIKE ? ORDER BY finished_at ASC",
                (NEEDS_CONFIRMATION, prefix + "%"),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM tasks WHERE status = ? ORDER BY finished_at ASC",
                (NEEDS_CONFIRMATION,),
            ).fetchall()
        return [_row_to_dict(r) for r in rows]
    finally:
        conn.close()


def find_open(prefix: str | None = None) -> list[dict]:
    """Every task that can still be cancelled: waiting for him first, then running, then the
    queue in its order. With a prefix, ids starting with it."""
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM tasks WHERE status IN (?, ?, ?) AND id LIKE ? "
            "ORDER BY CASE status WHEN ? THEN 0 WHEN ? THEN 1 ELSE 2 END, created_at",
            (PENDING, RUNNING, NEEDS_CONFIRMATION, (prefix or "") + "%", NEEDS_CONFIRMATION, RUNNING),
        ).fetchall()
        return [_row_to_dict(r) for r in rows]
    finally:
        conn.close()


def get_unreported_finished(user: str | None = None) -> list[dict]:
    """Finished tasks (done/failed/needs_confirmation) not yet surfaced to the user."""
    conn = _connect()
    try:
        q = (
            f"SELECT * FROM tasks WHERE reported = 0 AND status IN "
            f"({','.join('?' * len(_FINISHED))})"
        )
        params: list = list(_FINISHED)
        if user is not None:
            q += " AND user = ?"
            params.append(user)
        q += " ORDER BY finished_at ASC"
        rows = conn.execute(q, params).fetchall()
        return [_row_to_dict(r) for r in rows]
    finally:
        conn.close()


def mark_reported(tid: str) -> None:
    conn = _connect()
    try:
        conn.execute("UPDATE tasks SET reported = 1 WHERE id = ?", (tid,))
        conn.commit()
    finally:
        conn.close()


def list_tasks(status: str | None = None, limit: int = 50) -> list[dict]:
    conn = _connect()
    try:
        if status:
            rows = conn.execute(
                "SELECT * FROM tasks WHERE status = ? ORDER BY created_at DESC LIMIT ?",
                (status, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM tasks ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        # The log of a plan is for resuming it; what it came to is in `result`.
        return [{k: v for k, v in _row_to_dict(r).items() if k != "step_log"} for r in rows]
    finally:
        conn.close()


def open_tasks(user: str, limit: int = 20) -> list[dict]:
    """What `user` still has open, as {"title", "due", "status"}: waiting for his approval
    first, then running, then the queue in its order. A task has no due time. Its actions and
    results are not read, because this list goes to his phone."""
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT title, status FROM tasks WHERE user = ? AND status IN (?, ?, ?) "
            "ORDER BY CASE status WHEN ? THEN 0 WHEN ? THEN 1 ELSE 2 END, created_at LIMIT ?",
            (user, PENDING, RUNNING, NEEDS_CONFIRMATION, NEEDS_CONFIRMATION, RUNNING, limit),
        ).fetchall()
        return [{"title": r["title"], "due": "", "status": r["status"]} for r in rows]
    finally:
        conn.close()


def cancel(tid: str) -> bool:
    """
    Cancel an in-flight task. Returns True if it was cancelled.
    Covers pending, running, and needs_confirmation (matches the HUD's cancel control) —
    a task awaiting authorisation can be dismissed too.
    """
    conn = _connect()
    try:
        cur = conn.execute(
            "UPDATE tasks SET status = ?, finished_at = ?, approved = 0 "
            "WHERE id = ? AND status IN (?, ?, ?)",
            (CANCELLED, datetime.datetime.now().isoformat(), tid, PENDING, RUNNING, NEEDS_CONFIRMATION),
        )
        conn.commit()
        if cur.rowcount > 0:
            _changed()
            _tell_worker(_on_cancel, tid)        # the step that is running stops now, not later
        return cur.rowcount > 0
    finally:
        conn.close()


def status_counts() -> dict:
    """Return {status: count} across the whole queue (for HUD + voice summaries)."""
    conn = _connect()
    try:
        rows = conn.execute("SELECT status, COUNT(*) AS n FROM tasks GROUP BY status").fetchall()
        return {r["status"]: r["n"] for r in rows}
    finally:
        conn.close()


def spoken_status_report() -> str:
    """
    Build a natural, J.A.R.V.I.S.-style spoken summary of the live background queue.
    Reads RUNNING + PENDING tasks (and a nod to recent completions) from jarvis_tasks.db.
    """
    conn = _connect()
    try:
        running = conn.execute(
            "SELECT title FROM tasks WHERE status = ? ORDER BY started_at ASC", (RUNNING,)
        ).fetchall()
        pending = conn.execute(
            "SELECT title FROM tasks WHERE status = ? ORDER BY created_at ASC", (PENDING,)
        ).fetchall()
        done_today = conn.execute(
            "SELECT COUNT(*) AS n FROM tasks WHERE status = ?", (DONE,)
        ).fetchone()["n"]
    finally:
        conn.close()

    if not running and not pending:
        if done_today:
            return f"Nothing in progress at the moment, Sir. I've completed {done_today} task{'s' if done_today != 1 else ''} so far."
        return "Nothing in the queue right now, Sir. Standing by for orders."

    parts: list[str] = []
    if running:
        first = running[0]["title"]
        if len(running) == 1:
            parts.append(f"I'm currently working on {first}")
        else:
            parts.append(f"I'm currently working on {first}, with {len(running) - 1} other task{'s' if len(running) - 1 != 1 else ''} running")
    if pending:
        n = len(pending)
        # Name the next one for a touch of specificity, like the real J.A.R.V.I.S.
        nxt = pending[0]["title"]
        if n == 1:
            parts.append(f"and I have one more queued: {nxt}")
        else:
            parts.append(f"and I have {n} more queued, starting with {nxt}")

    return ", ".join(parts).strip() + ", Sir."


def requeue_stuck_running() -> int:
    """
    On startup, any task left RUNNING (the server died mid-execution) goes on behind its last
    finished step. Unless the step that was under way may have done something: nobody knows
    whether the message went out, so that task waits for him instead (`NEEDS_RECONFIRM`),
    and the approval it had is not used again. Returns the number of tasks recovered.
    """
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        rows = [_row_to_dict(r) for r in conn.execute(
            "SELECT * FROM tasks WHERE status = ?", (RUNNING,)).fetchall()]
        for t in rows:
            rest = t["actions"][t["done_steps"]:]
            under_way = rest[0] if rest and t["step_state"] else None
            atype = str(under_way.get("action_type", "")).strip() if isinstance(under_way, dict) else ""
            if under_way is None or (t["step_state"] == EXECUTING and atype in REPEAT_SAFE):
                conn.execute("UPDATE tasks SET status = ?, step_state = '' WHERE id = ?",
                             (PENDING, t["id"]))
                continue
            at = t["step_base"] + t["done_steps"]
            note = "\n".join([*t["step_log"], (
                f"step {at + 1} [{atype or 'unknown'}]: interrupted by a restart. It may have happened "
                f"already, so it was not repeated.")])
            conn.execute(
                "UPDATE tasks SET status = ?, step_state = ?, approved = 0, actions = ?, step_base = ?, "
                "done_steps = 0, result = ?, finished_at = ?, reported = 0 WHERE id = ?",
                (NEEDS_CONFIRMATION, NEEDS_RECONFIRM, json.dumps(rest), at, note[:4000],
                 datetime.datetime.now().isoformat(), t["id"]))
        conn.commit()
        return len(rows)
    finally:
        conn.close()


# Initialise the table immediately when the module is imported.
init_db()
