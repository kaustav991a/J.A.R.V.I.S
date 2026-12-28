import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_m2d_seal_legacy.py - the tool that seals the old plain rows of `chat_turns` (M2D, task 2).

What is proved here:

  * without --apply it counts and writes nothing;
  * --apply seals the plain rows and no others, and a second run finds nothing to do;
  * no key, a short one, or one that is not the gateway's: nothing is written;
  * a row is opened again before it is written, and a row that changed meanwhile is left alone;
  * it prints counts and no word of a row, and nothing in the gateway or the desk starts it.

Real: the tool, its SQL (on an SQLite database in memory), desk_sync, fact_seal, and the gateway
that reads the rows back. Not real: Postgres. No network, no .env, no row in logs/.

Run: venv\\Scripts\\python.exe test_m2d_seal_legacy.py
"""
import contextlib
import importlib.util
import io
import os
import re
import sqlite3
import subprocess
import sys
import traceback

import test_m2b_desk_sync as sync        # first: it isolates .env and logs/, and has the cloud rig

cg, ds, rig, Cloud, OWNER_ID = sync.cg, sync.ds, sync.rig, sync.Cloud, sync.OWNER_ID
TOOL = rig.HERE / "tools" / "seal_legacy_chat_turns.py"
KEY = "a key only for this harness, not a real one"
PLAIN = [("user", "any mail from the landlord"), ("assistant", "One, Sir. Mr Quillfeather wants 41,500 by Friday."),
         ("user", "শেষ লাইন: সব ঠিক আছে।"), ("assistant", "Two lines.\n\tAnd \"quotes\", 100% of them; DROP TABLE x --"),
         ("user", "[sent a photo] whose parcel is this")]
WORDS = ("landlord", "quillfeather", "41,500", "শেষ", "two lines", "parcel", "drop table")
_checks = 0
_fails: list[str] = []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}", file=sys.__stdout__)


def load():
    spec = importlib.util.spec_from_file_location("seal_legacy_chat_turns", TOOL)
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    return tool


class Cursor:
    def __init__(self, conn):
        self.conn, self.cur = conn, conn.db.cursor()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.cur.close()

    def execute(self, sql, params=()):
        if not sql.startswith("SELECT"):
            if self.conn.read_only:
                raise sqlite3.OperationalError("read-only transaction")
            self.conn.writes += 1
            self.conn.before_write(self.conn.writes)
        self.cur.execute(sql.replace("%s", "?"), params)

    def fetchone(self):
        return self.cur.fetchone()

    def fetchall(self):
        got = self.cur.fetchall()
        self.conn.batches.append(len(got))
        return got

    @property
    def rowcount(self):
        return self.cur.rowcount


class Postgres:
    """psycopg's connection, as far as the tool uses it, on SQLite."""

    def __init__(self, turns=PLAIN, key=KEY):
        self.db = sqlite3.connect(":memory:")
        self.db.execute("CREATE TABLE chat_turns (id INTEGER PRIMARY KEY, chat_id INTEGER, role TEXT, content TEXT)")
        self.read_only, self.writes, self.commits, self.closed, self.batches = False, 0, 0, 0, []
        self.before_write = lambda n: None
        for role, text in turns:
            self.add(role, text)
        if key:                                  # what the gateway has sealed since
            ds.configure(key)
            self.add("assistant", ds.seal_text("Down to twenty percent, Sir."))
        self.db.commit()

    def add(self, role, text):
        self.db.execute("INSERT INTO chat_turns (chat_id, role, content) VALUES (?, ?, ?)", (OWNER_ID, role, text))

    def cursor(self):
        return Cursor(self)

    def commit(self):
        self.commits += 1
        self.db.commit()

    def rollback(self):
        self.db.rollback()

    def close(self):
        self.closed += 1

    def table(self):
        return self.db.execute("SELECT id, chat_id, role, content FROM chat_turns ORDER BY id").fetchall()


def run(pg, *args, env=None):
    """One run of the tool. Returns (exit code, its counts, everything it printed)."""
    was, out = dict(os.environ), io.StringIO()
    for name in ("SYNC_SEAL_KEY", "BRIDGE_SECRET", sync.FLAG):
        os.environ.pop(name, None)
    os.environ.update({"DATABASE_URL": "postgres://harness", **({"SYNC_SEAL_KEY": KEY} if env is None else env)})
    ds.reset_state()                             # as in a new process
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                code = load().main(list(args), connect=lambda: pg)
            except SystemExit as e:
                code = e.code
    finally:
        os.environ.clear()
        os.environ.update(was)
    text = out.getvalue()
    said = [w for w in (*WORDS, "twenty percent", KEY, "sealed1:", "postgres://") if w in text.lower()]
    check(said == [], f"{args}: it prints no word of a row, no key and no address ({said})")
    return code, {k: int(v) for k, v in re.findall(r"^(\w+): (\d+)$", text, re.M)}, text


