import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_m2b_desk_sync.py - what he said at the desk, on his phone, and nowhere in the clear (M2B, task 1).

A finished desk turn goes over the bridge to the cloud. With the PC off, the next message from
his phone is answered by a model that has it in front of it. What is proved here:

  * which turns may leave the desk, and in what words;
  * sealing comes before every write. The database never gets a word of it, and with no key,
    the switch off or a seal that fails, it gets nothing at all;
  * he is given his turns back in a private chat and in the app. A guest and a group are not.

Real: desk_sync, fact_seal, the bridge's own session, the gateway's desk link, its brain path,
its Telegram handler, its app link and /health, main.py's three desk doors (lifted from the
source). Not real: the models, the database (a dict that keeps every byte written to it), the
socket, Telegram. No network, no .env, no row in logs/.

Run: venv\\Scripts\\python.exe test_m2b_desk_sync.py
"""
import ast
import asyncio
import contextlib
import datetime
import io
import json
import os
import re
import sys
import time
import traceback
import types
from unittest.mock import MagicMock

import test_farewell_guard as guard        # first: it isolates .env and logs/, and runs the voice loop

rig = guard.rig
os.environ.update(CLOUD_GATEWAY_MODE="webhook", TELEGRAM_USER_ID="7001")

import cloud_gateway as cg  # noqa: E402
import memory  # noqa: E402
from modules import absence_lock, action_parser, answer_provenance, cloud_bridge, fact_seal, reasoning_guard  # noqa: E402

try:
    from modules import desk_sync as ds
except ImportError:                        # before M2B: every test below then fails, one by one
    ds = None

MAIN = ast.parse((rig.HERE / "main.py").read_text(encoding="utf-8"))
OWNER, OWNER_ID, GUEST_ID = memory.OWNER_USER, 7001, 7002
SECRET = "not a real one, only for this harness"
FLAG = "JARVIS_SYNC_DESK_TURNS"
ASKED, SAID = "which paint did we pick for the veranda", "The sea green one, Sir, two litres."
UTC = datetime.timezone.utc
_checks = 0
_fails: list[str] = []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}", file=sys.__stdout__)


# ── the desk ─────────────────────────────────────────────────────────────────

class Desk:
    """The owner alone at an open desk, with nothing said yet."""

    def __enter__(self):
        ds.reset_state()
        self.log = io.StringIO()
        self.quiet = contextlib.redirect_stdout(self.log)
        self.quiet.__enter__()
        self.env = dict(os.environ)
        os.environ.pop(FLAG, None)
        memory.clear_working_memory()
        self.eyes = {"camera_active": True, "people_in_view": {OWNER}, "intruder_detected": False,
                     "detections": [{"label": "person"}, {"label": "chair"}]}
        self.vision = sys.modules.get("ambient_vision")
        sys.modules["ambient_vision"] = types.SimpleNamespace(shared_optical_cache=self.eyes)
        self.locked, absence_lock.soft_locked = absence_lock.soft_locked, lambda: False
        absence_lock.mark_phone_turn(False)
        return self

    def __exit__(self, *exc):
        absence_lock.soft_locked = self.locked
        absence_lock.mark_phone_turn(False)
        sys.modules.pop("ambient_vision")
        if self.vision is not None:
            sys.modules["ambient_vision"] = self.vision
        memory.clear_working_memory()
        ds.reset_state()
        os.environ.clear()
        os.environ.update(self.env)
        self.quiet.__exit__(*exc)

    def turn(self, asked=ASKED, said=SAID, ran=(), who=OWNER, client=None, meanwhile=lambda: None):
        """One turn at a door. Returns what will leave for the phone, or None."""
        ds._ring.clear()
        copy = ds.begin(who, asked, client=client)
        meanwhile()
        ds.finish(copy, said, [{"action_type": a} for a in ran])
        return (ds._ring[-1]["asked"], ds._ring[-1]["said"]) if ds._ring else None


def t_the_owners_turn_leaves():
    with Desk() as d:
        check(d.turn() == (ASKED, SAID), f"an ordinary turn is copied ({d.turn()})")
        check(d.turn(ran=["web_search"]) == (ASKED, SAID), "and one that looked something up")
        check(d.turn(client="127.0.0.1") and d.turn(client="::1") and d.turn(client="::ffff:127.0.0.1"),
              "typed on the desk's own HUD")
        d.eyes.update(camera_active=False, people_in_view={"Unknown Person"})
        check(d.turn(), "a camera that is off says nothing about the room")
        for said in ("", "true", "1", "YES", " on "):
            os.environ[FLAG] = said
            check(d.turn(), f"{FLAG}={said!r} is on")
        check(ASKED not in d.log.getvalue() and SAID not in d.log.getvalue(), "nothing of it is printed")


def t_who_and_where():
    """Everything that keeps a turn at the desk."""
    with Desk() as d:
        for who in ("MOUSUMI", "KINSHUK", "UNKNOWN", "", None):
            check(d.turn(who=who) is None, f"a turn of {who!r} stays")
        for client in ("192.168.1.44", "10.0.0.7", "testclient", "::ffff:192.168.1.44"):
            check(d.turn(client=client) is None, f"typed from {client}: his phone uses that door over the home network")
        absence_lock.mark_phone_turn(True)
        check(d.turn() is None, "a turn of his phone: the cloud has it already")
        absence_lock.mark_phone_turn(False)
        check(d.turn(meanwhile=lambda: absence_lock.mark_phone_turn(True)) is None, "asked again at the end")
        absence_lock.mark_phone_turn(False)
        for value in ("false", "0", "no", "off", "FALSE", "flase"):
            os.environ[FLAG] = value
            check(d.turn() is None, f"{FLAG}={value}")
        os.environ.pop(FLAG)
        check(d.turn(meanwhile=lambda: os.environ.update({FLAG: "false"})) is None, "switched off in the middle of one")
        os.environ.pop(FLAG)

        for name, seen in (("an unknown face", {"people_in_view": {OWNER, "Unknown Person"}}),
                           ("a guest", {"people_in_view": {OWNER, "MOUSUMI"}}),
                           ("a guest alone", {"people_in_view": {"MOUSUMI"}}),
                           ("the intruder flag", {"intruder_detected": True, "people_in_view": set()}),
                           ("a second person with his back to the camera", {"detections": [{"label": "person"}] * 2})):
            was = dict(d.eyes)
            d.eyes.update(seen)
            check(d.turn() is None, f"{name} in the picture")
            d.eyes.update(was)
        check(d.turn() == (ASKED, SAID), "and alone again, it is copied")


def t_behind_a_lock():
    with Desk() as d:
        absence_lock.soft_locked = lambda: True
        check(d.turn() is None, "LockVeil is up")
        check(d.turn(meanwhile=lambda: setattr(absence_lock, "soft_locked", lambda: False)) is None,
              "it was up when he spoke, whatever the turn did about it")
        check(d.turn(meanwhile=lambda: setattr(absence_lock, "soft_locked", lambda: True)) is None,
              "it came up during the turn")
        absence_lock.soft_locked = lambda: False
        real, absence_lock.LOCK = absence_lock.LOCK, types.SimpleNamespace(up=True)
        check(d.turn() is None, "the absence lock is up")
        absence_lock.LOCK = real

        def broken():
            raise OSError("who knows")
        absence_lock.soft_locked = broken
        check(d.turn() is None, "nobody can say whether it is locked")


PRIVATE = ["check_email", "read_email", "search_email", "gmail_read", "gmail_read_unread", "send_email", "read_screen",
           "look", "workspace_read", "workspace_write", "workspace_patch", "search_documents", "find_file",
           "list_directory", "memory_recall", "check_vitals", "summarize_partner_chat", "message_partner",
           "web_browse", "morning_briefing", "mcp_call", "ghost_type", "run_terminal_command", "invented_yesterday"]


def t_what_an_action_brought():
    with Desk() as d:
        for a in PRIVATE:
            check(a not in ds.SAFE_ACTIONS and d.turn(ran=[a]) is None, f"what {a} brought stays")
            check(d.turn(ran=["web_search", a]) is None, f"...beside a search too ({a})")
        rules = json.loads((rig.HERE / "governance.json").read_text(encoding="utf-8"))["rules"]
        check(ds.SAFE_ACTIONS <= set(rules), f"the safe ones all exist ({ds.SAFE_ACTIONS - set(rules)})")

        # The next answer can quote what is still in front of the model.
        for line in ("[Executed: read_screen. Done.] It is a mail from the bank.", "[Executed: web_search, check_email. Done.]",
                     "[Executed: invented_yesterday. Done.]", "[Executed: action. Done.]"):
            memory.clear_working_memory()
            memory.add_to_working_memory("assistant", line)
            check(d.turn("and who sent it", "Your bank, Sir.") is None, f"after {line!r}, the follow-up stays")
            for i in range(memory._HISTORY_TURNS):
                memory.add_to_working_memory("user", f"line {i}")
            check(d.turn(), "...until the model no longer sees it")
        memory.clear_working_memory()
        memory.add_to_working_memory("system", "[workspace_read result — use these exact strings for any patch]: x = 1")
        check(d.turn() is None, "a file that he has just read")
        memory.clear_working_memory()
        memory.add_to_working_memory("assistant", "[Executed: os_control. Done.]")
        check(d.turn(), "the volume is no secret")
        memory.clear_working_memory()
        check(d.turn(meanwhile=lambda: memory.add_to_working_memory("assistant", "[Executed: look. Done.] A letter.")) is None,
              "the turn itself looked")


#: Shaped like a key as far as desk_sync goes: one long run of letters, digits and dashes. It has
#: no vendor's prefix, so a scanner of this repository has nothing to report.
MADE_UP = "synthetic-example-value-1"
SECRETS = ["my password is hunter two", "the Wi-Fi password is on the box", "the pass code for the gate", "my pin is 4821",
           "PIN code 4821", "the OTP is 553201", "your verification code came", "here is my API key", "the access token expired",
           "my aadhaar is with the agent", "the card number, please", "call me on 98300 12345", "it is 9830012345",
           "pay 4111 1111 1111 1111", "4111-1111-1111-1111", "account 000123456789", MADE_UP,
           "the backup codes are in the drawer", "my credentials"]
PLAIN = ["pin the window to the top", "the meeting is at 10:30 on 28 December 2026", "it is 1,428,000,000 people",
         "a key change in the song", "that is a nice token of thanks", "Pass me the salt", "the code compiles now",
         "2 plus 2 is 4", "between 2019 and 2026", "আজ খুব গরম"]


def t_a_secret_stays():
    with Desk() as d:
        check(ds._TOKEN.search(MADE_UP) and not ds._SECRET_WORDS.search(MADE_UP) and not ds._NUMBER.search(MADE_UP),
              "the made-up key is caught by its shape alone")
        for text in SECRETS:
            check(d.turn(asked=text) is None, f"he says {text!r}")
            check(d.turn(said=text) is None, f"the answer is {text!r}")
            check(d.turn(asked="word " * 120 + text) is None, f"cutting it off does not hide it ({text!r})")
        for text in PLAIN:
            check(d.turn(asked=text) == (text, SAID), f"{text!r} is no secret")
        os.environ.update(JARVIS_UNLOCK_CODE="blue heron", GROQ_API_KEYS="kkkkkkkk-one,zzzzzzzz-two", SOME_TOKEN="Abcdefgh",
                          PUSH_TO_TALK_KEY="space", SHORT_KEY="ab")
        for text in ("Blue Heron", "is it blue heron or not", "I typed zzzzzzzz-two", "abcdefgh"):
            check(d.turn(asked=text) is None, f"a code or key of this machine ({text!r})")
        for text in ("the space station", "blue herons fly", "a heron"):
            check(d.turn(asked=text), f"and {text!r} is only words")
        check("heron" not in d.log.getvalue() and "zzzz" not in d.log.getvalue(), "none of it is logged")


def t_in_what_words():
    with Desk() as d:
        asked, said = d.turn("compare https://shop.example/a?b=c#d and www.other.example/x with a.b@mail.example",
                             "It is in C:\\Users\\me\\notes.txt and /home/me/notes.txt, Sir.")
        check(asked == "compare (link) and (link) with (address)", f"no link, no address ({asked!r})")
        check(said == "It is in (file) and (file) Sir.", f"no path ({said!r})")
        _, said = d.turn(said="Like this:\n```python\nx = load('ledger')\n```\nThat is all.")
        check(said == "Like this: (code) That is all.", f"no block of code ({said!r})")
        _, said = d.turn(said="Fine. [[REMEMBER: he owns a boat]] [[LOOKUP: x]]")
        check("[[" not in said and "]]" not in said, f"no marker that the cloud's brain acts on ({said!r})")
        asked, said = d.turn("w " * 900, "long " * 900)
        check(len(asked) <= 400 and len(said) <= 400 and said.endswith("…"), f"400 characters a side ({len(asked)}, {len(said)})")
        for said in ("", "   ", None, '{"actions": []}', "[web_search]: raw result", "[[ ]]"):
            check(d.turn(said=said) is None, f"no answer worth keeping: {said!r}")
        check(d.turn(asked="") is None, "nor without a question")


# ── the desk's three doors ───────────────────────────────────────────────────

def lifted(name, **over):
    """A route or function out of main.py, with everything it does not need faked."""
    node = next(n for n in ast.walk(MAIN) if getattr(n, "name", None) == name)
    node.decorator_list = []
    code = compile(ast.Module(body=[node], type_ignores=[]), "main.py", "exec")

    async def nothing(*a, **k):
        return None
    ns = {n: MagicMock(name=n) for n in rig._names(code) if not hasattr(__import__("builtins"), n)}
    engine = MagicMock(name="engine")
    engine._pending_notepad_decision = engine._pending_save_decision = None

    async def run(payload, *a, **k):
        return {"result": "what came back", "success": True}
    engine.execute_with_retry = run
    ns.update(asyncio=asyncio, re=re, json=json, memory=memory, engine=engine, action_parser=action_parser,
              reasoning_guard=reasoning_guard, fast_path=guard.fast_path, ADMIN_TIER="admin", active_user=OWNER,
              answer_or_admission=answer_provenance.answer_or_admission, send_ui_update=nothing,
              speaker=types.SimpleNamespace(speak_text=nothing, is_system_speaking=False, stop_audio=lambda: None),
              backdoor_gate=types.SimpleNamespace(decide=lambda *a, **k: types.SimpleNamespace(allowed=True, reason="here"),
                                                  flag_enabled=lambda: False, ENV_FLAG="X"),
              agent_runner=types.SimpleNamespace(should_use_agent=lambda t: False),
              agent_yield=types.SimpleNamespace(parse_approval=lambda t: None),
              planner=types.SimpleNamespace(should_plan=lambda t: False),
              DATA_ACTIONS={"web_search", "check_email"}, _REMOTE_DATA_ACTIONS={"web_search", "check_email"},
              SILENT_PIPELINE_ACTIONS=set(), _DESK_PENDING={"cid": None}, _decision_words=(), _jarvis_command_words=(),
              _QUEUE_STATUS_PHRASES=(), _CHAT_HIDE_PHRASES=(), _CHAT_SHOW_PHRASES=(), SYSTEM_ONLINE=True,
              _TASK_APPROVAL_RE=re.compile("approve task"), COMMAND_LOCK=contextlib.nullcontext(),
              _normalize_os_control_batch=lambda acts, text: acts, _actions_include_satellite=lambda acts: False,
              interrupt_flag=types.SimpleNamespace(clear=lambda: None, is_set=lambda: False, set=lambda: None),
              _dt=datetime, extract_and_store_memory=lambda *a: None, get_last_sass_index=lambda: 0,
              tier_allows=lambda *a: True, TIER_BLOCKED_PREFIX="TIER:", types=types)

    class Free:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False
    ns["COMMAND_LOCK"] = Free()

    async def session(channel):
        return types.SimpleNamespace(pending={})
    ns["SESSIONS"] = types.SimpleNamespace(get_or_create=session)
    ns.update(over)
    exec(code, ns)
    return ns[name]


def typed(d, text, reply, host="127.0.0.1", who=OWNER):
    async def spoken(*a, **k):
        return SAID
    ds._ring.clear()
    door = lifted("backdoor_command", process_command=lambda *a: reply, _stream_synthesize_speak=spoken, active_user=who)
    asyncio.run(door(types.SimpleNamespace(command=text), types.SimpleNamespace(client=types.SimpleNamespace(host=host))))
    return [(t["asked"], t["said"]) for t in ds._ring]


def remote(d, text, reply, kind, who=OWNER, tier="admin"):
    async def out(text):
        heard.append(text)
    heard = []
    ds._ring.clear()
    door = lifted("run_remote_command", process_command=lambda *a: reply, synthesize_info=lambda *a: SAID)
    asyncio.run(door(text, types.SimpleNamespace(user=who, kind=kind, permission_tier=tier, honorific="Sir",
                                                 session_key="s", reply=out, notify=out)))
    check(heard, f"the {kind} turn was answered ({heard})")
    return [(t["asked"], t["said"]) for t in ds._ring]


SEARCH = '{"actions": [{"action_type": "web_search", "target": "x"}]}'
MAIL = '{"actions": [{"action_type": "check_email", "target": ""}]}'


def t_the_typed_door():
    with Desk() as d:
        check(typed(d, ASKED, SAID) == [(ASKED, SAID)], "a typed conversation")
        check(typed(d, ASKED, SEARCH) == [(ASKED, SAID)], "a typed search")
        check(typed(d, ASKED, MAIL) == [], "a typed look at the mail")
        check(typed(d, "thank you", SAID)[0][0] == "thank you", "an answer that needs no model")
        check(typed(d, ASKED, SAID, host="192.168.1.44") == [], "the app over the home network")
        check(typed(d, ASKED, SAID, who="MOUSUMI") == [], "a guest at the keyboard")


def t_the_full_duplex_microphone_and_the_phone():
    with Desk() as d:
        check(remote(d, ASKED, SAID, "voice") == [(ASKED, SAID)], "spoken at the desk")
        check(remote(d, ASKED, SEARCH, "voice") == [(ASKED, SAID)], "...and a search")
        check(remote(d, ASKED, MAIL, "voice") == [], "...and the mail")
        for kind in ("bridge", "telegram", "remote", "app"):
            for reply in (SAID, SEARCH):
                check(remote(d, ASKED, reply, kind) == [], f"a turn from the phone is not sent back to it ({kind})")
        check(remote(d, ASKED, SAID, "bridge", who="MOUSUMI", tier="vip_guest") == [], "nor a guest's")


def t_the_voice_loop():
    with Desk() as d:
        guard.talk([ASKED])
        check([(t["asked"], t["said"]) for t in ds._ring] == [(ASKED, f"About {ASKED}, Sir.")], f"spoken in the loop ({ds._ring})")
        ds._ring.clear()
        guard.talk([ASKED], user="MOUSUMI")
        check(ds._ring == [], "a guest in the loop")

        async def spoken(*a, **k):
            return SAID
        for reply, want in ((SEARCH, [(ASKED, SAID)]), (MAIL, [])):
            ds._ring.clear()

            async def stream_turn(text, who, send, **kw):
                return {"mode": "action", "raw": reply}
            real = guard.rig.conversation

            def conversation(ear, script, **over):
                over.update(_stream_voice_turn=stream_turn, DATA_ACTIONS={"web_search", "check_email"},
                            _stream_synthesize_speak=spoken, get_last_sass_index=lambda: 0,
                            _remember_screen_answer=lambda *a: None)
                return real(ear, script, **over)
            guard.rig.conversation = conversation
            try:
                guard.talk([ASKED])
            finally:
                guard.rig.conversation = real
            check([(t["asked"], t["said"]) for t in ds._ring] == want, f"an action in the loop ({reply[:45]}, {ds._ring})")


# ── the cloud ────────────────────────────────────────────────────────────────

class Database:
    """Postgres, as far as the gateway uses it. `written` has every string it was given."""

    def __init__(self):
        self.state, self.turns, self.facts, self.written = {}, [], [], []

    def put(self, key, val):
        self.written.append(json.dumps(val))
        self.state[key] = json.dumps(val)

    def get(self, key):
        got = json.loads(self.state.get(key, "null"))
        return got if isinstance(got, dict) else None

    def append(self, chat, role, content):
        self.written.append(content)
        self.turns.append((chat, role, content))

    def load(self, chat, limit):
        return [{"role": r, "content": c} for ch, r, c in self.turns if ch == chat][-limit:]

    def fact(self, fact):
        self.written.append(fact)
        self.facts.append(fact)

    def holds(self, *words):
        return [w for w in words for row in self.written if w.lower() in row.lower()]


class Cloud:
    """The gateway with a database that remembers everything, and a brain that says `reply`."""

    def __init__(self, db=None, secret=SECRET, reply="Certainly, Sir."):
        self.db, self.secret, self.reply = db or Database(), secret, reply
        self.asked: list = []

    def __enter__(self):
        self.log = io.StringIO()
        self.quiet = contextlib.redirect_stdout(self.log)
        self.quiet.__enter__()
        self.env = dict(os.environ)
        os.environ.pop(FLAG, None)
        os.environ.pop("SYNC_SEAL_KEY", None)

        async def ready():
            return True

        async def none(*a, **k):
            return None

        def complete(messages, *a, **k):
            self.asked.append([dict(m) for m in messages])
            return self.reply
        fake = {"DATABASE_URL": "postgres://harness", "_db_broken": False, "_db_ready": True, "_memory_ready": ready,
                "_db_state_put_blocking": self.db.put, "_db_state_get_blocking": self.db.get,
                "_db_append_blocking": self.db.append, "_db_load_blocking": self.db.load,
                "_db_add_fact_blocking": self.db.fact, "_db_facts_blocking": lambda n: [],
                "_facts_cache": None, "_complete": complete, "WEB_LOOKUP": False, "BRIDGE_SECRET": self.secret,
                "BOT_TOKEN": "", "PUBLIC_URL": "", "APP_TOKEN": "harness-app-token", "_desk_ws": None,
                "_announce_desk": none, "_ensure_bot": lambda: (MagicMock(name="bot"), None),
                "_queue_offline_fact": lambda *a: None, "_restore": None,
                "_IDENTITIES": {OWNER_ID: {"who": "Zebulon", "honorific": "Sir", "tier": cg._ADMIN_TIER, "greeting": ""},
                                GUEST_ID: {"who": "Persephone", "honorific": "Madam", "tier": "vip_guest", "greeting": ""}}}
        fake.pop("_restore")
        self.real = {k: getattr(cg, k) for k in fake}
        for k, v in fake.items():
            setattr(cg, k, v)
        cg._HISTORY.clear()
        cg._RECALLED.clear()
        if ds is not None:
            ds.reset_state()
            ds.set_change_hook(cg._save_desk_sync)
        return self

    def __exit__(self, *exc):
        for k, v in self.real.items():
            setattr(cg, k, v)
        cg._HISTORY.clear()
        cg._RECALLED.clear()
        if ds is not None:
            ds.reset_state()
        os.environ.clear()
        os.environ.update(self.env)
        self.quiet.__exit__(*exc)

    def key(self):
        copy = cg._desk_copy()
        return copy.public_key() if copy else ""

    def run(self, *steps):
        """Run coroutines in one loop, and wait for the writes they left behind."""
        async def go():
            got = None
            for step in steps:
                got = await step() if callable(step) else await step
            others = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
            await asyncio.gather(*others, return_exceptions=True)
            return got
        return asyncio.run(go())

    def take(self, frame):
        async def go():
            ds.accept(frame)
        self.run(go)

    def telegram(self, text, uid=OWNER_ID, chat=None):
        """One message through the gateway's own Telegram handler. Returns what came back."""
        said = []

        async def answer(t):
            said.append(t)

        async def action(*a, **k):
            return None
        message = types.SimpleNamespace(from_user=types.SimpleNamespace(id=uid), chat=types.SimpleNamespace(id=chat or uid),
                                        text=text, answer=answer, bot=types.SimpleNamespace(send_chat_action=action))
        router = cg._build_dispatcher().sub_routers[0]
        on_text = next(h.callback for h in router.message.handlers if h.callback.__name__ == "on_text")
        self.run(on_text(message))
        return "\n".join(said)

    def prompt(self):
        return "\n".join(str(m["content"]) for m in self.asked[-1]) if self.asked else ""


