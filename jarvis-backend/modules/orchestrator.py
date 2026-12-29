"""orchestrator.py -- the single stimulus consumer and floor arbiter (blueprint 2.3/2.4, WP-1.9).

Every proactive source hands the Orchestrator a stimulus instead of speaking.
`decide()` is the pure policy table; `Orchestrator` owns the speaking floor, the
deferred heap and the VoiceSession state. It never runs the brain: USER stimuli
are forwarded to an optional `on_user` callback.
"""
from __future__ import annotations

import asyncio
import heapq
import inspect
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Literal, Optional

from modules import phrasing
from modules.contracts import (AlertPayload, Ev, JarvisEvent, Priority, Source, StimulusPayload,
                               VoiceState, VoiceStatePayload, make_event)
from modules.interruption_budget import category
from modules.jlog import get_logger

try:  # never speak unguarded: if this import fails, speaking is disabled (SHOW instead)
    from modules.reasoning_guard import guard_spoken
except Exception:  # noqa: BLE001
    guard_spoken = None  # type: ignore[assignment]

_log = get_logger("ORCH")

Verdict = Literal["PREEMPT", "SPEAK", "DEFER", "SHOW", "DROP"]

BUSY_USER = frozenset({VoiceState.LISTENING, VoiceState.FOLLOWUP_LISTENING, VoiceState.THINKING,
                       VoiceState.EXECUTING})
PRE_SESSION = frozenset({VoiceState.OFFLINE, VoiceState.AUTH, VoiceState.BOOTING})
DEFAULT_COOLDOWN_S = 300.0
DEFER_TTL_S = {Priority.TASK: 60.0, Priority.PROACTIVE: 30.0}
#: The only routine/proactive kinds still spoken with nobody at the desk: the
#: line that announces the lock, and the greeting that lifts it.
SPOKEN_WHILE_ABSENT = frozenset({"absence", "greeting"})
#: Lines that wait for his turn to end instead of becoming a toast he may not see.
WAITS_FOR_TURN = frozenset({"greeting", "reminder", "task_report"})
#: ...and the ones that go to his phone when that chance never came: he left while the line
#: waited, or it went stale.
MIRRORED_WHEN_MISSED = frozenset({"reminder", "task_report"})
#: A held reminder is said this long after the game was left (not at an Alt+Tab, and not when
#: something takes the focus for a moment: run 020631), and this long after he came back, so
#: that the greeting goes first and can take it along.
SETTLE_S = 12.0
RETURN_SETTLE_S = 15.0
#: One he missed while he was out is kept this long for the line he hears on his return.
MISSED_KEPT_S = 12 * 3600.0
#: Said on its own in this time after a line, these words are an answer to it.
DISMISSALS = frozenset({"not now", "quiet", "be quiet", "dismiss", "dismiss it", "dismiss that", "dismissed"})
DISMISS_WITHIN_S = 30.0
#: Who stopped him: he himself, not an alarm that went first or the shutdown.
CUT_OFF_BY_HIM = frozenset({"voice", "gesture", "hud"})
LINES_KEPT = 40


@dataclass
class Floor:
    utterance_id: str
    priority: Priority
    since: float


@dataclass
class Line:
    """An unprompted line that he heard or saw a moment ago, so that "not now" has a subject."""
    id: str
    about: str
    key: Optional[str] = None
    until: Optional[float] = None        # None: it is being said
    settled: bool = False                # one line costs one backoff, however often he says no


@dataclass
class Held:
    """A reminder that a game or his absence kept from him. His phone has it."""
    evt: JarvisEvent
    away: bool

    @property
    def starts_at(self) -> float:
        return float(self.evt.payload["starts_at"])


def hushed_while_absent(priority: Priority, kind: Optional[str]) -> bool:
    """The absence gate's rule: is this a line an empty room must not hear?

    WP-4.8 run 004205: "It's past 01 AM, sir" was spoken twice to a desk that
    had been locked for 1 and 16 minutes. Every source had its own idea of when
    he is away, and most had none. An alarm (SAFETY) and anything he asked for
    (USER / CONFIRM) are neither routine nor proactive, so they are not hushed.
    """
    return priority >= Priority.TASK and kind not in SPOKEN_WHILE_ABSENT