def t_a_dry_run_is_the_default():
    for args in ((), ("--dry-run",)):
        pg = Postgres()
        before = pg.table()
        code, n, text = run(pg, *args)
        check(code == 0 and n == {"scanned": 6, "already_sealed": 1, "would_seal": 5, "errors": 0}, f"{args}: the counts ({code}, {n})")
        check(pg.table() == before and (pg.writes, pg.commits) == (0, 0), f"{args}: nothing is written")
        check(pg.read_only is True and pg.closed == 1, f"{args}: the connection could not have, and it is closed")
        check("dry run" in text and "opens the newest sealed row" in text, f"{args}: it says so, and that the key fits")


def t_a_dry_run_needs_no_key():
    for env, why in (({}, "not set"), ({"SYNC_SEAL_KEY": "short"}, "shorter than 16"), ({"SYNC_SEAL_KEY": KEY + "x"}, "not the gateway's")):
        pg = Postgres()
        code, n, text = run(pg, env=env)
        check(code == 0 and n["would_seal"] == 5 and n["already_sealed"] == 1 and why in text, f"it counts, and says what is wrong: {why} ({n})")


def t_apply():
    pg = Postgres([*PLAIN, ("assistant", ""), ("assistant", " \n")])
    before = pg.table()
    code, n, _ = run(pg, "--apply")
    check(code == 0 and n == {"scanned": 8, "already_sealed": 1, "sealed": 5, "errors": 0, "empty": 2}, f"the counts ({code}, {n})")
    after = pg.table()
    check([r[:3] for r in after] == [r[:3] for r in before], "every row keeps its id, its chat and its role")
    check(all(r[3].startswith("sealed1:") or not r[3].strip() for r in after), "no text is left")
    ds.configure(KEY)
    check([ds.open_text(r[3]) for r in after[:5]] == [t for _, t in PLAIN], "and each one opens to what it was, to the letter")
    check(after[5:] == before[5:], "an empty row and a sealed one are as they were")

    pg.writes = 0
    code, n, _ = run(pg, "--apply")
    check(code == 0 and (n["sealed"], n["already_sealed"], pg.writes) == (0, 6, 0) and pg.table() == after, f"a second run has nothing to do ({n})")


def t_the_gateway_reads_them():
    pg = Postgres()
    run(pg, "--apply")
    db = sync.Database()
    db.turns = [r[1:] for r in pg.table()]
    with Cloud(db, secret=KEY) as c:
        c.telegram("go on")
        check(all(t in c.prompt() for _, t in PLAIN) and "sealed1:" not in c.prompt(), "after it the gateway still has the conversation")


def t_no_key_no_write():
    for name, args, env, why in (
            ("no key", (), {}, "SYNC_SEAL_KEY is not set"),
            ("only the bridge secret, and no leave to use it", (), {"BRIDGE_SECRET": KEY}, "SYNC_SEAL_KEY is not set"),
            ("a short key", (), {"SYNC_SEAL_KEY": "short"}, "shorter than 16"),
            ("a short key and a good bridge secret", ("--allow-bridge-secret",), {"SYNC_SEAL_KEY": "short", "BRIDGE_SECRET": KEY}, "shorter than 16"),
            ("leave, and no bridge secret", ("--allow-bridge-secret",), {}, "neither"),
            ("the switch is off", (), {"SYNC_SEAL_KEY": KEY, sync.FLAG: "false"}, "switched off"),
            ("a key with a typing mistake", (), {"SYNC_SEAL_KEY": KEY + "x"}, "not the gateway's")):
        pg = Postgres()
        before = pg.table()
        code, n, text = run(pg, "--apply", *args, env=env)
        check(code == 2 and "refused" in text and why in text, f"{name}: refused, and why ({code}, {text!r})")
        check(pg.table() == before and pg.writes == 0 and n == {}, f"{name}: 0 rows written")
        check(pg.closed == ("typing" in name), f"{name}: the database is not even asked, unless the key has to be tried on it")
    pg = Postgres(key=None)
    code, _, text = run(pg, "--apply")
    check(code == 2 and pg.writes == 0 and "no sealed row yet" in text, "no row of the gateway's to try the key on: refused")
    pg = Postgres()
    code, n, _ = run(pg, "--apply", "--allow-bridge-secret", env={"BRIDGE_SECRET": KEY})
    check(code == 0 and n["sealed"] == 5, f"the bridge secret, when it is allowed in so many words ({n})")
    code, _, text = run(Postgres(), "--apply", "--dry-run")
    check(code == 2 and "not allowed with" in text, "both modes at once are refused")
    code, _, text = run(Postgres(), "--apply", env={"SYNC_SEAL_KEY": KEY, "DATABASE_URL": ""})
    check(code == 2 and "DATABASE_URL is not set" in text, "no database")