def envelope(key, asked=ASKED, said=SAID, hours=0.0, kind="turn", **over):
    at = (datetime.datetime.now(UTC) - datetime.timedelta(hours=hours)).isoformat()
    record = {**fact_seal.new_fact(asked, who=OWNER, tier="admin", reply=said, ts=at), "kind": kind, **over}
    return fact_seal.seal_fact(record, key)


def t_the_whole_way():
    """At the desk, over the bridge, into the database, and out again on his phone."""
    db = Database()
    with Cloud(db) as c, Desk():
        ds.set_change_hook(cg._save_desk_sync)
        os.environ.pop(FLAG, None)
        down, up, wire = asyncio.Queue(), asyncio.Queue(), []

        class DeskEnd:
            async def send(self, raw):
                wire.append(raw)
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
                await down.put(json.dumps(frame))

            async def receive_json(self):
                frame = await up.get()
                if frame is None:
                    raise cg.WebSocketDisconnect()
                return frame

        import websockets
        real = websockets.connect, cloud_bridge.fact_sink.install, cloud_bridge.fact_drain.handshake_frame, \
            cloud_bridge._tasks_and_reminders, cloud_bridge._watch_tasks, cloud_bridge._SYNC_SETTLE_S
        websockets.connect = lambda *a, **k: DeskEnd()
        cloud_bridge.fact_sink.install = lambda: None
        cloud_bridge.fact_drain.handshake_frame = lambda: {"type": "nothing"}
        cloud_bridge._tasks_and_reminders = lambda: (OWNER, [], [])
        cloud_bridge._watch_tasks = lambda: None
        cloud_bridge._SYNC_SETTLE_S = 0.0

        async def until(cond):
            for _ in range(300):
                if cond():
                    return True
                await asyncio.sleep(0.01)
            return False

        async def go():
            before = ds.begin(OWNER, "said before the link was up")
            ds.finish(before, "Noted, Sir.")
            cloud = asyncio.create_task(cg.desk_link(CloudEnd()))
            desk = asyncio.create_task(cloud_bridge._session("wss://nowhere", SECRET))
            check(await until(lambda: len(ds._turns) == 1), "what was said before the link came up is sent when it does")
            ds.finish(ds.begin(OWNER, ASKED), SAID)
            check(await until(lambda: len(ds._turns) == 2), "and the next turn as soon as it is over")
            check(await until(lambda: SAID and len(json.loads(db.state.get("desk_sync", "{}")).get("turns", [])) == 2),
                  "both are in the database")
            await down.put(None)
            await up.put(None)
            await asyncio.gather(cloud, desk)
        try:
            c.run(go)
        finally:
            (websockets.connect, cloud_bridge.fact_sink.install, cloud_bridge.fact_drain.handshake_frame,
             cloud_bridge._tasks_and_reminders, cloud_bridge._watch_tasks, cloud_bridge._SYNC_SETTLE_S) = real

        sent = "\n".join(wire)
        words = ("veranda", "sea green", "before the link", "Noted")
        check([w for w in words if w in sent] == [], "not a word of it is readable on the wire")
        check(db.holds(*words) == [], f"nor in the database ({db.holds(*words)})")
        check([w for w in words if w in c.log.getvalue()] == [], "nor in a log")
        row = json.loads(db.state["desk_sync"])
        check(all(set(t) == {"v", "id", "sealed"} for t in row["turns"]), f"a row is an id and a sealed blob ({[sorted(t) for t in row['turns']]})")
        check(cg._desk_ws is None, "the desk is gone")

        c.reply = "Two litres, Sir. The sea green."
        got = c.telegram("and how much of it")
        check(got == c.reply, f"he asks from his phone ({got!r})")
        prompt = c.prompt()
        check(ASKED in prompt and SAID in prompt and "before the link" in prompt, "the brain has what was said at the desk")
        check(prompt.index("before the link") < prompt.index(ASKED) < prompt.index("and how much of it"), "oldest first, then his question")
        check(db.holds("sea green", "veranda") == [], f"the answer that quotes it is not written as text ({db.holds('sea green')})")
        check([t for t in db.turns if t[1] == "user"] == [(OWNER_ID, "user", "and how much of it")], "what he typed is stored as before")

    with Cloud(db) as c:                                # a deploy: nothing in memory, the same database
        c.run(cg._restore_state)
        c.telegram("thanks, and the second coat")
        check(ASKED in c.prompt() and "Two litres, Sir. The sea green." in c.prompt(),
              "after a deploy he still has the turns and his own sealed answer")
        check(db.holds("sea green") == [], "and the next answer, which could quote that one, is sealed as well")
        check(all(t[2].startswith("sealed1:") for t in db.turns if t[1] == "assistant"), "every one of them")


