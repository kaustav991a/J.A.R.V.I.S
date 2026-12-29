"""
task_control.py -- his say over the queue: hand a long job to it, approve, deny, cancel (M4A)
=============================================================================================

TWO HALVES.

`run()` is how a door (the voice loop, the typed one, his phone) runs an action. A long tool
is not run there: it goes to the queue, with the rest of its plan behind it, and he gets "On
it, Sir" at once instead of a turn that hangs for ten minutes. Everything else runs in its
`engine_turn`, and if a queued step has the desk just then, he is told.

`VOICE.heard()` is "approve", "deny" and "cancel" by voice. The phone and the keyboard have
had "approve task 3fa9c2d1" all along; nobody can say that, and no speech recognition writes
it down. Aloud a task is named by what it is about, or not at all when there is only one.

APPROVING ALOUD TAKES TWO TURNS, unless he gives the id. What he heard of the question was cut
to two sentences, so a bare "approve" may be about words he has not been told. The step is
read out as it stands, and the yes after that is the approval. The id is only printed below
the whole text (HUD, phone), so whoever says it has seen it.

Nobody else's yes counts: not behind a lock, not with another person logged in, and with
somebody else in front of the camera a voice is not proof that it was his.
"""
from __future__ import annotations

import asyncio
import re
import time
from typing import Any, Callable, Optional

from modules.fact_sink import OWNER
from modules.session_manager import EngineBusy, engine_turn

#: Minutes, not seconds. They run in the queue, whoever asks for them.
LONG_TOOLS = frozenset({"run_autopilot", "self_improve", "agentic_gui_task"})

ACK = "On it, Sir. I'll update you shortly."
BUSY = ("I'm in the middle of a queued step at the desk, Sir, and did not start that. "
        "Ask me again in a moment, or say 'cancel the task'.")
NOT_HIS = "I'm afraid I cannot perform that action without direct authorization from Sir."
WAIT_AT_DESK_S = 8.0        # how long somebody who is standing there waits for the engine
WAIT_REMOTE_S = 60.0
OFFER_S = 90.0              # as long as a question of governance_manager stays open

_SAID = "TASK_CONTROL:"     # like GOVERNANCE_CONFIRM: a result that is a sentence for him


def sentence(ran: Any) -> Optional[str]:
    """What `run()` has to tell him instead of a result, or None. Takes either form the
    engine answers in: the result, or the dict around it."""
    result = ran.get("result") if isinstance(ran, dict) else ran
    return result[len(_SAID):] if isinstance(result, str) and result.startswith(_SAID) else None


def _tell(text: str) -> dict:
    return {"result": _SAID + text, "state": "IDLE"}


# -- a long job ---------------------------------------------------------------
def _title(action: dict) -> str:
    atype, about = action.get("action_type"), " ".join(str(action.get("target") or "").split())
    if atype == "run_autopilot":
        return "the autopilot build"             # a file key is nothing to read out
    kind = "code proposal" if atype == "self_improve" else "desktop task"
    return f"{kind}: {about}"[:80] if about else kind


def _without_a_token(action: dict) -> dict:
    """The queue is a file. A Figma token does not go into it; the run takes the one that
    is configured."""
    if action.get("action_type") != "run_autopilot":
        return dict(action)
    return {**action, "target": "|".join(str(action.get("target") or "").split("|")[:2])}


def is_long(action: Any) -> bool:
    if not isinstance(action, dict):
        return False
    atype = str(action.get("action_type") or "").strip().lower()
    return atype in LONG_TOOLS and bool(str(action.get("target") or "").split("|")[0].strip())