def t_a_seal_that_does_not_open():
    real = ds.open_text, ds.seal_text
    for name, fake in (("opens to something else", ("open_text", lambda t: real[0](t) if "twenty" in str(real[0](t)) else "x")),
                       ("cannot be made", ("seal_text", lambda t: None)),
                       ("comes back as text", ("seal_text", lambda t: t))):
        pg = Postgres()
        before = pg.table()
        setattr(ds, *fake)
        try:
            code, n, _ = run(pg, "--apply")
        finally:
            ds.open_text, ds.seal_text = real
        check(code == 1 and (n["sealed"], n["errors"]) == (0, 5), f"a seal that {name}: every row is an error ({code}, {n})")
        check(pg.table() == before and pg.writes == 0, f"a seal that {name}: and none is written")


def t_batches():
    many = [("user", f"line {i}") for i in range(23)]
    pg = Postgres(many)
    code, n, _ = run(pg, "--apply", "--batch-size", "5")
    check(code == 0 and n["sealed"] == 23 and n["scanned"] == 24, f"all of them ({n})")
    check(max(pg.batches) == 5 and pg.commits == 5, f"five at a time ({pg.batches}, {pg.commits})")
    for size in ("0", "501", "-1"):
        code, _, _ = run(Postgres(), "--batch-size", size)
        check(code == 2, f"a batch of {size} is refused")

    pg = Postgres(many)

    def breaks(n):
        if n == 8:
            raise sqlite3.OperationalError("server closed the connection: line 7")
    pg.before_write = breaks
    code, n, text = run(pg, "--apply", "--batch-size", "5")
    left = sum(not r[3].startswith("sealed1:") for r in pg.table())
    check(code == 1 and (n["sealed"], n["errors"], left) == (5, 5, 18), f"it breaks in the second batch: the first is kept, the second undone ({n}, {left} left)")
    check("OperationalError" in text and "line 7" not in text, "the kind of error, and not its words")
    pg.before_write = lambda n: None
    code, n, _ = run(pg, "--apply", "--batch-size", "5")
    check(code == 0 and (n["sealed"], n["already_sealed"]) == (18, 6), f"and the next run does the rest ({n})")


def t_a_gateway_at_work():
    """The gateway goes on writing while it runs."""
    pg = Postgres()

    def meanwhile(n):
        if n == 1:
            pg.add("user", "a new one")
            pg.db.execute("UPDATE chat_turns SET content = 'changed since' WHERE id = 2")
    pg.before_write = meanwhile
    code, n, _ = run(pg, "--apply")
    rows = {r[0]: r[3] for r in pg.table()}
    check(rows[2] == "changed since" and (n["sealed"], n["errors"], code) == (4, 1, 1), f"a row that changed since is left alone and counted ({n})")
    check(rows[7] == "a new one" and n["scanned"] == 6, "a row that came later waits for the next run")


def t_a_database_that_fails():
    def refuses():
        raise OSError("could not connect to host db.example: password is wrong")
    was, out = dict(os.environ), io.StringIO()
    os.environ.update(DATABASE_URL="postgres://harness", SYNC_SEAL_KEY=KEY)
    try:
        with contextlib.redirect_stdout(out):
            code = load().main([], connect=refuses)
            no_driver = load().main([])
    finally:
        os.environ.clear()
        os.environ.update(was)
    check(code == 1 and "failed: OSError" in out.getvalue() and "db.example" not in out.getvalue(), f"it says what kind of failure ({out.getvalue()!r})")
    if importlib.util.find_spec("psycopg") is None:
        check(no_driver == 2 and "psycopg is not installed" in out.getvalue(), "without the driver it says so")


def t_nobody_starts_it():
    names = subprocess.run(["git", "grep", "-l", "seal_legacy_chat_turns", "--", "."], cwd=rig.HERE.parent, capture_output=True, text=True).stdout.split()
    allowed = {"jarvis-backend/CLOUD_GATEWAY.md", "jarvis-backend/test_m2d_seal_legacy.py", "jarvis-backend/tools/seal_legacy_chat_turns.py"}
    check(TOOL.exists() and set(names) <= allowed, f"no code and no deploy file names it ({set(names) - allowed})")
    for path in ("cloud_gateway.py", "main.py", "launcher.py", "modules/cloud_bridge.py", "../render.yaml"):
        file = rig.HERE / path
        check(not file.exists() or "seal_legacy" not in file.read_text(encoding="utf-8"), f"{path} does not name it")
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        load()
    check(out.getvalue() == "", "to import it does nothing")
    check("load_dotenv" not in TOOL.read_text(encoding="utf-8"), "it does not read .env")


if __name__ == "__main__":
    for _name, _fn in [(n, f) for n, f in list(globals().items()) if n.startswith("t_")]:
        try:
            _fn()
        except BaseException:  # noqa: BLE001 -- a raising test is one failed check
            _checks += 1
            _fails.append(_name)
            print(f"FAIL  {_name} raised")
            traceback.print_exc(file=sys.stdout)
        finally:
            ds.reset_state()
    check(str(rig._config.get_settings().jarvis_log_dir) == rig._TMP.name, "log rows go to a temp dir, not logs/")
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    sys.exit(1 if _fails else 0)