def t_an_answer_outlives_the_turn_it_quotes():
    """The turns are gone after a day. What he answered with them is still in the chat, and the
    next answer can quote that."""
    db = Database()
    with Cloud(db) as c:
        c.take({"type": "desk_sync", "turns": [envelope(c.key())]})
        c.reply = "The sea green, Sir."
        c.telegram("which one was it")
        c.take({"type": "desk_sync", "off": True})
        c.reply = "The sea green, as I said, Sir."
        c.telegram("say that again")
        check("EARLIER AT HIS DESK" not in c.prompt() and "The sea green, Sir." in c.prompt(), "only his own answer is left of it")
        check(db.holds("sea green") == [], "the next answer is sealed as well")
    with Cloud(db, reply="The sea green, for the third time, Sir.") as c:
        c.run(cg._restore_state)
        c.telegram("and once more")
        check("as I said" in c.prompt() and db.holds("sea green") == [], "and so it is after a deploy")
    with Cloud(db, secret=SECRET + "-new") as c:
        c.telegram("which one was it")
        check("sealed1:" not in c.prompt() and "say that again" in c.prompt(), "with another secret the sealed answers are left out")


def t_nothing_without_a_key():
    for name, secret, env in (("no secret at all", "", {}), ("a short one", "fifteen-chars-x", {}),
                              ("a dedicated one that is too short", SECRET, {"SYNC_SEAL_KEY": "short"}),
                              ("the switch is off", SECRET, {FLAG: "false"})):
        with Cloud() as c:
            good = c.key()
            check(bool(good), "with a key it would work")
        with Cloud(secret=secret) as c:
            os.environ.update(env)
            check(c.key() == "" and not cg._desk_copy(), f"{name}: no key is offered to the desk")
            c.take({"type": "desk_sync", "turns": [envelope(good)], "tasks": envelope(good, kind="tasks")})
            check(ds.state() == {"turns": [], "tasks": None} and c.db.written == [], f"{name}: nothing is kept ({c.db.written})")
            check("refused" in c.log.getvalue() and SECRET not in c.log.getvalue(), f"{name}: and the log says so")
            got = c.telegram("what did we say at the desk")
            check(got == "Certainly, Sir." and "EARLIER AT HIS DESK" not in c.prompt(), f"{name}: he is answered as before")
            c.run(lambda: cg._history_add(OWNER_ID, "assistant", SAID, private=True))
            check(c.db.holds("sea green") == [] and "could not be sealed" in c.log.getvalue(),
                  f"{name}: a reply that has to be sealed is not stored at all")

    with Cloud() as c:
        key = c.key()
        real = fact_seal.seal_fact

        def broken(*a, **k):
            raise fact_seal.FactSealError(f"cannot seal {SAID}")
        fact_seal.seal_fact = broken
        try:
            c.run(lambda: cg._history_add(OWNER_ID, "assistant", SAID, private=True))
            check(c.db.written == [], "a seal that fails: no row")
            check("sea green" not in c.log.getvalue(), "and the error is not quoted, because it can hold the text")
            with Desk() as d:
                d.turn()

                async def go():
                    class Ws:
                        async def send(self, raw):
                            out.append(raw)
                    out = []
                    await cloud_bridge._sync_desk(Ws(), asyncio.Lock(), key)
                    return out
                real_watch, cloud_bridge._watch_tasks = cloud_bridge._watch_tasks, lambda: None
                try:
                    out = asyncio.run(asyncio.wait_for(go(), 5))
                finally:
                    cloud_bridge._watch_tasks = real_watch
                check(out == [], f"the desk sends nothing either ({len(out)})")
        finally:
            fact_seal.seal_fact = real
    check(cg.desk_sync is not None, "the gateway has the module")


