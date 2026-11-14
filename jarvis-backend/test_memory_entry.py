"""WP-2.9 harness - memory contract adapter + MEMORY_WRITE event.

Temp store only, no network, no LLM, no embedding model. The real
jarvis_longterm.db is never opened for write.
"""
import modules.utf8_stdout  # noqa: F401

import asyncio
import hashlib
import sqlite3
import sys
import tempfile
import time
import traceback
from pathlib import Path

import memory
import memory_manager as mm
from modules import memory_crypto as mc
from modules.contracts import Ev, MemoryEntry
from modules.event_bus import EventBus, set_bus

_passed = 0
_total = 0


def check(cond, label):
    global _passed, _total
    _total += 1
    if cond:
        _passed += 1
    else:
        print(f"  FAILED: {label}")


def _fail_group(name):
    global _total
    _total += 1
    print(f"  FAILED: {name} raised")
    traceback.print_exc(file=sys.stdout)


def _schema(db):
    conn = sqlite3.connect(db)
    try:
        return conn.execute("SELECT type,name,sql FROM sqlite_master ORDER BY name").fetchall()
    finally:
        conn.close()


def _digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def run_store(tmp):
    db = str(Path(tmp) / "t.db")
    real = mm._DB_PATH
    mm._DB_PATH = db
    try:
        mm._init_db()
        secret_k = "Sir keeps his passport in the blue drawer"
        secret_m = "Mousumi prefers window seats"
        check(mm.add_memory(secret_k, "Preference", "KAUSTAV"), "write kaustav row")
        check(mm.add_memory(secret_m, "Fact", "MOUSUMI"), "write mousumi row")

        before_schema, before_hash = _schema(db), _digest(db)

        rows = mm.get_full_profile("KAUSTAV")
        e = mm.to_entry(rows[0])
        check(isinstance(e, MemoryEntry), "to_entry returns MemoryEntry")
        check(e.content == secret_k and e.tier == "fact" and e.category == "Preference",
              "to_entry maps content/tier/category from decrypted row")
        check(e.source == "desk" and e.expires_ts is None and e.created_ts > 0,
              "to_entry source/created set, durable has no expiry")

        k = list(mm.iter_entries("KAUSTAV", "fact"))
        m = list(mm.iter_entries("MOUSUMI", "fact"))
        check([x.content for x in k] == [secret_k], "iter_entries yields kaustav rows")
        check([x.content for x in m] == [secret_m], "iter_entries isolates users")
        check(all(x.user == "KAUSTAV" for x in k), "entry.user set")
        check(list(mm.iter_entries("NOBODY", "fact")) == [], "unknown user yields nothing")
        check(list(mm.iter_entries("KAUSTAV", "episodic")) == [], "unserved tier yields nothing")
        check(list(mm.iter_entries("KAUSTAV", "digest")) == [], "digest tier with no table is empty")

        conn = sqlite3.connect(db)
        raw = conn.execute("SELECT content FROM memories").fetchall()
        conn.close()
        if mc.keys_ready():
            check(all(mc.is_encrypted(r[0]) for r in raw), "on-disk content stays encrypted")
            check(all(x.sealed for x in k), "entry.sealed reflects ciphertext at rest")
            check(secret_k.encode() not in Path(db).read_bytes(), "plaintext not in db bytes")
        else:
            check(True, "no key set on this machine: encryption check n/a")
            check(True, "no key set on this machine: sealed check n/a")
            check(True, "no key set on this machine: plaintext check n/a")
        check(_schema(db) == before_schema, "schema unchanged after adapter use")
        check(_digest(db) == before_hash, "db file byte-identical after adapter use")

        # time-bound categories: adapter layer only
        now = time.time()
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now - 3 * 3600))

        def row(i, cat, content):
            return {"id": i, "category": cat, "content": content,
                    "timestamp": stamp, "source": "desk"}

        loc = mm.to_entry(row(9, "Location", "at the office"))
        mood = mm.to_entry(row(10, "mood", "tired"))
        avail = mm.to_entry(row(11, "Availability", "in a meeting"))
        pref = mm.to_entry(row(12, "Preference", "dark mode"))
        check(loc.expires_ts is not None and loc.expires_ts > loc.created_ts,
              "location gets expires_ts")
        check(mood.expires_ts is not None and avail.expires_ts is not None,
              "mood/availability get expires_ts")
        check(pref.expires_ts is None, "durable category has no expires_ts")
        check(mood.live(now) is False and loc.live(now) is True,
              "mood (2h ttl, 3h old) expired, location (6h) live")

        orig = mm.iter_entries
        try:
            mm.iter_entries = lambda user="KAUSTAV", tier="fact": iter([loc, mood, pref])
            live = mm.recall_live_entries("KAUSTAV", "fact", now=now)
        finally:
            mm.iter_entries = orig
        check([x.id for x in live] == [loc.id, pref.id],
              "recall_live_entries drops the expired entry")
        check(len(mm.recall_live_entries("KAUSTAV")) == 1, "recall_live_entries over real rows")
        check(_digest(db) == before_hash, "still byte-identical after recall helper")

        # digest tier reads the existing session_digest table
        conn = sqlite3.connect(db)
        conn.execute("CREATE TABLE IF NOT EXISTS session_digest "
                     "(user TEXT PRIMARY KEY, digest TEXT, timestamp TEXT)")
        stored = "They were debugging the gesture daemon."
        if mc.keys_ready():
            stored = mc.encrypt_field(stored, "session_digest", "digest")
        conn.execute("INSERT INTO session_digest VALUES (?,?,?)",
                     ("KAUSTAV", stored, "2026-01-01T10:00:00"))
        conn.commit()
        conn.close()
        d = list(mm.iter_entries("KAUSTAV", "digest"))
        check(len(d) == 1 and d[0].tier == "digest" and "gesture daemon" in d[0].content,
              "digest tier decrypts via the existing table")
    finally:
        mm._DB_PATH = real


