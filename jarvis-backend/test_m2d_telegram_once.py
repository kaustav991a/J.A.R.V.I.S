import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_m2d_telegram_once.py - one question on Telegram, one answer (M2D, task 1).

On 2026-12-28 one question was answered twice, five minutes apart, in different words. Two ways
lead there, and both are closed:

  * Telegram sends an update again when its 200 is late. The 200 waited for the whole turn and
    nothing looked at the update_id. Now the 200 goes out first, and an id runs once;
  * a desk that is silent for 45 seconds is answered for by the cloud, and its own late answer
    was passed on as well. Now that one is dropped.

Also: a request to Groq or Gemini has a time limit, a turn in the background is held, logged and
ended at shutdown, and no log line quotes a conversation.

Real: the webhook route, aiogram's dispatcher and handlers, the desk link, the watchdog, the brain
path, Groq's SDK (against a server in this process that never answers). Not real: the models, the
database, Telegram's side, Gemini's SDK. No network, no .env, no row in logs/.

Run: venv\\Scripts\\python.exe test_m2d_telegram_once.py
"""
import asyncio
import contextlib
import json
import os
import socket
import sys
import threading
import time
import traceback
import types

import test_m2b_desk_sync as sync        # first: it isolates .env and logs/, and has the cloud rig

import httpx  # noqa: E402
from aiogram import Bot  # noqa: E402
from aiogram.client.session.base import BaseSession  # noqa: E402

cg, rig, Cloud, OWNER_ID = sync.cg, sync.rig, sync.Cloud, sync.OWNER_ID
HEADER = {"X-Telegram-Bot-Api-Secret-Token": "header-of-this-harness"}
ASKED = "What did I say I'm doing tonight?"
_checks = 0
_fails: list[str] = []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}", file=sys.__stdout__)


class Telegram(BaseSession):
    """Telegram's side of the bot: keeps what is sent, or refuses it."""

    def __init__(self):
        super().__init__()
        self.sent, self.down = [], False

    async def close(self):
        pass

    async def stream_content(self, *a, **k):
        yield b""

    async def make_request(self, bot, method, timeout=None):
        if type(method).__name__ == "SendMessage":
            if self.down:
                raise OSError("no route to Telegram")
            self.sent.append(method.text)
        return True


def update(n, text=ASKED, uid=OWNER_ID):
    return {"update_id": n, "message": {"message_id": n, "date": 1798462980, "chat": {"id": uid, "type": "private"},
                                        "from": {"id": uid, "is_bot": False, "first_name": "Z"}, "text": text}}


@contextlib.contextmanager
def webhook():
    """The gateway with its real webhook route. The brain waits for `c.gate`, a second at most."""
    names = ("_ensure_bot", "WEBHOOK_SECRET_TOKEN", "_complete", "_DESK_REPLY_TIMEOUT")
    with Cloud() as c:
        real = {k: getattr(cg, k) for k in names}
        c.tg, c.gate, c.thought = Telegram(), threading.Event(), []
        bot, dp = Bot("42:HARNESS", session=c.tg), cg._build_dispatcher()
        c.dp = dp

        def complete(messages, *a, **k):
            c.asked.append(messages)
            c.gate.wait(1.0)
            c.thought.append(len(c.asked))
            return f"wording number {len(c.asked)}"
        cg._ensure_bot, cg.WEBHOOK_SECRET_TOKEN, cg._complete = lambda: (bot, dp), HEADER["X-Telegram-Bot-Api-Secret-Token"], complete
        getattr(cg, "_updates_seen", {}).clear()
        getattr(cg, "_answered_here", {}).clear()

        async def post(body, headers=HEADER):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=cg.app), base_url="http://harness") as http:
                raw = body if isinstance(body, bytes) else json.dumps(body).encode()
                return (await http.post(cg.WEBHOOK_PATH, content=raw, headers=headers)).status_code
        c.post = post
        try:
            yield c
        finally:
            for k, v in real.items():
                setattr(cg, k, v)


async def until(cond):
    for _ in range(300):
        if cond():
            return True
        await asyncio.sleep(0.01)
    return False


def rows(c):
    return [r for _, r, _ in c.db.turns]


# ── one update, one turn ─────────────────────────────────────────────────────