def t_a_desk_that_is_switched_off_wipes():
    with Cloud() as c, Desk():
        ds.set_change_hook(cg._save_desk_sync)
        c.take({"type": "desk_sync", "turns": [envelope(c.key())]})
        check(len(c.db.get("desk_sync")["turns"]) == 1, "the cloud holds a turn")
        ds.finish(ds.begin(OWNER, ASKED), SAID)
        os.environ[FLAG] = "false"
        out = []

        class Ws:
            async def send(self, raw):
                out.append(json.loads(raw))
        real, cloud_bridge._watch_tasks = cloud_bridge._watch_tasks, lambda: None
        try:
            asyncio.run(asyncio.wait_for(cloud_bridge._sync_desk(Ws(), asyncio.Lock(), "unused"), 5))
        finally:
            cloud_bridge._watch_tasks = real
        check(out == [{"type": "desk_sync", "off": True}], f"the desk sends one word, and not the turn that waits ({out})")
        os.environ.pop(FLAG)
        c.take(out[0])
        check(c.db.get("desk_sync") == {"turns": [], "tasks": None}, f"and the database is empty ({c.db.get('desk_sync')})")

    db = Database()
    with Cloud(db) as c:
        c.take({"type": "desk_sync", "turns": [envelope(c.key())]})
    for name, env, secret in (("the switch is off", {FLAG: "false"}, SECRET), ("another secret", {}, SECRET + "-new")):
        copy = Database()
        copy.state.update(db.state)
        with Cloud(copy, secret=secret) as c:
            os.environ.update(env)
            c.run(cg._restore_state)
            check(copy.get("desk_sync") == {"turns": [], "tasks": None}, f"a restart with {name}: the old rows go ({copy.state})")


