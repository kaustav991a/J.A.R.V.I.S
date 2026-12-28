import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_m2a_look.py - "look at this": what he holds up now, and never behind a lock (M2A, task 2).

  * "What is this", "read this label" and "what does this say" went to a model, which has
    no eyes. They are a look now, when that is all he says and he is at the desk.
  * A look got whatever picture the camera bus held, up to 3 s old: the desk before he
    lifted the thing. Now the picture is younger than the question, or he says he has none.
  * "What brand is it?" after a look had only "[Executed: look. Done.]" to go on.
  * A look typed at a desk that he had locked himself was answered: it described the room.

Real: fast_path, brain, memory, camera_owner and the frame bus, ActionEngine._look, the engine
around it, the voice loop and the typed door of main.py (lifted from the source), the locks.
Not real: the webcam, the vision model, the overlay's process. No network, no .env, no log row.

Run: venv\\Scripts\\python.exe test_m2a_look.py
"""
import ast
import asyncio
import base64
import contextlib
import inspect
import io
import json
import sys
import threading
import time
import traceback
import types

import test_desk_lock_gate as gate              # first: it isolates .env and logs/
import test_absence_lock as doors
import test_screen_answer_memory as screen

import cv2  # noqa: E402
import numpy as np  # noqa: E402

import action_engine  # noqa: E402
import brain  # noqa: E402
import memory  # noqa: E402
from modules import absence_lock, camera_owner, fast_path, frame_bus, llm_router  # noqa: E402

rig = gate.rig
MAIN = ast.parse((rig.HERE / "main.py").read_text(encoding="utf-8"))
SAW = "CAMERA VIEW (one frame, just now): a red can with 'Kestrel Tonic' on it and 'NET 330 ml' in small print."
_checks = 0
_fails: list[str] = []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}", file=sys.__stdout__)


# ── which words are a look ───────────────────────────────────────────────────

NEW = ("what is this", "What's this?", "Jarvis, what is this", "hey what is this thing", "yeah what what is this",
       "can you tell me what this is", "what is this object", "read this label", "read me this label", "Read this label for me please",
       "can you read this label", "what does this say", "what does this label say", "can you read what this says",
       "what does this say here", "what is this what is this")
OLD = ("look at this", "what am I holding", "can you see me", "what's in my hand", "what do you see")
SCREEN = ("what is this error", "what does this error say", "look at this error on my screen", "what's on my screen")
NOT = ("look at this document", "look at this page", "read this page", "read this document", "what does this document say",
       "what does this page say", "what is this website about", "what is this song", "what is this file", "read this email",
       "what does this say about me", "what does that say", "what is that", "what is it", "what is this about",
       "what is this code doing", "why does this say no", "what is this week's plan", "read this", "read this label on the website")


def actions(said, door):
    memory.clear_working_memory()
    with contextlib.redirect_stdout(io.StringIO()), screen.model([]):
        if door == "whole":
            out = brain.process_command(said)
        else:
            out = next((e[1] for e in brain.process_command_stream(said, cancel=threading.Event()) if e[0] == "action"), "")
    memory.clear_working_memory()
    try:
        return [a["action_type"] for a in json.loads(out)["actions"]]
    except (ValueError, TypeError, KeyError):
        return []


def t_the_words():
    for said in NEW + OLD:
        check(fast_path.look_intent(said), f"{said!r} is a look")
    for said in NOT + SCREEN:
        check(not fast_path.look_intent(said), f"{said!r} is not a look")
    for door in ("whole", "stream"):
        for said in ("what is this", "read this label", "what does this say", "look at this"):
            got = actions(said, door)
            check(got == ["look"], f"{door}: {said!r} takes a picture, no model decides ({got})")
        for said in SCREEN[1:3]:
            got = actions(said, door)
            check(got == ["read_screen"], f"{door}: {said!r} still reads the screen ({got})")


def on_the_phone(fn, *a):
    async def go():
        absence_lock.mark_phone_turn()
        return await asyncio.to_thread(fn, *a)
    return asyncio.run(go())


def t_on_the_phone_this_is_the_chat():
    check(not on_the_phone(fast_path.look_intent, "what is this"), "'what is this' on the phone is about the chat")
    check(on_the_phone(fast_path.look_intent, "what am I holding") and on_the_phone(fast_path.look_intent, "look at this"),
          "the looks that worked from the phone still do")
    check(fast_path.look_intent("what is this"), "and the desk is not the phone after that")


# ── the picture ──────────────────────────────────────────────────────────────

def picture(grey):
    return np.full((48, 64, 3), grey, np.uint8)


class Webcam:
    """One open at a time. It is dark at first, as a webcam is. `opens` counts."""

    def __init__(self, dark_s=0.25):
        self.opens, self.clashes, self.open, self.dark_s = 0, 0, False, dark_s

    def __call__(self):
        self.clashes += self.open
        self.opens, self.open, self.since = self.opens + 1, True, time.monotonic()
        return self, 0

    def read(self):
        return True, picture(5 if time.monotonic() - self.since < self.dark_s else 200)

    def release(self):
        self.open = False


class Eyes:
    """`_look` over the real owner and bus. `seen` is how bright each picture was that the
    vision model got; `cam` is the webcam, which only the owner may open."""

    def __enter__(self):
        self.seen, self.cam, self.log = [], Webcam(), io.StringIO()
        self.saved = (llm_router.universal_vision_call, camera_owner._default_open)

        def vision(prompt, img_b64, **kw):
            img = cv2.imdecode(np.frombuffer(base64.b64decode(img_b64), np.uint8), cv2.IMREAD_COLOR)
            self.seen.append(int(img.mean()))
            return "A red can."
        llm_router.universal_vision_call, camera_owner._default_open = vision, self.cam
        self.rest()
        self.quiet = contextlib.redirect_stdout(self.log)
        self.quiet.__enter__()
        return self

    def rest(self):
        camera_owner.release()
        end = time.monotonic() + 3
        while camera_owner.owning() and time.monotonic() < end:
            time.sleep(.01)
        camera_owner._held = None
        frame_bus.clear()

    def __exit__(self, *exc):
        self.quiet.__exit__(*exc)
        self.rest()
        llm_router.universal_vision_call, camera_owner._default_open = self.saved

    def look(self, words="what is this"):
        return action_engine.ActionEngine._look(None, words)


@contextlib.contextmanager
def another_owner(every_s, first=0.0):
    """The gesture camera or the ambient one: it has the device, and publishes. The first
    picture (grey 50) is there before anybody asks, the later ones are 200."""
    stop = threading.Event()
    camera_owner.hold("the gesture camera", lambda: not stop.is_set())
    frame_bus.publish(picture(50), source="gesture")

    def run():
        stop.wait(first)
        while not stop.is_set():
            frame_bus.publish(picture(200), source="gesture")
            stop.wait(every_s)
    t = threading.Thread(target=run, daemon=True)
    t.start()
    try:
        yield
    finally:
        stop.set()
        t.join(2)


def near(got, want):
    return len(got) == 1 and abs(got[0] - want) < 8


def t_never_the_picture_from_before_the_question():
    for age in (0.05, 0.3, 1.2):
        with Eyes() as e, another_owner(0.1, first=age + 0.3):
            time.sleep(age)
            out = e.look()
            check(near(e.seen, 200) and out.startswith("CAMERA VIEW"), f"a picture {age} s old is not used, the next one is ({e.seen}, {out[:60]!r})")
            check(e.cam.opens == 0, "and nobody opens the camera a second time")
    with Eyes() as e, another_owner(9, first=2.2):              # ambient vision: one picture in a while
        out = e.look()
        check(near(e.seen, 200) and e.cam.opens == 0, f"a slow owner is waited for ({e.seen}, {e.cam.opens} opens)")


def t_a_camera_that_was_off():
    with Eyes() as e:
        out = e.look()
        check(near(e.seen, 200), f"the first dark pictures are not used ({e.seen}, {out[:60]!r})")
        out = e.look("read this label")
        check(len(e.seen) == 2 and e.cam.opens == 1, f"a second look uses the camera that is on ({e.cam.opens} opens)")
        with contextlib.ExitStack() as every:
            asks = [threading.Thread(target=e.look) for _ in range(4)]
            every.callback(lambda: [t.join(9) for t in asks])
            for t in asks:
                t.start()
        check(len(e.seen) == 6 and e.cam.opens == 1 and e.cam.clashes == 0, f"four at once: still one ({len(e.seen)} answers, {e.cam.opens} opens)")


def t_no_new_picture_is_said():
    fresh = getattr(camera_owner, "fresh_frame", None)
    check(fresh is not None, "there is one door for a new picture")
    if fresh is None:
        return
    camera_owner.fresh_frame = lambda wait_s=8.0: fresh(wait_s=0.6)
    try:
        with Eyes() as e, another_owner(9, first=9):            # it has the device and is stuck
            out = e.look()
            check(e.seen == [] and out.startswith("LOOK FAILED"), f"a stuck camera: no old picture is described ({e.seen}, {out!r})")
            check(e.cam.opens == 0, "and it is not opened on top of its owner")
        with Eyes() as e:
            def no_camera():
                raise RuntimeError("no device present")
            camera_owner._default_open = no_camera
            out = e.look()
            check(e.seen == [] and "no device present" in out, f"no camera: he says why ({out!r})")
    finally:
        camera_owner.fresh_frame = fresh


# ── what he saw, for the next question ───────────────────────────────────────

def t_the_next_turn_knows_what_he_saw():
    real = rig.conversation

    def with_look(ear, script, **over):
        return real(ear, script, **{**over, "DATA_ACTIONS": {"read_screen", "look"}})
    said = "That is a can of Kestrel Tonic, Sir."
    rig.conversation, screen.ANSWER, kept = with_look, said, screen.ANSWER
    did = []
    try:
        with screen.fresh():
            seen, _ = screen.talk("what is this", "what brand is it", "read the small text", screen=lambda t: SAW, did=did)
            check([a for a, _t in did] == ["look"], f"one look, and the follow-ups ask no camera ({did})")
            check(len(seen) == 2, f"the look asks no model for words, each follow-up does ({len(seen)})")
            for i, messages in enumerate(seen):
                got = " | ".join(str(m["content"]) for m in messages if m["role"] == "assistant")
                check(said in got and "NET 330 ml" in got, f"follow-up {i + 1} has what he said and what was seen ({got[:140]!r})")
            check("NET 330 ml" not in str([m["content"] for m in memory.get_working_memory()]),
                  "what stood on it is data: it is not in the text that locks, proves or reaches the disk")
    finally:
        rig.conversation, screen.ANSWER = real, kept
    remember = screen.lifted("_remember_screen_answer")
    with screen.fresh(("user", "what is this"), ("assistant", "[Executed: look. Done.]"), user="MOUSUMI"):
        remember([("look", SAW)], said, "KAUSTAV")
        check(said not in screen.history("MOUSUMI"), "his look is not told in another chat")


# ── behind a lock ────────────────────────────────────────────────────────────

def typed_door(d):
    """The typed door with its real login gate. Past the lock, Reached is raised."""
    from modules import backdoor_gate

    def now():
        raise doors.Reached
    c = doors.doors(d)
    door = next(r.endpoint for r in c.app.routes if getattr(r, "path", "") == "/api/backdoor")
    door.__globals__.update(backdoor_gate=backdoor_gate, fast_path=fast_path,
                            _dt=types.SimpleNamespace(datetime=types.SimpleNamespace(now=now)))
    return c


def t_a_typed_look_behind_each_lock():
    for which in gate.LOCKS:
        with gate.Desk(which) as lock, doors.Desk() as d:
            c = typed_door(d)
            for said in ("look at this", "what is this", "can you see me"):
                check(doors.post(c, d, "/api/backdoor", command=said)[0] == "RAN", f"{which}, open: {said!r} runs")
            lock.set(True)
            for said in ("look at this", "What is this?", "read this label", "can you see me", "what am I holding"):
                status, answer = doors.post(c, d, "/api/backdoor", command=said)
                check(status == 423 and answer.get("ok") is False, f"{which}, locked: {said!r} is refused ({status}, {answer})")
            check("holding" not in d.log.getvalue(), "and what was typed is not logged")
            if which in gate.SOFT:
                for said in ("unlock the desk", "open notepad", "what's on my calendar"):
                    check(doors.post(c, d, "/api/backdoor", command=said)[0] == "RAN", f"{which}: {said!r} still works, or it could not be opened")
            lock.set(False)
            check(doors.post(c, d, "/api/backdoor", command="look at this")[0] == "RAN", f"{which}, open again: a look runs")


def t_a_look_that_a_model_decides_on():
    engine = action_engine.ActionEngine.__new__(action_engine.ActionEngine)
    source = inspect.getsource(action_engine.ActionEngine)
    check("asyncio.to_thread(self._look, target)" in source, "the engine takes the caller's context along")

    async def through_the_engine(phone):
        absence_lock.mark_phone_turn(phone)
        return await asyncio.to_thread(engine._look, "describe the room")

    for which in gate.LOCKS:
        with gate.Desk(which) as lock, Eyes() as e:
            lock.set(True)
            out = asyncio.run(through_the_engine(False))
            check(out.startswith("LOOK FAILED") and "locked" in out and e.seen == [] and e.cam.opens == 0,
                  f"{which}: no picture is taken at the desk ({out!r}, {e.cam.opens} opens)")
            out = asyncio.run(through_the_engine(True))
            check(out.startswith("CAMERA VIEW") and len(e.seen) == 1, f"{which}: his phone still looks ({out[:60]!r})")


def t_the_face_still_unlocks():
    node = next(n for n in ast.walk(MAIN) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                and any("/api/camera/stream" in ast.unparse(x) for x in n.decorator_list))
    check("absence_lock" not in ast.unparse(node) and "_refused_while_locked" not in ast.unparse(node),
          "the camera stream for the face scan asks no lock")


if __name__ == "__main__":
    for _name, _fn in [(n, f) for n, f in list(globals().items()) if n.startswith("t_")]:
        try:
            _fn()
        except BaseException:  # noqa: BLE001 -- a raising test is one failed check
            _checks += 1
            _fails.append(_name)
            print(f"FAIL  {_name} raised", file=sys.__stdout__)
            traceback.print_exc(file=sys.__stdout__)
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    sys.exit(1 if _fails else 0)