def t_the_same_update_again():
    """Before the first is done, and after it."""
    with webhook() as c:
        async def go():
            first = await c.post(update(1))
            check(first == 200 and c.thought == [], "200 comes while the brain is still thinking")
            check(await until(lambda: c.asked), "the turn runs after it")
            check(await c.post(update(1)) == 200 and c.thought == [], "sent again in the meantime: 200 at once")
            c.gate.set()
            await until(lambda: len(rows(c)) >= 2 and c.tg.sent)
            check(await c.post(update(1)) == 200, "sent again when it is over: 200")
            await asyncio.sleep(0.05)
        c.run(go)
        check(len(c.asked) == 1, f"one brain call ({len(c.asked)})")
        check(c.tg.sent == ["wording number 1"], f"one message ({c.tg.sent})")
        check(rows(c) == ["user", "assistant"], f"two rows ({rows(c)})")
        check(ASKED not in c.log.getvalue(), "the log does not say what he asked")


def t_the_same_update_at_once():
    with webhook() as c:
        async def go():
            got = await asyncio.gather(*(c.post(update(2)) for _ in range(8)))
            check(got == [200] * 8 and c.thought == [], f"eight at once: every one has its 200 first ({got})")
            c.gate.set()
        c.run(go)
        check((len(c.asked), c.tg.sent, rows(c)) == (1, ["wording number 1"], ["user", "assistant"]),
              f"and it runs once ({len(c.asked)} calls, {len(c.tg.sent)} messages, {len(rows(c))} rows)")


def t_two_updates_are_two_turns():
    with webhook() as c:
        c.gate.set()

        async def go():
            for n in (3, 4):
                await c.post(update(n))
                await until(lambda: len(c.tg.sent) == n - 2)
        c.run(go)
        check(len(c.asked) == 2 and len(c.tg.sent) == 2, "the same words in a new message are a new question")


def t_what_is_remembered():
    with webhook():
        check(cg._first_sight(10) and not cg._first_sight(10), "an id is new once")
        for n in range(100, 1600):
            cg._first_sight(n)
        check(len(cg._updates_seen) == 1000, f"the last thousand are kept ({len(cg._updates_seen)})")
        check(not cg._first_sight(1599) and not cg._first_sight(600), "the newest and the oldest of them")
        check(cg._first_sight(10), "one from before that is forgotten")
        cg._updates_seen.clear()
        cg._first_sight(20)
        cg._updates_seen[20] -= 29 * 60
        check(not cg._first_sight(20), "after 29 minutes it is known")
        cg._updates_seen[20] -= 2 * 60
        check(cg._first_sight(21) and list(cg._updates_seen) == [21], "after 31 it is not")


def t_what_is_no_update():
    with webhook() as c:
        c.gate.set()

        async def go():
            check(await c.post(update(5), headers={}) == 403, "no header")
            check(await c.post(update(5), headers={"X-Telegram-Bot-Api-Secret-Token": "guess"}) == 403, "a wrong header")
            check(await c.post(b"{not json veranda") == 400, "not JSON")
            check(await c.post(b"\xff\xfe") == 400, "not text")
            check(await c.post({"message": {"text": "veranda"}}) == 400, "no update_id")
            check(c.asked == [] and not cg._updates_seen, "none of them runs, and none of them uses the id up")
            check(await c.post(update(5)) == 200, "the real one")
        c.run(go)
        check(len(c.tg.sent) == 1 and "veranda" not in c.log.getvalue(), "is answered, and the log quotes nothing")


# ── the turn in the background ───────────────────────────────────────────────

def t_a_turn_that_fails():
    with webhook() as c:
        c.gate.set()

        async def go():
            c.tg.down = True
            check(await c.post(update(6, "the veranda")) == 200, "200, whatever becomes of the turn")
            check(await until(lambda: "update 6 failed" in c.log.getvalue()), "a turn that fails says so")
            check(await until(lambda: not cg._turns), "and is let go")
            c.tg.down = False
            await c.post(update(7))
        c.run(go)
        log = c.log.getvalue()
        check(".py:" in log.split("update 6 failed")[1].splitlines()[0] and "veranda" not in log and "no route" not in log,
              "with the kind of error and the line, not its words")
        check(len(c.tg.sent) == 1, "the next one is answered")


def t_the_task_is_held():
    with webhook() as c:
        async def go():
            await c.post(update(8))
            check(await until(lambda: c.asked) and len(cg._turns) == 1, "a running turn is in the set")
            c.gate.set()
            check(await until(lambda: not cg._turns), "and leaves it when it is done")
        c.run(go)