def t_bounded():
    db = Database()
    with Cloud(db) as c:
        key = c.key()
        c.take({"type": "desk_sync", "turns": [envelope(key, f"question {i}.", hours=20 - i) for i in range(9)]})
        c.take({"type": "desk_sync", "turns": [envelope(key, f"question {i}.", hours=20 - i) for i in range(9, 14)]})
        c.telegram("go on")
        check([i for i in range(14) if f"question {i}." in c.prompt()] == list(range(4, 14)), "ten turns are kept, the newest")
        check(len(db.get("desk_sync")["turns"]) == 10, "in the database too")
    with Cloud() as c:
        key = c.key()
        one = envelope(key, "a new one", hours=1)
        c.take({"type": "desk_sync", "turns": [envelope(key, "a day old", hours=24.1), one]})
        c.take({"type": "desk_sync", "turns": [one]})
        check(len(ds._turns) == 1, "a turn sent twice is one turn, and one of yesterday is none")
        c.telegram("go on")
        check("a new one" in c.prompt() and "a day old" not in c.prompt(), "24 hours")
        real = ds.time
        ds.time = types.SimpleNamespace(time=lambda: time.time() + 23.5 * 3600)
        try:
            async def sweep():
                ds.prune()
            c.run(sweep)
        finally:
            ds.time = real
        check(c.db.get("desk_sync")["turns"] == [], "its day is over: it leaves the database, though nobody asked anything")
        c.take({"type": "desk_sync", "turns": [envelope(key, "from the future", ts="2999-01-01T00:00:00+00:00")]})
        check(next(iter(ds._turns.values())).at <= time.time(), "a desk clock that runs ahead buys no time")
    with Cloud() as c:
        key = c.key()
        c.take({"type": "desk_sync", "turns": [envelope(key, f"{i} " + "word " * 70, "answer " * 55) for i in range(10)]})
        c.telegram("go on")
        block = next(m["content"] for m in c.asked[-1] if "EARLIER AT HIS DESK" in str(m["content"]))
        check(1000 < len(block) < 4600, f"ten long turns do not fill the prompt ({len(block)})")
    with Desk() as d:
        for i in range(14):
            ds.finish(ds.begin(OWNER, f"question {i}."), SAID)
        check([t["asked"] for t in ds._ring] == [f"question {i}." for i in range(4, 14)], "the desk holds ten as well")