async def run(engine: Any, actions: list, trace_id: Optional[str], *, queue: Any, worker: Any,
              owner: bool = True, wait_s: Optional[float] = WAIT_AT_DESK_S, **kw: Any) -> Any:
    """Run actions[0] as `engine.execute_with_retry` would, or say why not (`sentence`).

    `actions` is the action and what comes after it in the same plan. A long one takes the
    rest with it: "build it, then tell her" must not tell her now. `kw` goes to the engine;
    `governance_bypass` there means that he has already said yes to this action."""
    action = actions[0]
    atype = action.get("action_type", "") if isinstance(action, dict) else ""
    if is_long(action) and not owner:
        return _tell(NOT_HIS)
    if is_long(action) and getattr(worker, "is_running", False):
        from governance_manager import governance_manager
        # One that needs his yes gets its question from the engine first, and comes back here.
        if kw.get("governance_bypass") or governance_manager.get_tier(atype) == "AUTO":
            plan = [_without_a_token(action), *actions[1:]]
            tid = await asyncio.to_thread(
                lambda: queue.enqueue(_title(action), plan, OWNER, approved=True))
            print(f"[TASKS] '{atype}' goes to the queue as {tid}.", flush=True)
            return _tell(ACK)
    try:
        async with engine_turn(atype, wait_s):
            return await engine.execute_with_retry(action, True, trace_id, **kw)
    except EngineBusy:
        print(f"[TASKS] '{atype}' not started: a queued step has the desk.", flush=True)
        return _tell(BUSY)


# -- by voice -------------------------------------------------------------------
_YES = "approve|authorise|authorize|resume"
_NO = "deny|reject|decline|drop"
_CANCEL = "cancel|abort|stop"
#: Up to four words of run-up ("yeah", "hey Jarvis", "ok so please"), then "can you".
#: Run 020631: "yeah cancel the task" was not understood.
_LEAD = (r"(?:(?:yeah|yes|ok|okay|hey|um|so|please|jarvis) ){0,4}"
         r"(?:can you )?(?:please )?(?:go ahead and )?")
_TAIL = r"(?: (?:please|now|sir|jarvis))*"
_BARE = re.compile(rf"{_LEAD}({_YES}|{_NO}|{_CANCEL})( it| that| this)?{_TAIL}")
_JOB = r"(?:tasks?|jobs?)"
_BY_ID = re.compile(rf"{_LEAD}({_YES}|{_NO}|{_CANCEL}) {_JOB}(?: number| id)? ((?:[0-9a-f]+ ?)+?){_TAIL}")
_BY_NAME = re.compile(rf"{_LEAD}({_YES}|{_NO}|{_CANCEL}) (?:(?:the|that|this|my) )?((?:[a-z0-9]+ )*?){_JOB}{_TAIL}")
_VAGUE = frozenset({"the", "a", "my", "that", "this", "current", "running", "background", "queued",
                    "waiting", "pending", "last", "one"})


def _words(text: Any) -> str:
    return " ".join("".join(c if c.isalnum() else " " for c in str(text or "").lower()).split())


def wants(text: Any) -> "Optional[tuple[str, str, set[str], bool]]":
    """(approve | deny | cancel, id prefix, words of the title, was a task named?), or None
    when this is not about the queue. Nothing is looked up here."""
    said = _words(text)
    if not said or len(said) > 80:
        return None

    def kind(verb: str) -> str:
        return "approve" if verb in _YES.split("|") else "deny" if verb in _NO.split("|") else "cancel"

    if m := _BARE.fullmatch(said):
        # A lone "stop" is for his voice (barge-in), and "resume" is for the music.
        return None if m.group(1) in ("stop", "resume") else (kind(m.group(1)), "", set(), False)
    if (m := _BY_ID.fullmatch(said)) and 4 <= len(tid := m.group(2).replace(" ", "")) <= 12:
        return kind(m.group(1)), tid, set(), True
    if m := _BY_NAME.fullmatch(said):
        return kind(m.group(1)), "", set(m.group(2).split()) - _VAGUE, True
    return None