def decide(evt: JarvisEvent, voice_state: VoiceState, floor_holder: Optional[Floor],
           absent: bool = False, hush: Optional[str] = None) -> Verdict:
    """Pure policy table (blueprint 2.4). No clock, no I/O. `absent`: he is away
    from the desk, or the desk is locked. `hush`: the interruption budget's reason
    why no routine line may be spoken now (quiet hours, a call, a game, the cap)."""
    pri = evt.priority
    if pri >= Priority.AMBIENT:
        return "DROP"
    busy = voice_state in BUSY_USER
    if voice_state == VoiceState.LOCKDOWN and pri >= Priority.TASK:
        return "SHOW"
    # WP-4.1: before the owner is through the door (no session / auth / boot) a
    # greeting or task chatter is HUD-only; SAFETY/USER/CONFIRM are unaffected.
    if voice_state in PRE_SESSION and pri >= Priority.TASK:
        return "SHOW"
    if absent and hushed_while_absent(pri, evt.payload.get("kind")):
        return "SHOW"
    if hush and pri >= Priority.TASK:
        return "SHOW"
    speaking = voice_state == VoiceState.SPEAKING or floor_holder is not None
    if pri == Priority.SAFETY:
        return "PREEMPT" if (busy or speaking) else "SPEAK"
    if pri == Priority.USER:
        if busy:
            return "SHOW"
        if speaking:
            return "PREEMPT" if evt.payload.get("barge_in") else "DEFER"
        return "SPEAK"
    if pri == Priority.CONFIRM:
        return "DEFER" if (speaking and not busy) else "SPEAK"
    # TASK / PROACTIVE
    if busy:
        # A greeting waits for his turn to end instead of going HUD-only; its
        # own short ttl (20 s) is how long it waits. WP-4.8 run 214046: the
        # return greeting reached the HUD and was never spoken.
        return "DEFER" if waits_for_turn(evt) else "SHOW"
    if speaking:
        return "DEFER"
    return "SPEAK"


def waits_for_turn(evt: JarvisEvent) -> bool:
    """A stimulus that is deferred, not shown, while he is mid-turn."""
    return evt.type == Ev.STIMULUS and evt.payload.get("kind") in WAITS_FOR_TURN


def _why(verdict: str, state: VoiceState, floor_held: bool, hushed: bool = False,
         hush: Optional[str] = None) -> str:
    """The rule in `decide()` that produced this verdict, for the decision log."""
    if verdict == "SHOW":
        if state == VoiceState.LOCKDOWN:
            return "lockdown"
        if state in PRE_SESSION:
            return "pre-session"
        if hushed:
            return "owner-absent"
        if hush:
            return hush
        if state in BUSY_USER:
            return "user-turn"
        return "shown"
    if verdict == "DEFER":
        if state in BUSY_USER:
            return "waits-for-turn"
        return "floor-held" if floor_held else "speaking"
    if verdict == "PREEMPT":
        return "preempts"
    return "floor-free"


def _speech_text(evt: JarvisEvent) -> str:
    p = evt.payload
    if evt.type == Ev.STIMULUS:
        return str(p.get("say") or "").strip()
    if p.get("speak"):                      # AlertPayload: spoken only when it asks to be
        return str(p.get("message") or p.get("title") or "").strip()
    return ""


def _show_text(evt: JarvisEvent) -> str:
    p = evt.payload
    return str(p.get("say") or p.get("message") or p.get("title") or "").strip()


def _whole_text(evt: JarvisEvent) -> str:
    """All of it, for the HUD. What is said aloud may be shorter."""
    hud = evt.payload.get("hud")
    return phrasing.tidy(str((hud or {}).get("message") or "").strip() or _show_text(evt))