def t_a_record_that_is_not_ours():
    with Cloud() as c:
        ds.configure("quite another secret, just as long")
        other, key = ds.public_key(), c.key()
        bad = [envelope(other), {"v": 1, "id": "x", "sealed": "bm90IHNlYWxlZA=="}, {"v": 1, "id": "y", "user_text": ASKED},
               envelope(key, kind="fact"), envelope(key, tier="vip_guest"), envelope(key, "long " * 200), envelope(key, ts="later"),
               None, 7, "text", {**envelope(key), "id": "0" * 32}]
        c.take({"type": "desk_sync", "turns": bad[:6]})
        c.take({"type": "desk_sync", "turns": bad[6:]})
        c.take({"type": "desk_sync", "turns": "text", "tasks": 5})
        c.take({"type": "desk_sync"})
        check(ds.state() == {"turns": [], "tasks": None} and c.db.written == [], f"none of them is kept ({len(ds._turns)})")
        check(ASKED not in c.log.getvalue() and "6 desk record(s)" in c.log.getvalue(), "they are counted, not quoted")
        c.take({"type": "desk_sync", "turns": [{**envelope(key), "note": ASKED}]})
        check(len(ds._turns) == 1 and c.db.holds("veranda") == [], "what stands beside a seal in the clear is not stored")
        with open(rig.HERE / "modules" / "desk_sync.py", encoding="utf-8") as f:
            check("quarantine(" not in f.read(), "and a bad record is not written to a file")