def t_a_shutdown():
    for name, grace, answered in (("one that is nearly done", 3.0, True), ("one that hangs", 0.05, False)):
        with webhook() as c:
            real, cg._TURN_GRACE_S = cg._TURN_GRACE_S, grace

            async def go():
                if not answered:
                    c.dp.feed_update = lambda *a, **k: asyncio.Event().wait()
                await asyncio.wait_for(c.post(update(9)), 3)
                await asyncio.sleep(0.02)
                threading.Timer(0.1, c.gate.set).start()
                began = time.monotonic()
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(cg._shutdown(), 4)
                check(time.monotonic() - began < 3.5, f"{name}: the shutdown ends by itself")
                left = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
                check(left == [], f"{name}: nothing is left running ({len(left)})")
                for t in left:
                    t.cancel()
            try:
                c.run(go)
            finally:
                cg._TURN_GRACE_S = real
            check(bool(c.tg.sent) == answered, f"{name}: answered {answered} ({c.tg.sent})")
            check(("cut off by the shutdown" in c.log.getvalue()) != answered, f"{name}: the log says it if it was cut off")


# ── a brain that does not answer ─────────────────────────────────────────────

def t_the_clients_have_a_limit():
    import groq
    seen = {}

    class Stop(Exception):
        pass

    def client(name):
        def make(**kw):
            seen[name] = kw
            raise Stop()
        return make
    genai = types.ModuleType("google.genai")
    genai.Client = client("gemini")
    google = types.ModuleType("google")
    google.genai = genai
    was = {k: sys.modules.get(k) for k in ("google", "google.genai")}
    real = groq.Groq, cg._KEYS, cg._GEMINI_KEYS
    groq.Groq, cg._KEYS, cg._GEMINI_KEYS = client("groq"), ["k"], ["k"]
    sys.modules.update({"google": google, "google.genai": genai})
    try:
        for call in (cg._run_rotated, cg._run_gemini):
            with contextlib.suppress(Stop):
                call(lambda c: None)
    finally:
        groq.Groq, cg._KEYS, cg._GEMINI_KEYS = real
        for k, v in was.items():
            sys.modules.pop(k) if v is None else sys.modules.update({k: v})
    limit = getattr(cg, "_BRAIN_TIMEOUT_S", None)
    check(limit is not None and 25 <= limit <= 35, f"30 s unless it is set ({limit})")
    got = seen["groq"].get("timeout")
    check(got is not None and got.read == limit and got.connect == 5.0, f"Groq gets it, in seconds ({got})")
    check(seen["gemini"].get("http_options") == {"timeout": (limit or 0) * 1000}, f"Gemini gets it, in milliseconds ({seen['gemini'].get('http_options')})")
    name = "CLOUD_BRAIN_TIMEOUT_SECS"
    source = (rig.HERE / "cloud_gateway.py").read_text(encoding="utf-8")
    check(f'_int_env("{name}", 30, floor=5)' in source, "it can be set on Render")
    was = os.environ.get(name)
    try:
        for value, want in (("25", 25), ("0", 5), ("soon", 30), ("", 30)):
            os.environ[name] = value
            check(cg._int_env(name, 30, floor=5) == want, f"{name}={value!r} is {want}")
    finally:
        os.environ.pop(name) if was is None else os.environ.update({name: was})


def t_a_brain_that_hangs():
    """Groq's own SDK, against a server that takes the request and says nothing."""
    server = socket.create_server(("127.0.0.1", 0))
    held = []

    def serve():
        with contextlib.suppress(OSError):
            while True:
                held.append(server.accept()[0])
    threading.Thread(target=serve, daemon=True).start()
    env = dict(os.environ)
    os.environ["GROQ_BASE_URL"] = f"http://127.0.0.1:{server.getsockname()[1]}"
    real = cg._KEYS, getattr(cg, "_BRAIN_TIMEOUT_S", None)
    cg._KEYS, cg._BRAIN_TIMEOUT_S = ["k"], 0.2
    done = threading.Event()
    got = []

    def ask():
        try:
            cg._groq_complete([{"role": "user", "content": "hello"}])
        except Exception as e:  # noqa: BLE001
            got.append(type(e).__name__)
        done.set()
    try:
        threading.Thread(target=ask, daemon=True).start()
        check(done.wait(12) and got == ["APITimeoutError"], f"it is given up, with its two more tries ({got})")
        check(len(held) == 3, f"three tries reached the server ({len(held)})")
    finally:
        cg._KEYS, cg._BRAIN_TIMEOUT_S = real
        os.environ.clear()
        os.environ.update(env)
        server.close()
        for s in held:
            s.close()


# ── a desk that answers too late ─────────────────────────────────────────────

