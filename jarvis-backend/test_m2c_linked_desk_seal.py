import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_m2c_linked_desk_seal.py - a phone question that the linked desk answers is stored sealed (M2C).

With the PC on, a message from the phone goes to the desk, and the desk answers it from his mail,
his screen, his camera or his files. The gateway keeps the pair in `chat_turns`, so that the
conversation goes on after the PC is off. What is proved here:

  * neither the question nor the answer is in the database as text, from Telegram or from the app;
  * with no key, the switch off or a seal that fails, nothing is written, and he is answered;
  * with the desk off, and after a deploy, the next answer still has the turn in front of it;
  * no word of it gets into the facts table, a log, a guest's chat or /health.

Real: the gateway's desk link, Telegram handler, app link, brain path and /health, desk_sync,
fact_seal. Not real: the desk (it answers what the test tells it to), the models, the database,
Telegram. No network, no .env, no row in logs/.

Run: venv\\Scripts\\python.exe test_m2c_linked_desk_seal.py
"""
import asyncio
import json
import os
import sys
import traceback
import types

import test_m2b_desk_sync as sync        # first: it isolates .env and logs/, and has the cloud rig

cg, ds, rig, FLAG = sync.cg, sync.ds, sync.rig, sync.FLAG
Cloud, Database, OWNER_ID, GUEST_ID = sync.Cloud, sync.Database, sync.OWNER_ID, sync.GUEST_ID
_checks = 0
_fails: list[str] = []

MAIL = ("any mail from the landlord", "One, Sir. Mr Quillfeather wants the rent of 41,500 by Friday.")
TURNS = {"mail": MAIL,
         "screen": ("read the window I left open", "It is the invoice from Brackenbury, Sir, unpaid."),
         "camera": ("who is standing at the door", "A courier with a parcel marked Wexcombe, Sir."),
         "file": ("open the notes on the merger", "The first line says that Thistledown sells in March."),
         "volume": ("make it quieter over there", "Down to twenty percent, Sir.")}
#: One telling word of each question and each answer.
WORDS = ("landlord", "quillfeather", "41,500", "window I left", "brackenbury", "standing at the door", "wexcombe",
         "merger", "thistledown", "quieter over", "twenty percent")


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}", file=sys.__stdout__)


class LinkedDesk:
    """The desk's end of the link. It answers each command with the next of `answers`; a tuple
    is an answer that comes in pieces."""
    client = None

    def __init__(self, secret, answers):
        self.headers, self.answers, self.frames = {"x-bridge-secret": secret}, list(answers), asyncio.Queue()

    async def accept(self):
        pass

    async def close(self, code=0):
        pass

    async def send_json(self, frame):
        if frame.get("type") != "cmd":
            return
        said = self.answers.pop(0)
        for piece in (said,) if isinstance(said, str) else said:
            await self.frames.put({"type": "reply", "req_id": frame["req_id"], "chat_id": frame["chat_id"], "text": piece})
        await self.frames.put({"type": "done", "req_id": frame["req_id"], "chat_id": frame["chat_id"]})

    async def receive_json(self):
        frame = await self.frames.get()
        if frame is None:
            raise cg.WebSocketDisconnect()
        return frame


async def until(cond):
    for _ in range(300):
        if cond():
            return True
        await asyncio.sleep(0.01)
    return False


def by_telegram(c, turns, uid=OWNER_ID):
    """Each (question, answer) through the Telegram handler, over the desk link and back.
    Returns what was sent to the chat."""
    sent = []

    class Bot:
        async def send_message(self, chat, text):
            sent.append((chat, text))

        async def send_chat_action(self, *a, **k):
            pass
    bot, cg._ensure_bot = Bot(), lambda: (bot, None)
    handlers = cg._build_dispatcher().sub_routers[0].message.handlers
    on_text = next(h.callback for h in handlers if h.callback.__name__ == "on_text")

    async def go():
        desk = LinkedDesk(c.secret, [said for _, said in turns])
        link = asyncio.create_task(cg.desk_link(desk))
        check(await until(lambda: cg._desk_ws is desk), "the desk is linked")
        for asked, said in turns:
            want = len(sent) + (1 if isinstance(said, str) else len(said))
            await on_text(types.SimpleNamespace(from_user=types.SimpleNamespace(id=uid), chat=types.SimpleNamespace(id=uid),
                                                text=asked, bot=bot))
            check(await until(lambda: len(sent) >= want), f"he is answered ({asked!r}, {sent[-1:]})")
        await desk.frames.put(None)
        await link
    c.run(go)
    check(cg._desk_ws is None and c.asked == [], "the desk answered, not the cloud's brain")
    return sent


def by_the_app(c, turns):
    """The same through the app link. Returns every frame that the phone got."""
    from fastapi.testclient import TestClient
    answers, got = [said for _, said in turns], []

    class Desk:
        async def send_json(self, frame):
            if frame.get("type") != "cmd":              # the app link asks for the vitals too
                return
            sink = cg._app_sinks[frame["req_id"]]
            sink.put_nowait({"type": "reply", "text": answers.pop(0)})
            sink.put_nowait({"type": "done"})
    cg._desk_ws = Desk()
    try:
        with TestClient(cg.app).websocket_connect("/app-link?token=harness-app-token") as ws:
            ws.receive_json()
            for asked, said in turns:
                ws.send_text(asked)
                for _ in range(8):
                    got.append(json.dumps(ws.receive_json(), ensure_ascii=False))
                    if said in got[-1]:
                        break
    finally:
        cg._desk_ws = None
    check(all(any(said in g for g in got) for _, said in turns) and c.asked == [], "the phone has the desk's answers")
    return got


DOORS = {"Telegram": by_telegram, "the app": by_the_app}


def rows(db, chat=OWNER_ID):
    return [(role, content) for ch, role, content in db.turns if ch == chat]


def t_nothing_of_it_is_text():
    for door, ask in DOORS.items():
        for about, turn in TURNS.items():
            with Cloud() as c:
                ask(c, [turn])
                check([r for r, _ in rows(c.db)] == ["user", "assistant"], f"{door}, {about}: the pair is stored ({len(c.db.turns)})")
                check(c.db.turns and all(t[2].startswith("sealed1:") for t in c.db.turns), f"{door}, {about}: question and answer are sealed")
                check(c.db.holds(*WORDS, *turn) == [], f"{door}, {about}: not a word of it is text ({c.db.holds(*WORDS)})")
                check([w for w in (*WORDS, *turn) if w.lower() in c.log.getvalue().lower()] == [], f"{door}, {about}: nor in a log")


def t_he_can_go_on_when_the_pc_is_off():
    for door, ask in DOORS.items():
        db = Database()
        with Cloud(db) as c:
            ask(c, list(TURNS.values()))
            c.reply = "Friday, Sir, to Quillfeather."
            c.telegram("and by when")
            check(all(a in c.prompt() and b in c.prompt() for a, b in TURNS.values()), f"{door}: the desk is off, and the brain has the turns")
        with Cloud(db, reply="The rent, Sir. 41,500.") as c:               # a deploy: only the database is left
            c.run(cg._restore_state)
            got = c.telegram("what was that about again")
            said = [(m["role"], str(m["content"])) for m in c.asked[-1] if m["role"] != "system"]
            want = [x for a, b in TURNS.values() for x in (("user", a), ("assistant", b))]
            want += [("user", "and by when"), ("assistant", "Friday, Sir, to Quillfeather."), ("user", "what was that about again")]
            check(said == want, f"{door}: after a deploy it is all there, in order ({said})")
            check(got == "The rent, Sir. 41,500.", f"{door}: and he is answered")
        check(db.holds(*WORDS) == [], f"{door}: the cloud's own answers about it are sealed too ({db.holds(*WORDS)})")
        check([t for t in rows(db) if not t[1].startswith("sealed1:")] == [("user", "and by when"), ("user", "what was that about again")],
              f"{door}: what he typed to the cloud is stored as before")


def t_a_long_answer_in_pieces():
    first = "The report, Sir.\n" + "Each line of it names Quillfeather. " * 250
    db = Database()
    with Cloud(db) as c:
        sent = by_telegram(c, [("read me the report", (first, "শেষ লাইন: সব ঠিক আছে।"))])
        check("".join(t for _, t in sent).startswith("The report, Sir."), "he gets it as it comes")
        check([r for r, _ in rows(db)] == ["user", "assistant", "assistant"], f"the question once, each piece once ({len(db.turns)})")
        check(db.holds("quillfeather", "report", "শেষ") == [], "all of it sealed")
    with Cloud(db) as c:
        c.telegram("go on")
        check(first.strip() in c.prompt() and "শেষ লাইন: সব ঠিক আছে।" in c.prompt(), "and it opens to the same text")


def t_no_seal_no_row():
    """Whatever is missing, he is answered, the conversation goes on, and the database gets nothing."""
    def broken(*a, **k):
        raise ValueError("no seal for: " + MAIL[1])
    for name, env, secret, module, seal in (
            ("a secret that is too short", {}, "short-one", ds, None),
            ("a dedicated one that is too short", {"SYNC_SEAL_KEY": "short"}, sync.SECRET, ds, None),
            ("the switch is off", {FLAG: "false"}, sync.SECRET, ds, None),
            ("a seal that fails", {}, sync.SECRET, ds, broken),
            ("no sealing module", {}, sync.SECRET, None, None)):
        for door, ask in DOORS.items():
            with Cloud(secret=secret) as c:
                os.environ.update(env)
                real = cg.desk_sync, sync.fact_seal.seal_fact
                cg.desk_sync = module
                sync.fact_seal.seal_fact = seal or real[1]
                try:
                    ask(c, [MAIL])
                    check(c.db.written == [], f"{name}, {door}: 0 rows ({len(c.db.written)})")
                    c.reply = "By Friday, Sir. [[REMEMBER: Quillfeather is his landlord]]"
                    got = c.telegram("and by when")
                    check(got == "By Friday, Sir." and MAIL[1] in c.prompt(), f"{name}, {door}: this process still has it ({got!r})")
                finally:
                    cg.desk_sync, sync.fact_seal.seal_fact = real
                check(c.db.written == ["and by when"], f"{name}, {door}: then only what he typed to the cloud ({len(c.db.written)})")
                log = c.log.getvalue()
                check("could not be sealed" in log and [w for w in WORDS if w.lower() in log.lower()] == [], f"{name}, {door}: the log says so, and not what")


def t_sealed_rows_that_do_not_open():
    db = Database()
    with Cloud(db) as c:
        by_telegram(c, [MAIL])
    for name, secret, module in (("another secret", sync.SECRET + " new", ds), ("no sealing module", sync.SECRET, None)):
        with Cloud(db, secret=secret) as c:
            real, cg.desk_sync = cg.desk_sync, module
            try:
                got = c.telegram("hello again")
            finally:
                cg.desk_sync = real
            check(got == "Certainly, Sir." and "sealed1:" not in c.prompt(), f"{name}: the brain is not shown a sealed row")


def t_the_facts_table():
    """The model can ask for a fact to be stored, and that table is plain text."""
    db = Database()
    with Cloud(db) as c:
        by_telegram(c, [MAIL, ("book the vet for Marmaduke", "Booked, Sir.")])
    with Cloud(db) as c:
        c.reply = ("Noted, Sir. [[REMEMBER: He owes Quillfeather 41,500]] [[REMEMBER: His dog is Marmaduke]] "
                   "[[REMEMBER: His bike service is on the 3rd]]")
        got = c.telegram("remember that my bike service is on the 3rd")
        check(got == "Noted, Sir.", f"he is answered ({got!r})")
        check(db.facts == ["His bike service is on the 3rd"],
              f"only what he told the cloud: nothing of the desk's answer, nothing of his sealed question ({db.facts})")
        check([w for w in ("quillfeather", "marmaduke") if w in c.log.getvalue().lower()] == [], "nor is it printed")


def t_a_guest_has_a_chat_of_their_own():
    db = Database()
    with Cloud(db) as c:
        by_telegram(c, [MAIL])
        by_telegram(c, [("when does he come home", "By eight, Madam, with the saffron.")], uid=GUEST_ID)
        check(len(rows(db, GUEST_ID)) == 2 and db.holds("saffron", "come home", *WORDS) == [], "a guest's turns are sealed as well")
        c.telegram("and then", uid=GUEST_ID)
        check("saffron" in c.prompt() and not [w for w in WORDS if w.lower() in c.prompt().lower()], "a guest gets their own, and none of his")
        c.telegram("and then")
        check(MAIL[1] in c.prompt() and "saffron" not in c.prompt(), "and he gets his")


def t_health():
    from fastapi.testclient import TestClient
    with Cloud() as c:
        by_telegram(c, list(TURNS.values()))
        for path in ("/health", "/"):
            raw = TestClient(cg.app).get(path).text.lower()
            told = [w for w in (*WORDS, "zebulon", "persephone", "vip_guest", "admin", "sealed1", sync.SECRET) if w.lower() in raw]
            check(told == [], f"GET {path} has none of it ({told})")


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