def t_nobody_else():
    with Cloud() as c:
        c.take({"type": "desk_sync", "turns": [envelope(c.key())]})
        c.telegram("go on")
        check(ASKED in c.prompt(), "the owner in his own chat has it")
        c.telegram("what did he say at the desk", uid=GUEST_ID)
        check("veranda" not in c.prompt() and "EARLIER AT HIS DESK" not in c.prompt(), "a guest has not")
        c.telegram("what did we say at the desk", chat=-100200300)
        check("veranda" not in c.prompt(), "nor has he in a group, where a guest can read the answer")
        n = len(c.asked)
        check(c.telegram("hello", uid=666) == "" and len(c.asked) == n, "a stranger is not answered at all")
        check(c.db.holds("veranda", "sea green") == [], "and nothing of it was written")


def t_the_app():
    from fastapi.testclient import TestClient
    with Cloud() as c:
        ds.accept({"type": "desk_sync", "turns": [envelope(c.key())]})
        client = TestClient(cg.app)
        with client.websocket_connect("/app-link?token=harness-app-token") as ws:
            ws.receive_json()
            ws.send_text("and how much of it")
            for _ in range(6):
                if "Certainly" in json.dumps(ws.receive_json()):
                    break
        check(ASKED in c.prompt() and SAID in c.prompt(), "his app gets them too")
        with contextlib.suppress(Exception):
            with client.websocket_connect("/app-link?token=wrong") as ws:
                ws.receive_json()
                check(False, "a wrong token opens nothing")