def run_events():
    secret = "SUPER-SECRET-PLAINTEXT-9137"

    async def scenario():
        loop = asyncio.get_running_loop()
        bus = EventBus(loop)
        set_bus(bus)
        got = []
        bus.subscribe(Ev.MEMORY_WRITE, lambda evt: got.append(evt), name="t")
        memory.clear_working_memory()
        await asyncio.to_thread(memory.add_to_working_memory, "user", secret)
        await asyncio.sleep(0.2)
        check(len(got) == 1, "MEMORY_WRITE published once (off-loop writer)")
        if got:
            evt = got[0]
            check(evt.payload == {"tier": "working", "role": "user", "chars": len(secret)},
                  "payload is exactly {tier, role, chars}")
            check(secret not in evt.model_dump_json() and secret not in repr(evt),
                  "plaintext absent from serialised event")
        check(memory.get_working_memory()[-1]["content"] == secret, "write itself landed")

    asyncio.run(scenario())

    # loop no longer running: silent no-op, write still lands
    memory.clear_working_memory()
    try:
        memory.add_to_working_memory("user", "after loop closed")
        ok = True
    except Exception:  # noqa: BLE001
        ok = False
    check(ok and memory.get_working_memory()[-1]["content"] == "after loop closed",
          "stopped loop: no-op, write intact")

    class Boom:
        _loop = None

        def publish_threadsafe(self, evt):
            raise RuntimeError("bus exploded")

    set_bus(Boom())
    memory.clear_working_memory()
    try:
        memory.add_to_working_memory("assistant", "still written")
        ok = True
    except Exception:  # noqa: BLE001
        ok = False
    check(ok and memory.get_working_memory()[-1]["content"] == "still written",
          "publish failure does not break the write")

    set_bus(None)
    memory.clear_working_memory()
    try:
        memory.add_to_working_memory("user", "no bus")
        ok = True
    except Exception:  # noqa: BLE001
        ok = False
    check(ok and len(memory.get_working_memory()) == 1, "no bus: silent no-op")
    check(type(memory._wm_lock).__name__ == "RLock", "working-memory RLock preserved")
    memory.clear_working_memory()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        try:
            run_store(tmp)
        except Exception:  # noqa: BLE001
            _fail_group("store group")
    try:
        run_events()
    except Exception:  # noqa: BLE001
        _fail_group("events group")
    set_bus(None)
    print(f"{_passed}/{_total} passed.")
    sys.exit(0 if _passed == _total else 1)
