"""Seal the plain-text rows of the gateway's `chat_turns` table. Run by hand, never by itself.

Until sprint M2C the gateway stored a phone question that the linked desk answered as plain
text, whatever the desk had read to answer it. Those rows are still there, and no column says
which they are, so this seals every plain row, in place, with the gateway's own key.

    python tools/seal_legacy_chat_turns.py              counts, writes nothing (--dry-run)
    python tools/seal_legacy_chat_turns.py --apply      seals

It reads the environment and no file:

    DATABASE_URL     the gateway's database
    SYNC_SEAL_KEY    the same value as on Render, 16 characters or more
    BRIDGE_SECRET    used only when SYNC_SEAL_KEY is unset and --allow-bridge-secret is given

THIS CANNOT BE UNDONE WITHOUT THE KEY
    A sealed row opens with that key and with nothing else. Set a dedicated SYNC_SEAL_KEY on
    Render first, because BRIDGE_SECRET is a password that gets changed.

WHAT KEEPS IT SAFE
    --apply needs a key that opens the newest row which the gateway sealed. A key with a typing
    mistake would otherwise lock every row away. No such row, no --apply.
    Each row is opened again and compared before it is written, and it is written only if it
    still holds the text that was read. A batch is one transaction. A second run finds
    nothing left to do.
    Only counts are printed. Never a word of a row, an address or a key.

Exit code: 0 done, 1 some rows were not sealed or the database failed, 2 refused to start.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import modules.utf8_stdout  # noqa: E402,F401
from modules import desk_sync  # noqa: E402

BATCH, MAX_BATCH = 100, 500


def say(line: str) -> None:
    print(line, flush=True)


def connect():
    import psycopg
    conn = psycopg.connect((os.getenv("DATABASE_URL") or "").strip(), connect_timeout=10)
    conn.prepare_threshold = None           # the pooler: see _db_conn in cloud_gateway.py
    return conn


def load_key(allow_bridge: bool) -> str:
    """Make the key, by the gateway's own rule. Returns what is wrong with it, or ""."""
    secret = (os.getenv("SYNC_SEAL_KEY") or "").strip()
    if not secret and not allow_bridge:
        return "SYNC_SEAL_KEY is not set"
    if not secret:
        secret = (os.getenv("BRIDGE_SECRET") or "").strip()
        if not secret:
            return "neither SYNC_SEAL_KEY nor BRIDGE_SECRET is set"
    if len(secret) < desk_sync.MIN_SECRET:
        return f"the key is shorter than {desk_sync.MIN_SECRET} characters"
    if not desk_sync.enabled():
        return f"{desk_sync.FLAG} is switched off"
    desk_sync.configure(secret)
    return "" if desk_sync.ready() else "the key could not be made"


def is_the_gateways(conn) -> str:
    """Does this key open what the gateway sealed last? Returns what is wrong, or ""."""
    with conn.cursor() as cur:
        cur.execute("SELECT content FROM chat_turns WHERE content LIKE %s ORDER BY id DESC LIMIT 1",
                    ("sealed1:%",))
        row = cur.fetchone()
    if row is None:
        return "there is no sealed row yet to try the key on (ask something by phone with the desk linked)"
    return "" if desk_sync.open_text(row[0]) else ("the key does not open the newest sealed row. It is not the gateway's, or "
                                                   "the gateway has sealed nothing since it got this key")


def run(conn, *, apply: bool, sealing: bool, batch: int) -> dict:
    """Go through the table once, oldest first, up to the row that was newest at the start."""
    n = {"scanned": 0, "already_sealed": 0, "sealed" if apply else "would_seal": 0, "errors": 0}
    with conn.cursor() as cur:
        cur.execute("SELECT max(id) FROM chat_turns")
        last = cur.fetchone()[0] or 0
    after = 0
    while True:
        with conn.cursor() as cur:
            cur.execute("SELECT id, content FROM chat_turns WHERE id > %s AND id <= %s ORDER BY id LIMIT %s",
                        (after, last, batch))
            rows = cur.fetchall()
        if not rows:
            conn.rollback()
            return n
        after, todo = rows[-1][0], []
        for row_id, text in rows:
            n["scanned"] += 1
            if desk_sync.is_sealed(text):
                n["already_sealed"] += 1
            elif not text.strip():
                n["empty"] = n.get("empty", 0) + 1          # nothing in it to seal
            elif not sealing:
                n["would_seal"] += 1
            else:
                sealed = desk_sync.seal_text(text)
                if sealed and desk_sync.open_text(sealed) == text:
                    todo.append((sealed, row_id, text))
                else:
                    n["errors"] += 1
        if not apply:
            n["would_seal"] += len(todo)
            conn.rollback()
            continue
        try:
            done = 0
            with conn.cursor() as cur:
                for change in todo:
                    cur.execute("UPDATE chat_turns SET content = %s WHERE id = %s AND content = %s", change)
                    done += cur.rowcount
            conn.commit()
        except Exception as e:  # noqa: BLE001 -- the whole batch is undone, and the counts stay true
            conn.rollback()
            say(f"stopped: a batch could not be written ({type(e).__name__})")
            n["errors"] += len(todo)
            return n
        n["sealed"] += done
        n["errors"] += len(todo) - done                     # changed or gone since it was read


def main(argv=None, connect=connect) -> int:
    ap = argparse.ArgumentParser(description="Seal the plain-text rows of chat_turns. Counts only, unless --apply is given.")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="count and write nothing (the default)")
    mode.add_argument("--apply", action="store_true", help="seal the rows in place; only the key can open them again")
    ap.add_argument("--allow-bridge-secret", action="store_true",
                    help="use BRIDGE_SECRET when SYNC_SEAL_KEY is unset; changing it later loses the rows")
    ap.add_argument("--batch-size", type=int, default=BATCH, help=f"rows in one transaction (1 to {MAX_BATCH})")
    args = ap.parse_args(argv)
    if not 1 <= args.batch_size <= MAX_BATCH:
        ap.error(f"--batch-size is 1 to {MAX_BATCH}")

    say("mode: apply" if args.apply else "mode: dry run, nothing is written")
    wrong = load_key(args.allow_bridge_secret)
    if args.apply and wrong:
        say(f"refused: {wrong}")
        return 2
    if not (os.getenv("DATABASE_URL") or "").strip():
        say("refused: DATABASE_URL is not set")
        return 2
    conn = None
    try:
        conn = connect()
        if not args.apply:
            conn.read_only = True           # the database itself then refuses a write
        sealing = not wrong
        wrong = wrong or is_the_gateways(conn)
        conn.rollback()
        say(f"key: {wrong or 'opens the newest sealed row'}")
        if args.apply and wrong:
            say("refused: nothing was written")
            return 2
        n = run(conn, apply=args.apply, sealing=sealing, batch=args.batch_size)
    except ImportError:
        say("refused: psycopg is not installed in this Python (see requirements-cloud.txt)")
        return 2
    except Exception as e:  # noqa: BLE001 -- the message can name the host or quote a row
        say(f"failed: {type(e).__name__}")
        return 1
    finally:
        if conn is not None:
            conn.close()
    for name, count in n.items():
        say(f"{name}: {count}")
    return 1 if n["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