def _takes_an_id(speak: Callable) -> bool:
    try:
        return "utterance_id" in inspect.signature(speak).parameters
    except (TypeError, ValueError):
        return False


def _is_reminder(evt: JarvisEvent) -> bool:
    return evt.type == Ev.STIMULUS and evt.payload.get("kind") == "reminder" and bool(evt.payload.get("starts_at"))


class Orchestrator:
    def __init__(self, bus, *, speak: Callable[[str], Awaitable[None]],
                 cancel_all: Callable[[str], None] = lambda reason: None,
                 clock: Callable[[], float] = time.monotonic,
                 wall: Callable[[], float] = time.time,
                 floor_watchdog_s: float = 60.0, requeue_every_s: float = 1.0,
                 on_user: Optional[Callable[[JarvisEvent], Any]] = None,
                 budget: Any = None, attention_fn: Optional[Callable[[], Any]] = None,
                 announce: Optional[Callable[[dict], Awaitable[Any]]] = None,
                 on_missed: Optional[Callable[[str], Awaitable[Any]]] = None) -> None:
        """M3A. `budget` (modules/interruption_budget.py) and `attention_fn`
        (`AttentionSensor.snapshot`) decide whether a routine line may be spoken.
        `announce` sends the HUD its "speaking" frame, and only for a line that is being
        spoken. `on_missed` takes a reminder that waited for him in vain to his phone."""
        self._bus = bus
        self._speak = speak
        self._cancel_all = cancel_all
        self._clock = clock
        self._wall = wall
        self._watchdog_s = floor_watchdog_s
        self._requeue_every_s = requeue_every_s
        self._on_user = on_user
        self.budget = budget
        self._attention_fn = attention_fn
        self._announce = announce
        self._on_missed = on_missed
        self._absent_fn: Optional[Callable[[], bool]] = None
        self._state = VoiceState.STANDBY
        self._floor: Optional[Floor] = None
        self._deferred: list[tuple[int, int, JarvisEvent]] = []
        self._seq = 0
        self._spoken: dict[str, tuple[float, float]] = {}
        self._tasks: set["asyncio.Task[Any]"] = set()
        self._unsubs: list[Callable[[], None]] = []
        self._ticker: Optional["asyncio.Task[None]"] = None
        self._run_task: Optional["asyncio.Task[None]"] = None
        self._stopped = False
        # M3B: what he may still have to be told, and what he may still say no to
        self._held: dict[str, Held] = {}
        self._clear_since: Optional[float] = None
        self._mirrored: "deque[str]" = deque(maxlen=LINES_KEPT)
        self._lines: dict[str, Line] = {}
        self._when_said: dict[str, Callable[[], Any]] = {}

    # -- state ---------------------------------------------------------------
    def voice_state(self) -> VoiceState:
        return self._state

    def floor(self) -> Optional[Floor]:
        return self._floor

    def pending(self) -> int:
        return len(self._deferred)

    async def set_voice_state(self, state: VoiceState, *, reason: str = "",
                              user: Optional[str] = None, legacy: Optional[dict] = None,
                              followup_remaining_ms: Optional[int] = None) -> None:
        prev, self._state = self._state, state
        payload = VoiceStatePayload(
            state=state, prev=prev, user=user, reason=reason, legacy=legacy or {},
            followup_remaining_ms=followup_remaining_ms).model_dump(mode="json")
        if followup_remaining_ms is None:
            del payload["followup_remaining_ms"]       # it belongs to one state only
        self._bus.publish(make_event(Ev.VOICE_STATE, Source.SYSTEM, payload,
                                     priority=Priority.USER))

    # -- the absence gate ----------------------------------------------------
    def set_absent_fn(self, fn: Optional[Callable[[], bool]]) -> None:
        """Who answers "is he away?" (`ProactiveAgent.owner_absent`)."""
        self._absent_fn = fn

    def owner_absent(self) -> bool:
        """He is away, or the desk is locked. Called from any thread."""
        if self._absent_fn is None:
            return False
        try:
            return bool(self._absent_fn())
        except Exception as exc:  # noqa: BLE001 -- a broken sensor must not mute him
            _log.error("absence check failed; taking him as present", error=repr(exc))
            return False

    # -- the interruption budget ---------------------------------------------
    def attention(self) -> Any:
        """What he is doing (`attention.Attention`), or None when nothing can tell."""
        if self._attention_fn is None:
            return None
        try:
            return self._attention_fn()
        except Exception as exc:  # noqa: BLE001 -- a broken sensor must not mute him
            _log.error("attention unknown", error=repr(exc))
            return None

    def _hush(self, priority: Priority, kind: Optional[str], seen: Any,
              key: Optional[str] = None) -> Optional[str]:
        if self.budget is None or priority < Priority.TASK:
            return None
        return self.budget.hush(priority, kind, seen, category(kind, key))

    def may_speak(self, kind: str, priority: Priority = Priority.PROACTIVE) -> bool:
        """Would a line of this kind be spoken now? For a source that has to compose its
        line first: a model is not asked to phrase what nobody will hear. The line itself
        is judged again when it arrives."""
        evt = make_event(Ev.STIMULUS, Source.SYSTEM, {"kind": kind}, priority=priority)
        return decide(evt, self._state, self._floor, self.owner_absent(),
                      self._hush(priority, kind, self.attention())) != "SHOW"

    async def deliver(self, text: str, *, kind: str = "routine",
                      priority: Priority = Priority.PROACTIVE, ttl_s: Optional[float] = None,
                      private: bool = False, public_say: Optional[str] = None,
                      show: Optional[str] = None) -> Verdict:
        """A line from a source that used to call the speaker itself (the routine scheduler,
        the overnight worker). `show` is the longer version for the HUD. Returns what became
        of it, after it has been spoken."""
        evt = make_event(
            Ev.STIMULUS, Source.SYSTEM,
            StimulusPayload(kind=kind, say=text, private=private, public_say=public_say,
                            hud=AlertPayload(level="info", title=show[:80], message=show) if show else None),
            priority=priority, ttl_s=ttl_s)
        verdict = await self.handle(evt)
        if show and verdict not in ("SHOW", "DROP"):
            self._show(evt)                  # it never was on the bus, so the HUD has only heard it
        return verdict

    # -- floor ---------------------------------------------------------------
    async def request_floor(self, evt: JarvisEvent) -> bool:
        self._check_watchdog()
        if self._floor is not None:
            return False
        self._floor = Floor(utterance_id=evt.corr or evt.id, priority=evt.priority,
                            since=self._clock())
        return True

    def release_floor(self, utterance_id: str) -> None:
        if self._floor is not None and self._floor.utterance_id == utterance_id:
            self._floor = None
            self._spawn(self._drain(), "orch:drain")

    def _check_watchdog(self) -> None:
        f = self._floor
        if f is not None and (self._clock() - f.since) > self._watchdog_s:
            _log.warn("floor watchdog released a stuck floor", utterance_id=f.utterance_id)
            self._floor = None

    # -- decisions -----------------------------------------------------------
    def _deduped(self, evt: JarvisEvent) -> bool:
        if not evt.dedup_key:
            return False
        rec = self._spoken.get(evt.dedup_key)
        return rec is not None and (self._clock() - rec[0]) < rec[1]

    def _show(self, evt: JarvisEvent) -> None:
        if evt.type == Ev.SYS_ALERT:
            return
        text = _whole_text(evt)
        if not text:
            return
        self._bus.publish(make_event(
            Ev.SYS_ALERT, Source.SYSTEM,
            AlertPayload(level="info", title=text[:80], message=text, speak=False),
            priority=Priority.AMBIENT, corr=evt.corr or evt.id))

    def _forward_user(self, evt: JarvisEvent) -> None:
        if evt.priority == Priority.USER and self._on_user is not None:
            try:
                res = self._on_user(evt)
                if asyncio.iscoroutine(res):
                    self._spawn(res, "orch:on_user")
            except Exception as exc:  # noqa: BLE001
                _log.error("on_user failed", error=repr(exc))

    def _note(self, evt: JarvisEvent, verdict: str, why: str) -> None:
        """Log one delivery/suppression decision. An event with nothing to say
        or show (a gesture intent, a wake) has no decision to record."""
        text = _show_text(evt)
        if not text:
            return
        _log.info(f"decision {verdict}", why=why,
                  kind=evt.payload.get("kind") or evt.type.value,
                  pri=evt.priority.name, state=self._state.value,
                  floor=self._floor is not None, key=evt.dedup_key or "-",
                  text=repr(text[:60]))

    async def handle(self, evt: JarvisEvent) -> Verdict:
        self._check_watchdog()
        if evt.type == Ev.HUD_COMMAND and evt.payload.get("cmd") == "ambient.dismiss":
            args = evt.payload.get("args") or {}
            self.dismiss(args.get("category"), args.get("event_id"), how="hud")
            return "DROP"
        now = self._clock()
        if evt.expired(now) or evt.priority >= Priority.AMBIENT or self._deduped(evt):
            why = ("expired" if evt.expired(now) else
                   "ambient" if evt.priority >= Priority.AMBIENT else "dedup-cooldown")
            self._note(evt, "DROP", why)
            return "DROP"
        floor_held = self._floor is not None
        absent = self.owner_absent()
        routine = evt.priority >= Priority.TASK
        seen = self.attention() if routine else None
        hush = self._hush(evt.priority, evt.payload.get("kind"), seen, evt.dedup_key)
        verdict = decide(evt, self._state, self._floor, absent, hush)
        if verdict == "DEFER":
            if evt.ttl_s is None:
                ttl = DEFER_TTL_S.get(evt.priority, DEFER_TTL_S[Priority.TASK])
                evt = evt.model_copy(update={"ttl_s": ttl})
            self._seq += 1
            heapq.heappush(self._deferred, (int(evt.priority), self._seq, evt))
            self._note(evt, "DEFER", _why("DEFER", self._state, floor_held))
            return "DEFER"
        if verdict in ("PREEMPT", "SPEAK"):
            masked = bool(evt.payload.get("private") and getattr(seen, "guest_present", False))
            text, cut = self._guarded(evt, masked)
            if (masked or cut) and text:
                self._show(evt)              # he still gets the whole of it, in silence
            if not text:
                verdict = "SHOW"
                why = "guest-present" if masked else "guard-refused"
            else:
                self._note(evt, verdict, _why(verdict, self._state, floor_held))
                await self._say(evt, text, preempt=(verdict == "PREEMPT"), masked=masked)
                self._forward_user(evt)
                return verdict
        else:
            why = _why(verdict, self._state, floor_held,
                       absent and hushed_while_absent(evt.priority, evt.payload.get("kind")),
                       hush)
        if verdict == "SHOW":
            self._note(evt, "SHOW", why)
            hidden = bool(getattr(seen, "fullscreen", False) or getattr(seen, "gaming", False))
            if _is_reminder(evt) and (absent or hidden):
                self._hold(evt, absent)
            if not (_is_reminder(evt) and absent):       # "starts in 8 minutes", read two hours later
                self._show(evt)
                if routine:
                    self._remember(evt).until = now
            self._forward_user(evt)
        return verdict

    def _guarded(self, evt: JarvisEvent, masked: bool = False) -> "tuple[str, bool]":
        """(the words to say, is that less than all of them?)"""
        text = str(evt.payload.get("public_say") or "").strip() if masked else _speech_text(evt)
        if not text:
            return "", False
        if guard_spoken is None:
            _log.error("reasoning_guard unavailable; refusing to speak unguarded")
            return "", False
        try:
            text, cut = (guard_spoken(text) or "").strip(), False
            if evt.priority >= Priority.TASK:            # an alarm and an answer are said in full
                text, cut = phrasing.brief(text)
            return text, cut
        except Exception as exc:  # noqa: BLE001
            _log.error("guard_spoken failed; not speaking", error=repr(exc))
            return "", False

    async def _say(self, evt: JarvisEvent, text: str, *, preempt: bool, masked: bool = False) -> None:
        if preempt:
            try:
                self._cancel_all("preempt")
            except Exception as exc:  # noqa: BLE001
                _log.error("cancel_all failed", error=repr(exc))
            self._floor = None
        uid = evt.corr or evt.id
        self._floor = Floor(utterance_id=uid, priority=evt.priority, since=self._clock())
        if evt.dedup_key:
            cooldown = float(evt.payload.get("cooldown_s", DEFAULT_COOLDOWN_S))
            self._spoken[evt.dedup_key] = (self._clock(), cooldown)
        if self.budget is not None:
            self.budget.spoken(evt.priority, evt.payload.get("kind"))
        line = self._remember(evt) if evt.priority >= Priority.TASK else None
        # With the id, a stop can be traced back to the line it cut off.
        named = {"utterance_id": uid} if _takes_an_id(self._speak) else {}
        told = self._when_said.pop(evt.id, None)
        # Only now is "speaking" true. It used to be sent by each source beforehand, so the
        # HUD showed him talking through lines that were never said. The lock and the
        # greeting have frames of their own, and an alarm must not lift the lockdown screen.
        framed = (self._announce is not None and evt.type == Ev.STIMULUS and evt.priority >= Priority.TASK
                  and evt.payload.get("kind") not in SPOKEN_WHILE_ABSENT)
        try:
            if framed:
                await self._frame({"status": "speaking", "message": text, "is_proactive": True})
            await self._speak(text, **named)
            if told is not None and not masked:
                told()
        finally:
            if line is not None:
                line.until = self._clock()
            self.release_floor(uid)
            if framed:
                self._spawn(self._frame_done(), "orch:frame")

    async def _frame_done(self) -> None:
        """Back to standby, unless he took the turn or the next line has begun meanwhile."""
        if self._floor is None and self._state not in BUSY_USER:
            await self._frame({"status": "online", "message": "SYSTEM ONLINE // STANDBY",
                               "is_proactive": True})

    async def _frame(self, payload: dict) -> None:
        try:
            await self._announce(payload)
        except Exception as exc:  # noqa: BLE001 -- a dead HUD must not cost him the line
            _log.error("HUD frame failed", error=repr(exc))

    def _missed(self, evt: JarvisEvent) -> None:
        """A line that he could neither hear nor see: to his phone with it, once."""
        text = phrasing.tidy(evt.payload.get("later_say") or _show_text(evt))
        if self._on_missed is None or not text or evt.payload.get("kind") not in MIRRORED_WHEN_MISSED \
                or evt.payload.get("mirrored") or evt.id in self._mirrored:
            return
        self._mirrored.append(evt.id)

        async def mirror() -> None:
            try:
                await self._on_missed(text)
            except Exception as exc:  # noqa: BLE001
                _log.error("missed line not mirrored", error=repr(exc))

        self._spawn(mirror(), "orch:missed")

    # -- a reminder that nobody could hear -------------------------------------
    def _hold(self, evt: JarvisEvent, away: bool) -> None:
        """A game hides the HUD, or he is out. The reminder goes to his phone, and waits here
        for the game to end or for him to return."""
        self._missed(evt)
        self._held[evt.dedup_key or evt.id] = Held(evt, away)
        while len(self._held) > LINES_KEPT:
            del self._held[next(iter(self._held))]

    def take_missed(self) -> "list[tuple[str, float]]":
        """(name, start) of every reminder he has not heard. Whoever asks tells him: one line
        on his return, instead of one for each."""
        out = [(str(h.evt.payload.get("subject") or "an appointment"), h.starts_at)
               for h in self._held.values()]
        self._held.clear()
        return out

    async def _catch_up(self) -> None:
        """Say a held reminder, once, as soon as he can hear it and while it still helps."""
        wall = self._wall()
        for key, held in list(self._held.items()):
            if wall >= held.starts_at + (MISSED_KEPT_S if held.away else 0.0):
                del self._held[key]
        ahead = sorted((h.starts_at, key) for key, h in self._held.items() if h.starts_at > wall)
        cannot = BUSY_USER | PRE_SESSION | {VoiceState.LOCKDOWN, VoiceState.SPEAKING}
        if not ahead or self._state in cannot or self._floor is not None \
                or self.owner_absent() or self._hush(Priority.TASK, "reminder", self.attention()):
            self._clear_since = None
            return
        now = self._clock()
        if self._clear_since is None:
            self._clear_since = now
        for _, key in ahead:
            held = self._held[key]
            if now - self._clear_since >= (RETURN_SETTLE_S if held.away else SETTLE_S):
                del self._held[key]
                p = held.evt.payload
                await self.handle(held.evt.model_copy(update={"ttl_s": None, "payload": {
                    **p, "say": p.get("later_say") or p.get("say"), "hud": None, "mirrored": True}}))
                return

    # -- "not now" -------------------------------------------------------------
    def _remember(self, evt: JarvisEvent) -> Line:
        uid = evt.corr or evt.id
        self._lines.pop(uid, None)                       # the newest is last
        line = self._lines[uid] = Line(uid, category(evt.payload.get("kind"), evt.dedup_key), evt.dedup_key)
        while len(self._lines) > LINES_KEPT:
            del self._lines[next(iter(self._lines))]
        return line

    def when_said(self, event_id: str, fn: Callable[[], Any]) -> None:
        """Call `fn` once this line has been said to him, whole. Not when it was only shown."""
        self._when_said[event_id] = fn
        while len(self._when_said) > LINES_KEPT:
            del self._when_said[next(iter(self._when_said))]

    def _settle(self, line: Line, how: str) -> None:
        """He does not want this one. The event it was about counts as acknowledged, and its
        subject is silent for a while."""
        if line.settled:
            return
        line.settled = True
        self._held.pop(line.key or line.id, None)
        kept = [item for item in self._deferred if (item[2].corr or item[2].id) != line.id]
        if len(kept) != len(self._deferred):
            self._deferred = kept
            heapq.heapify(self._deferred)
        secs = self.budget.back_off(line.about) if self.budget is not None else 0.0
        _log.info("not now", about=line.about, how=how, silent_s=int(secs))

    def dismiss(self, about: Optional[str] = None, event_id: Optional[str] = None, *, how: str = "hud") -> bool:
        """`ambient.dismiss`. The line it names, else the latest on that subject, else the
        subject alone. -> did it name anything?"""
        line = self._lines.get(event_id or "") or next(
            (self._remember(e) for _, _, e in self._deferred
             if e.priority >= Priority.TASK and event_id == (e.corr or e.id)), None)
        if line is None and about:
            line = next((x for x in reversed(self._lines.values()) if x.about == about and not x.settled),
                        None) or Line("", about)
        if line is None:
            _log.info("dismiss ignored: no such line", how=how)
            return False
        speaking = line.until is None and self._floor is not None and self._floor.utterance_id == line.id
        self._settle(line, how)
        if speaking:
            try:
                self._cancel_all("hud")
            except Exception as exc:  # noqa: BLE001
                _log.error("cancel_all failed", error=repr(exc))
        return True

    def heard_dismissal(self, said: str) -> bool:
        """Is this "not now", in answer to a line from a moment ago? Then it is dealt with, and
        there is nothing left to ask the brain."""
        words = " ".join("".join(c if c.isalpha() else " " for c in str(said).lower()).split())
        for name in ("hey jarvis ", "jarvis "):
            words = words.removeprefix(name)
        for name in (" jarvis", " please", " thanks", " thank you"):
            words = words.removesuffix(name)
        line = next(reversed(self._lines.values()), None)
        if line is None:
            return False
        if words not in DISMISSALS:
            if line.until is not None:                   # he has moved on: a later "quiet" is not about it
                line.until = float("-inf")
            return False
        if line.until is not None and self._clock() - line.until > DISMISS_WITHIN_S:
            return False
        return self.dismiss(event_id=line.id, how="said")

    # -- deferred heap ---------------------------------------------------------
    async def _drain(self) -> None:
        now = self._clock()
        keep: list[tuple[int, int, JarvisEvent]] = []
        ready: list[tuple[int, int, JarvisEvent]] = []
        while self._deferred:
            item = heapq.heappop(self._deferred)
            if item[2].expired(now):
                self._note(item[2], "DROP", "expired-while-deferred")
                self._missed(item[2])
                continue
            ready.append(item)
        for item in ready:
            if self._floor is not None or self._state in BUSY_USER:
                keep.append(item)
                continue
            try:
                v = await self.handle(item[2])
            except Exception as exc:  # noqa: BLE001
                _log.error("deferred handle failed", error=repr(exc))
                continue
            if v == "DEFER":
                # handle() re-queued it itself; drop our copy
                continue
            if v == "SHOW" and self.owner_absent():
                self._missed(item[2])        # he left before it could be said
        for item in keep:
            heapq.heappush(self._deferred, item)

    async def tick(self) -> None:
        """One watchdog + requeue pass (the ticker task calls this)."""
        self._check_watchdog()
        await self._drain()
        await self._catch_up()

    # -- run loop --------------------------------------------------------------
    def _spawn(self, coro, name: str) -> "asyncio.Task[Any]":
        task = asyncio.get_running_loop().create_task(coro, name=name)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def _handle_safe(self, evt: JarvisEvent) -> None:
        try:
            await self.handle(evt)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 -- the loop outlives a bad stimulus
            _log.error("stimulus handler failed", error=f"{type(exc).__name__}: {exc}")

    async def _ticker_loop(self) -> None:
        while True:
            await asyncio.sleep(self._requeue_every_s)
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                _log.error("orchestrator tick failed", error=repr(exc))

    def _on_speech_done(self, evt: JarvisEvent) -> None:
        uid = evt.payload.get("utterance_id")
        if uid:
            self.release_floor(str(uid))

    async def _speech_handler(self, evt: JarvisEvent) -> None:
        self._on_speech_done(evt)
        line = self._lines.get(str(evt.payload.get("utterance_id")))
        if evt.type == Ev.SPEECH_INTERRUPTED and line is not None and evt.payload.get("reason") in CUT_OFF_BY_HIM:
            self._settle(line, "cut-off")

    async def _state_handler(self, evt: JarvisEvent) -> None:
        try:
            self._state = VoiceState(evt.payload.get("state"))
        except ValueError:
            pass

    def _subscribe(self) -> None:
        for pattern, handler, name in (
                (Ev.SPEECH_END, self._speech_handler, "orch.speech_end"),
                (Ev.SPEECH_INTERRUPTED, self._speech_handler, "orch.speech_int"),
                (Ev.VOICE_STATE, self._state_handler, "orch.voice_state")):
            try:
                self._unsubs.append(self._bus.subscribe(pattern, handler, name=name))
            except Exception as exc:  # noqa: BLE001
                _log.error("orchestrator subscribe failed", error=repr(exc), name=name)

    async def run(self) -> None:
        self._stopped = False
        self._subscribe()
        self._ticker = asyncio.get_running_loop().create_task(self._ticker_loop(), name="orch:ticker")
        try:
            while not self._stopped:
                evt = await self._bus.next_stimulus()
                self._spawn(self._handle_safe(evt), "orch:handle")
        finally:
            self._teardown()

    def _teardown(self) -> None:
        for unsub in self._unsubs:
            try:
                unsub()
            except Exception:  # noqa: BLE001
                pass
        self._unsubs.clear()
        if self._ticker is not None and not self._ticker.done():
            self._ticker.cancel()
        for t in list(self._tasks):
            t.cancel()

    def stop(self) -> None:
        self._stopped = True
        self._teardown()