def t_a_silent_desk():
    """The link is up and nobody answers: the cloud does, as he would expect."""
    with Cloud() as c:
        c.take({"type": "desk_sync", "turns": [envelope(c.key())]})
        real = cg._DESK_REPLY_TIMEOUT

        class Ws:
            async def send_json(self, frame):
                pass
        cg._desk_ws, cg._DESK_REPLY_TIMEOUT = Ws(), 0.05
        try:
            c.telegram("and how much of it")
        finally:
            cg._desk_ws, cg._DESK_REPLY_TIMEOUT = None, real
        check(ASKED in c.prompt(), "with the turns")


def t_no_way_round_into_the_facts():
    """The model can ask for a fact to be stored, and that table is plain text."""
    with Cloud() as c:
        c.take({"type": "desk_sync", "turns": [envelope(c.key(), "I sold the boat to Ramen", "Congratulations, Sir.")]})
        c.reply = "Noted, Sir. [[REMEMBER: He sold his boat]] [[REMEMBER: His bike service is on the 3rd]]"
        got = c.telegram("remember that my bike service is on the 3rd")
        check(got == "Noted, Sir.", f"he is answered ({got!r})")
        check(c.db.facts == ["His bike service is on the 3rd"], f"the fact from the phone is stored, the one from the desk is not ({c.db.facts})")
        check("boat" not in c.log.getvalue(), "nor printed")
        c.reply = "[[LOOKUP: buyer of the boat Ramen]]"
        cg.WEB_LOOKUP, cg._web_lookup, real = True, (lambda q: ""), cg._web_lookup
        try:
            c.telegram("look that up")
        finally:
            cg._web_lookup = real
        check("Ramen" not in c.log.getvalue(), "a search that the model asks for does not put it in the log")
    with Cloud() as c:
        c.reply = "Noted, Sir. [[REMEMBER: He sold his boat]]"
        c.telegram("I sold my boat")
        check(c.db.facts == ["He sold his boat"], "without a desk copy facts are stored as before")
        check(c.db.turns[-1][2] == "Noted, Sir.", "and so is the answer")


def t_health():
    from fastapi.testclient import TestClient
    with Cloud() as c:
        ds.accept({"type": "desk_sync", "turns": [envelope(c.key())]})
        for path in ("/health", "/"):
            got = TestClient(cg.app).get(path)
            raw, body = got.text.lower(), got.json()
            told = [w for w in ("veranda", "sea green", "zebulon", "persephone", "madam", "vip_guest", "admin", "sealed1", OWNER.lower(),
                                SECRET, c.key().lower()) if w in raw]
            check(told == [], f"GET {path} has no turn, name, role or key in it ({told})")
            check(body["identities"] == 2 and type(body["identities"]) is int, f"people are a number ({body['identities']!r})")
            check(body["desk_sync"] is True, f"the copy is a yes or a no ({body['desk_sync']!r})")
        os.environ[FLAG] = "false"
        check(TestClient(cg.app).get("/health").json()["desk_sync"] is False, "and it says no when it is switched off")


if __name__ == "__main__":
    if ds is None:
        print("modules/desk_sync.py does not exist")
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