class SlowDesk:
    """The desk's end of the link. It takes a command and answers when the test says so."""
    client = None

    def __init__(self, c):
        self.headers, self.got, self.frames = {"x-bridge-secret": c.secret}, [], asyncio.Queue()

    async def accept(self):
        pass

    async def close(self, code=0):
        pass

    async def send_json(self, frame):
        if frame.get("type") == "cmd":
            self.got.append(frame)

    async def receive_json(self):
        frame = await self.frames.get()
        if frame is None:
            raise cg.WebSocketDisconnect()
        return frame

    def says(self, *texts, to=-1, done=True):
        cmd = self.got[to]
        for frame in [{"type": "reply", "text": t} for t in texts] + [{"type": "done"}] * done:
            self.frames.put_nowait({**frame, "req_id": cmd["req_id"], "chat_id": cmd["chat_id"]})


def with_a_slow_desk(story, window=0.1):
    """Run `story(c, desk)` over the real link, with a watchdog that waits `window` seconds."""
    with webhook() as c:
        cg._DESK_REPLY_TIMEOUT = window
        c.gate.set()

        async def go():
            desk = SlowDesk(c)
            link = asyncio.create_task(cg.desk_link(desk))
            await until(lambda: cg._desk_ws is desk)
            await story(c, desk)
            await desk.frames.put(None)
            await link
        c.run(go)
        return c


def t_a_late_desk():
    async def story(c, desk):
        await c.post(update(11))
        check(await until(lambda: c.tg.sent), "the desk is silent, and the cloud answers")
        check(await until(lambda: not cg._pending_reqs), "the watchdog is done")
        before = list(c.db.turns)
        desk.says("You said the cinema, Sir.", "At eight.")
        desk.frames.put_nowait({"type": "notify", "req_id": desk.got[-1]["req_id"], "chat_id": desk.got[-1]["chat_id"]})
        check(await until(lambda: desk.frames.empty()), "then the desk answers")
        await asyncio.sleep(0.05)
        check(c.tg.sent == ["wording number 1"], f"he has one answer ({c.tg.sent})")
        check(c.db.turns == before, f"and no row is added ({len(c.db.turns) - len(before)})")
        cg._DESK_REPLY_TIMEOUT = 5.0
        await c.post(update(12, "and tomorrow"))
        await until(lambda: len(desk.got) == 2)
        desk.says("The dentist, Sir.", "At ten.")
        check(await until(lambda: len(c.tg.sent) == 3), "the link goes on: the next answer of the desk arrives, in both pieces")
        check(c.tg.sent[1:] == ["The dentist, Sir.", "At ten."] and len(c.asked) == 1, f"and the cloud keeps out of it ({c.tg.sent})")
    c = with_a_slow_desk(story)
    log = c.log.getvalue()
    check("late desk answer to request" in log and "cinema" not in log, "the log says that one was dropped, and not what it said")


def t_a_desk_that_wakes_while_the_cloud_thinks():
    async def story(c, desk):
        c.gate.clear()
        await c.post(update(13))
        check(await until(lambda: c.asked), "the cloud has begun")
        desk.says("You said the cinema, Sir.")
        await until(lambda: desk.frames.empty())
        await asyncio.sleep(0.05)
        c.gate.set()
        await until(lambda: "wording number 1" in c.tg.sent)
        check(c.tg.sent == ["wording number 1"], f"one answer ({c.tg.sent})")
    with_a_slow_desk(story)


def t_a_desk_in_the_last_moment():
    """Its answer and the end of the window in the same turn of the loop."""
    async def story(c, desk):
        await c.post(update(14))
        await until(lambda: desk.got and cg._pending_reqs)
        await asyncio.sleep(0.02)
        desk.says("You said the cinema, Sir.")
        time.sleep(0.25)
        await until(lambda: c.tg.sent)
        await asyncio.sleep(0.2)
        check(c.tg.sent == ["You said the cinema, Sir."] and c.asked == [], f"the desk's, and only that ({c.tg.sent})")
    with_a_slow_desk(story, window=0.2)


def t_a_fallback_that_did_not_arrive():
    async def story(c, desk):
        c.tg.down = True
        await c.post(update(15))
        await until(lambda: "fallback send failed" in c.log.getvalue() and not cg._pending_reqs)
        c.tg.down = False
        desk.says("You said the cinema, Sir.")
        check(await until(lambda: c.tg.sent == ["You said the cinema, Sir."]), f"he has nothing yet, so the late one is passed on ({c.tg.sent})")
    with_a_slow_desk(story)


def t_the_list_of_late_ones_is_bounded():
    async def story(c, desk):
        cg._answered_here.update(dict.fromkeys(range(-600, -100)))
        await c.post(update(16))
        await until(lambda: c.tg.sent)
        check(len(cg._answered_here) == 500 and desk.got[-1]["req_id"] in cg._answered_here and -600 not in cg._answered_here,
              f"five hundred, the oldest goes ({len(cg._answered_here)})")
    with_a_slow_desk(story)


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
