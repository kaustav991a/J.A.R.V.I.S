import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_m3b_cloud_dedup.py - the desk and the cloud do not tell him the same thing twice (Sprint M3B, task 4).

Real: modules/proactive_dedup.py, the gateway's commute and nudge ticks, its desk link, its
restore after a deploy and /health; the desk's bridge session, schedule daemon and briefing.
Not real: the wire between them (two queues), the database (a dict), Expo, Telegram, the
forecast and the model. No network, no .env, no row in logs/.

And the one thing a reminder on the phone must not do: reach anybody but him.
"""
import asyncio
import contextlib
import datetime
import json
import os
import re
import sys
import tempfile
import traceback
import types
from pathlib import Path

import test_m2b_desk_sync as sync        # first: it isolates .env and logs/, and has the cloud rig

cg, Cloud, Database = sync.cg, sync.Cloud, sync.Database
OWNER_ID, GUEST_ID, SECRET = sync.OWNER_ID, sync.GUEST_ID, sync.SECRET
from modules import cloud_bridge, telegram_bot      # noqa: E402
try:
    from modules import proactive_dedup as pd
except ImportError:                      # before M3B
    pd = None

UTC = datetime.timezone.utc
PLACE, LABEL, EVENT, TITLE = "place-of-quillfeather", "Brackenbury Street", "evt_9f3kq2", "Oncology with Dr Thistledown"
PRIVATE = ("quillfeather", "brackenbury", "evt_9f3kq2", "oncology", "thistledown", "chips", "umbrella", "birthday")
SHAPE = re.compile(r"(briefing|nudge|commute|reminder):\d{4}-\d{2}-\d{2}(:[0-9a-f]{16})?")
_checks = 0
_fails: "list[str]" = []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}", file=sys.__stdout__)


def ledger(*a, **k):
    return pd.Ledger(*a, **k) if pd is not None else None


# ── the keys ────────────────────────────────────────────────────────────────
def t_keys():
    if pd is None:
        return check(False, "there is a ledger")
    keys = [pd.key("briefing"), pd.key("nudge"), pd.key("commute", PLACE), pd.key("reminder", TITLE)]
    for k in keys:
        check(SHAPE.fullmatch(k) is not None, f"a word, a date, a hash: {k}")
        check(not any(w in k.lower() for w in PRIVATE), f"and nothing of his: {k}")
    noon = datetime.datetime(2026, 12, 29, 12, tzinfo=UTC).timestamp()
    check(pd.key("reminder", EVENT, at=noon) == pd.key("reminder", EVENT, at=noon + 3600), "one event, one key")
    check(len({pd.key("reminder", e, at=noon) for e in (EVENT, EVENT + "x")}) == 2, "two events, two keys")
    night = datetime.datetime(2026, 12, 30, 1, tzinfo=datetime.timezone(datetime.timedelta(hours=5, minutes=30)))
    check(":2026-12-29:" in pd.key("reminder", EVENT, at=night.timestamp()), "the date is the one in UTC, wherever the clock is")
    for hours in (-10, -5, 0, 5.5, 8, 13):
        zone = datetime.timezone(datetime.timedelta(hours=hours))
        at = lambda d, h, m: pd.day_key("nudge", now=datetime.datetime(2026, 12, d, h, m, tzinfo=zone))   # noqa: E731
        check(at(28, 0, 5) == at(28, 9, 0) == at(28, 23, 55), f"UTC{hours:+}: his day has one key")
        check(at(28, 21, 0) != at(29, 7, 30), f"UTC{hours:+}: and the next morning another")
    for bad in ("weather", "", "Mum's birthday"):
        with contextlib.suppress(ValueError):
            pd.key(bad)
            check(False, f"{bad!r} is not a category")
    today = datetime.datetime.now(UTC).date()
    day = lambda n: (today + datetime.timedelta(days=n)).isoformat()      # noqa: E731
    book = pd.Ledger()
    good = f"commute:{day(0)}:0123456789abcdef"
    junk = [f"briefing:{day(0)}:{TITLE}", TITLE, f"weather:{day(0)}", f"briefing:{day(-3)}", f"briefing:{day(400)}",
            f"nudge:{day(0)}\n", f"nudge:{day(0)} x", 7, None, {"a": 1}, "x" * 5000]
    check(book.merge([*junk, good, good]) == [good] and book.keys() == [good], f"only keys get in ({book.keys()})")
    for thing in (None, "nudge", 5, {"keys": []}):
        check(book.merge(thing) == [], f"{thing!r} is no list of keys")
    book.merge([f"reminder:{day(0)}:{n:016x}" for n in range(500)])
    check(len(book.keys()) == 200, f"it does not grow without end ({len(book.keys())})")
    check(book.mark(pd.key("nudge")) and not book.mark(pd.key("nudge")), "news once")


def t_the_file():
    if pd is None:
        return check(False, "there is a ledger")
    path = Path(tempfile.mkdtemp()) / "sub" / "told.json"
    pd.Ledger(path).mark(pd.key("reminder", EVENT))
    check(pd.Ledger(path).seen(pd.key("reminder", EVENT)), "after a restart it is still known")
    check(not any(w in path.read_text(encoding="utf-8").lower() for w in PRIVATE), "and the file says nothing of his")
    later = pd.Ledger(path, now=lambda: datetime.datetime.now(UTC) + datetime.timedelta(days=4))
    check(later.keys() == [], "in four days it is forgotten")
    for text in ("", "[]", "{", '{"keys": 5}', '{"keys": ["' + TITLE + '"]}'):
        path.write_text(text, encoding="utf-8")
        check(pd.Ledger(path).keys() == [], f"a damaged file is an empty one: {text[:12]!r}")
    nowhere = pd.Ledger(Path(path) / "a file is no folder" / "x.json")
    check(nowhere.mark(pd.key("nudge")), "a disk that refuses costs nothing but the memory of it")


# ── the cloud, with everything it would send recorded ───────────────────────
class Gateway(Cloud):
    def __enter__(self):
        super().__enter__()
        self.pushed, self.telegrams, self.arrives, gw = [], [], True, self

        async def push(title, body, data=None, kind="general", force=False):
            gw.pushed.append(body)
            return gw.arrives

        async def nothing(*a, **k):
            return None

        async def facts():
            return ["It is her birthday"]

        async def think(*a, **k):
            return "Hey there! It is her birthday today, Sir!"

        async def send_message(chat, text):
            gw.telegrams.append((chat, text))

        more = {"_push_all": push, "_push_targets": {"token": "android"}, "_remember_said": nothing, "_facts": facts,
                "think": think, "_nudge_subject": lambda facts, now: ("her day", "say it"), "NUDGE_FROM_H": 0,
                "NUDGE_UNTIL_H": 24, "_OPERATOR_TZ": datetime.datetime.now().astimezone().tzinfo, "_nudge": {}, "_briefed": {}, "_commute": {"tz": "his", "departures": [1]},
                "_commute_zone": lambda name: datetime.datetime.now().astimezone().tzinfo,
                "_due_departure": lambda now, sched: {"place_id": PLACE, "label": LABEL, "lat": 0, "lon": 0},
                "_forecast_blocking": lambda *a: {"hourly": {}}, "_save_nudge": lambda: None, "_save_briefed": lambda: None,
                "_briefing_text": lambda *a: ("Brackenbury Street, Sir", "Take the umbrella."), "_told": ledger(),
                "_ensure_bot": lambda: (types.SimpleNamespace(send_message=send_message), None)}
        for k, v in more.items():
            self.real.setdefault(k, getattr(cg, k, None))
            setattr(cg, k, v)
        return self

    def forget(self):
        """The markers of the gateway itself, which are not what is tested here."""
        cg._nudge, cg._briefed = {}, {}

    def told(self):
        return cg._told.keys() if cg._told is not None else []


async def until(cond):
    for _ in range(200):
        if cond():
            return True
        await asyncio.sleep(0.01)
    return False


class Link:
    """The desk's real bridge session and the gateway's real desk link, joined by two queues."""

    def __init__(self, book, old_cloud=False):
        self.book, self.old_cloud, self.wire = book, old_cloud, []

    async def __aenter__(self):
        import websockets
        down, up, link = asyncio.Queue(), asyncio.Queue(), self
        self.down, self.up = down, up

        class DeskEnd:
            async def send(self, raw):
                link.wire.append(raw)
                await up.put(json.loads(raw))

            def __aiter__(self):
                return self

            async def __anext__(self):
                raw = await down.get()
                if raw is None:
                    raise StopAsyncIteration
                return raw

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

        class CloudEnd:
            headers, client = {"x-bridge-secret": SECRET}, None

            async def accept(self):
                pass

            async def close(self, code=0):
                pass

            async def send_json(self, frame):
                if link.old_cloud:
                    frame.pop("told", None)
                link.wire.append(json.dumps(frame))
                await down.put(json.dumps(frame))

            async def receive_json(self):
                frame = await up.get()
                if frame is None:
                    raise cg.WebSocketDisconnect()
                return frame

        self.saved = (websockets.connect, cloud_bridge.fact_sink.install, cloud_bridge.fact_drain.handshake_frame,
                      cloud_bridge._tasks_and_reminders, cloud_bridge._watch_tasks, getattr(cloud_bridge, "_ledger", None))
        websockets.connect = lambda *a, **k: DeskEnd()
        cloud_bridge.fact_sink.install = lambda: None
        cloud_bridge.fact_drain.handshake_frame = lambda: {"type": "nothing"}
        cloud_bridge._tasks_and_reminders = lambda: (sync.OWNER, [], [])
        cloud_bridge._watch_tasks = lambda: None
        cloud_bridge._ledger = self.book
        self.tasks = [asyncio.create_task(cg.desk_link(CloudEnd())),
                      asyncio.create_task(cloud_bridge._session("wss://nowhere", SECRET))]
        await until(lambda: cg._desk_ws is not None and cloud_bridge._active_ws is not None)
        await asyncio.sleep(0.05)
        return self

    async def __aexit__(self, *exc):
        import websockets
        await self.down.put(None)
        await self.up.put(None)
        await asyncio.gather(*self.tasks)
        (websockets.connect, cloud_bridge.fact_sink.install, cloud_bridge.fact_drain.handshake_frame,
         cloud_bridge._tasks_and_reminders, cloud_bridge._watch_tasks, cloud_bridge._ledger) = self.saved
        return False


# ── the desk said it: the cloud does not ────────────────────────────────────
def t_desk_first():
    keys = [pd.day_key("commute", PLACE), pd.day_key("nudge"), pd.key("reminder", EVENT)] if pd else []
    db = Database()
    with Gateway(db) as g:
        async def go():
            book = ledger()
            for k in keys[:1]:
                book.mark(k)                             # while the link was down
            async with Link(book) as link:
                check(await until(lambda: keys and keys[0] in g.told()), "what he was told offline arrives on connect")
                for k in keys[1:]:
                    book.mark(k)                         # and now while it is up
                check(await until(lambda: keys and set(keys) <= set(g.told())), "the next one as it happens")
                await cg._commute_tick()
                await cg._nudge_tick()
                check(g.pushed == [], f"no second commute briefing and no second remark ({g.pushed})")
                sent = [json.loads(w) for w in link.wire if '"proactive"' in w]
                check(all(set(f) == {"type", "keys"} and all(SHAPE.fullmatch(k) for k in f["keys"]) for f in sent) and sent,
                      f"keys go over the wire and nothing else ({sent})")
                check(not any(w in "\n".join(link.wire).lower() for w in PRIVATE), "not a word of his")
        g.run(go)
        check(await_saved(db, keys), "it is in the database")
        check(db.holds(*PRIVATE) == [], f"...as keys ({db.holds(*PRIVATE)})")
    with Gateway(db) as g:                               # a deploy
        g.run(cg._restore_state)
        g.run(cg._commute_tick)
        g.run(cg._nudge_tick)
        check(g.pushed == [], f"a deploy does not make it say so again ({g.pushed})")


def await_saved(db, keys):
    return bool(keys) and set(keys) <= set(json.loads(db.state.get("told", '{"keys": []}'))["keys"])


# ── the cloud said it: the desk does not ────────────────────────────────────
def t_cloud_first():
    db = Database()
    with Gateway(db) as g:
        async def go():
            await cg._nudge_tick()                       # the PC is off
            check(g.pushed == ["It is her birthday today, Sir."], f"one remark, and no chatter in it ({g.pushed})")
            book = ledger()
            async with Link(book):
                check(await until(lambda: book and book.seen(pd.day_key("nudge"))), "the desk hears of it when it connects")
                await cg._commute_tick()
                check(len(g.pushed) == 2, "the weather on his way out is another matter")
                check(await until(lambda: book and book.seen(pd.day_key("commute", PLACE))), "...and of the next one at once")
            g.forget()
            await cg._commute_tick()
            await cg._nudge_tick()
            check(len(g.pushed) == 2, f"its own markers lost, it still knows ({g.pushed})")
        g.run(go)
    with Gateway(db) as g:
        g.run(cg._restore_state)
        g.forget()
        g.run(cg._commute_tick)
        g.run(cg._nudge_tick)
        check(g.pushed == [], f"...also after a deploy ({g.pushed})")
    with Gateway() as g:
        g.arrives = False
        g.run(cg._commute_tick)
        g.run(cg._nudge_tick)
        check(g.told() == [], f"a push that reached nobody was not a telling ({g.told()})")
        g.arrives = True
        g.run(cg._commute_tick)
        check(len(g.pushed) == 3, "...so the commute is tried again")


def t_the_news_is_not_the_weather():
    """He asked for the commute briefing by name. The headlines at the desk do not replace it."""
    with Gateway() as g:
        if pd is not None:
            cg._told.mark(pd.day_key("briefing"))
        g.run(cg._commute_tick)
        check(g.pushed == ["Take the umbrella."] and pd is not None, f"he still gets it ({g.pushed})")


# ── a link that is down, old or broken ──────────────────────────────────────
def t_failures():
    with Gateway() as g:
        class Dead:
            async def send_json(self, frame):
                raise RuntimeError("socket died")

        cg._desk_ws = Dead()
        g.run(cg._commute_tick)
        cg._desk_ws = None
        g.run(cg._nudge_tick)
        check(len(g.pushed) == 2 and len(g.told()) == 2, f"a dead desk stops neither line nor record ({g.told()})")

        async def old():
            book = ledger()
            book and book.mark(pd.key("briefing"))
            async with Link(book, old_cloud=True) as link:
                await asyncio.sleep(0.05)
                check(book is not None and not any('"proactive"' in w and '"keys"' in w for w in link.wire),
                      "a gateway that does not know the ledger is told nothing")
        g.run(old)

        async def junk():
            async with Link(ledger()) as link:
                for frame in ({"type": "proactive"}, {"type": "proactive", "keys": [TITLE, 5, None]}, {"type": "proactive", "keys": "x"}):
                    await link.up.put(frame)
                    await link.down.put(json.dumps(frame))
                await asyncio.sleep(0.05)
                check(cg._desk_ws is not None and not any(TITLE in k for k in g.told()), "a frame that is no list of keys is dropped")
        g.run(junk)
    saved = getattr(cg, "proactive_dedup", None)
    with Gateway() as g:                                 # a deploy without the module
        cg.proactive_dedup, cg._told = None, None
        try:
            g.run(cg._commute_tick)
            g.run(cg._nudge_tick)
            check(len(g.pushed) == 2, "without a ledger it speaks as it did before")
        finally:
            cg.proactive_dedup = saved


def t_health():
    with Gateway() as g:
        before = g.run(cg.health)
        g.run(cg._commute_tick)
        g.run(cg._nudge_tick)
        after = json.dumps(g.run(cg.health))
        check(set(before) == set(json.loads(after)), "no new field")
        check(g.told() != [] and not any(k in after or k.split(":")[-1] in after for k in g.told() if k.count(":") > 1),
              "no key in it")
        check(not any(w in after.lower() for w in PRIVATE), "and nothing of his")


# ── the desk after a restart ────────────────────────────────────────────────
def t_desk_restart():
    import test_absence_gate as gate
    from test_m3b_care import Care
    path = Path(tempfile.mkdtemp()) / "told.json"

    async def go():
        with Care(gate.at(15)) as r:
            now = lambda: r.now.astimezone(UTC)          # noqa: E731
            for _ in range(3):                           # restarted twice inside the ten minutes
                await r.look(r.daemon({TITLE: 9}, ledger(path, now=now)))
            check(len(r.said) == 1, f"a restart does not repeat a reminder ({r.said})")
            await r.look(r.daemon({"Standup": 9}, ledger(path, now=now)))
            check(len(r.said) == 2, "...and does not lose the next one")
        with Care(gate.at(15)) as r:                     # the whole program was restarted, not one thread
            now = lambda: r.now.astimezone(UTC)          # noqa: E731
            await r.look(r.daemon({TITLE: 9}, ledger(path, now=now)))
            check(r.said == [] and r.phone == [], f"...nor does a new start of everything ({r.said})")
        with Care(gate.at(8)) as r:
            book = ledger()
            book and book.mark(pd.day_key("briefing"))
            e = r.scheduler(ledger=book)
            await r.quietly(e.run_morning_briefing())
            check(r.said == [] and r.searches == 0 and not e.budget.briefing_due(), f"a briefing he had is not looked up again ({r.said})")
        with Care(gate.at(8)) as r:
            book = ledger()
            await r.quietly(r.scheduler(ledger=book).run_morning_briefing())
            check(len(r.said) == 1 and book is not None and book.seen(pd.day_key("briefing")), "one that is given is on the record")
    asyncio.run(go())


# ── his phone, and nobody else's ────────────────────────────────────────────
def t_owner_only():
    GROUP = -1009
    for name, chat in (("no chat", None), ("his", OWNER_ID), ("a group", GROUP), ("a guest", GUEST_ID), ("a stranger", 4242)):
        with Gateway() as g:
            async def go():
                async with Link(ledger()) as link:
                    await link.up.put({"type": "alert", "text": "Your 'Dentist' starts at 3:07 PM, Sir.",
                                       **({"chat_id": chat} if chat is not None else {})})
                    await until(lambda: g.telegrams)
                    await asyncio.sleep(0.03)
            g.run(go)
            check([c for c, _t in g.telegrams] == [OWNER_ID], f"the frame names {name}: it goes to him ({g.telegrams})")
    with Gateway() as g:
        cg._IDENTITIES = {GROUP: {"who": "Zebulon", "honorific": "Sir", "tier": cg._ADMIN_TIER, "greeting": ""}, **{
            GUEST_ID: cg._IDENTITIES[GUEST_ID]}}

        async def go():
            async with Link(ledger()) as link:
                await link.up.put({"type": "alert", "text": "private", "chat_id": GROUP})
                await asyncio.sleep(0.1)
        g.run(go)
        check(g.telegrams == [], f"an owner id that is a group: nobody gets it ({g.telegrams})")

    frames, env = [], os.environ.get("TELEGRAM_USER_ID")

    class Wire:
        async def send(self, raw):
            frames.append(json.loads(raw))

    async def alert():
        cloud_bridge._active_ws, cloud_bridge._active_lock = Wire(), asyncio.Lock()
        try:
            for owner in (str(OWNER_ID), str(GROUP)):
                os.environ["TELEGRAM_USER_ID"] = owner
                await cloud_bridge.send_alert_to_owner("private")
        finally:
            cloud_bridge._active_ws = cloud_bridge._active_lock = None
            os.environ.pop("TELEGRAM_USER_ID", None)
            if env is not None:
                os.environ["TELEGRAM_USER_ID"] = env
    asyncio.run(alert())
    check([f.get("chat_id") for f in frames] == [OWNER_ID, None], f"the desk names no group either ({frames})")

    async def direct():
        sent, real = [], (telegram_bot._bot, telegram_bot._OWNER_ID)

        async def send_message(chat, text):
            sent.append(chat)

        telegram_bot._bot = types.SimpleNamespace(send_message=send_message)
        try:
            for owner in (OWNER_ID, GROUP):
                telegram_bot._OWNER_ID = owner
                with contextlib.redirect_stdout(sync.io.StringIO()):
                    sent.append(await telegram_bot.send_text_to_owner("private"))
        finally:
            telegram_bot._bot, telegram_bot._OWNER_ID = real
        return sent
    check(asyncio.run(direct()) == [OWNER_ID, True, False], "nor does the desk's own bot")


def _run(fn):
    global _checks
    try:
        fn()
    except Exception:
        _checks += 1                                     # a raising test is one failed check
        _fails.append(fn.__name__)
        print(f"FAIL  {fn.__name__} raised", file=sys.__stdout__)
        traceback.print_exc(file=sys.__stdout__)


if __name__ == "__main__":
    for _fn in (t_keys, t_the_file, t_desk_first, t_cloud_first, t_the_news_is_not_the_weather, t_failures, t_health,
                t_desk_restart, t_owner_only):
        _run(_fn)
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    sys.exit(1 if _fails else 0)