class VoiceTasks:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._offer: "Optional[tuple[str, str, float]]" = None      # task, the step as read out, until when
        self._which: "Optional[tuple[str, float]]" = None           # "which one?": the verb, until when

    async def heard(self, text: Any, *, queue: Any, owner: bool, locked: Callable[[], bool],
                    guest: Callable[[], bool], answer: Callable[[str], Any],
                    open_question: bool = False) -> Optional[str]:
        """What to say about it; None = this was not about a task, "" = the desk is locked.

        `answer` reads a yes or a no (main._read_confirmation_answer). `open_question`: he was
        asked something else just now, so a word on its own is the answer to that."""
        offer, self._offer = self._offer, None
        which, self._which = self._which, None
        if offer is not None and self._clock() > offer[2]:
            offer = None
        want = None if open_question and offer is None else wants(text)
        if offer is not None and (want is None or not want[3]):
            # Anything that is not an answer drops the offer and is what it was. The task waits on.
            said = answer(text) if want is None else {"approve": "approve"}.get(want[0], "deny")
            want = (said, offer[0], set(), True) if said in ("approve", "deny") else None
        if want is None and which is not None and self._clock() <= which[1] and not open_question:
            about = set(_words(text).split()) - _VAGUE - {"task", "tasks", "job"}
            want = (which[0], "", about, False) if 0 < len(about) <= 5 else None
        if want is None:
            return None
        if locked():
            return ""
        if not owner:
            return NOT_HIS
        try:
            return await self._do(want, offer, queue, locked, guest)
        except Exception as e:  # noqa: BLE001 -- the turn goes on to the brain
            print(f"[TASKS] voice control failed: {type(e).__name__}: {e}", flush=True)
            return "I couldn't reach the queue, Sir." if want[3] else None

    async def _do(self, want: tuple, offer: Any, queue: Any, locked: Callable[[], bool],
                  guest: Callable[[], bool]) -> Optional[str]:
        verb, prefix, about, named = want
        tasks = list(await asyncio.to_thread(queue.find_open, prefix))
        waiting = [t for t in tasks if t["status"] == queue.NEEDS_CONFIRMATION]
        if verb != "cancel":
            tasks = waiting
        if "all" in about:
            about = about - {"all"}
            if verb == "cancel" and not about and tasks:
                gone = [await asyncio.to_thread(queue.cancel, t["id"]) for t in tasks]
                return f"All of them, Sir: {sum(map(bool, gone))} cancelled."
        if about:
            tasks = [t for t in tasks if about <= set(_words(t["title"]).split())]
        elif verb == "cancel" and not prefix and len(tasks) > 1:
            running = [t for t in tasks if t["status"] == queue.RUNNING]
            tasks = running if running and not waiting else tasks    # not the ones it has yet to start
        alone = not guest()

        def name(t: dict) -> str:
            return f"'{t['title']}'" if alone else "that task"

        if not tasks:
            if not named:
                return None                       # "cancel", with nothing to cancel: not about this
            return ("There is no task waiting for your word, Sir." if verb != "cancel" else
                    "There is no such task to cancel, Sir.")
        if len(tasks) > 1:
            self._which = (verb, self._clock() + OFFER_S)
            return (f"There are {len(tasks)}, Sir: {' and '.join(map(name, tasks[:2]))}. "
                    f"Which task shall I {verb}?" if alone else
                    f"There are {len(tasks)}, Sir. They are on the HUD.")
        task = tasks[0]
        if verb == "approve":
            return await self._approve(task, prefix, offer, queue, locked, alone, name(task))
        was_running = task["status"] == queue.RUNNING
        if not await asyncio.to_thread(queue.cancel, task["id"]):
            return f"It is already over, Sir: {name(task)}."
        if not was_running:
            return f"Dropped, Sir. I won't run {name(task)}."
        step = (task["actions"][task["done_steps"]:] or [{}])[0].get("action_type")
        done = task["step_state"] and step not in queue.REPEAT_SAFE
        return f"Stopped, Sir: {name(task)}." + (
            " The step it was on may already have taken effect." if done else "")

    async def _approve(self, task: dict, prefix: str, offer: Any, queue: Any,
                       locked: Callable[[], bool], alone: bool, name: str) -> str:
        if not alone:
            return ("Not aloud while somebody else is here, Sir. The keyboard and your phone "
                    "still take it.")
        from modules.worker_loop import OvernightWorker
        step = OvernightWorker.waiting_step(task)
        if offer is not None and offer[0] == task["id"]:
            seen = offer[1] == step                  # what was read out is what would run
        else:
            seen = bool(prefix)
        if not seen:
            self._offer = (task["id"], step, self._clock() + OFFER_S)
            return f"{step}\n\nShall I go ahead, Sir?"
        if locked():
            return ""
        if await asyncio.to_thread(queue.approve_task, task["id"]):
            return f"Authorised, Sir. I'll carry on with {name} and report when it's done."
        return "I couldn't resume that one, Sir. It may have been cancelled already."


VOICE = VoiceTasks()
