"""orchestrator.py -- the single stimulus consumer and floor arbiter (blueprint 2.3/2.4, WP-1.9).

Every proactive source hands the Orchestrator a stimulus instead of speaking.
`decide()` is the pure policy table; `Orchestrator` owns the speaking floor, the
deferred heap and the VoiceSession state. It never runs the brain: USER stimuli
are forwarded to an optional `on_user` callback.
"""
from __future__ import annotations

import asyncio
import heapq
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Literal, Optional

from modules.contracts import (AlertPayload, Ev, JarvisEvent, Priority, Source,
                               VoiceState, VoiceStatePayload, make_event)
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


@dataclass
class Floor:
    utterance_id: str
    priority: Priority
    since: float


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


class Orchestrator:
    def __init__(self, bus, *, speak: Callable[[str], Awaitable[None]],
                 cancel_all: Callable[[str], None] = lambda reason: None,
                 clock: Callable[[], float] = time.monotonic,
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

    def _hush(self, priority: Priority, kind: Optional[str], seen: Any) -> Optional[str]:
        if self.budget is None or priority < Priority.TASK:
            return None
        return self.budget.hush(priority, kind, seen)

    def may_speak(self, kind: str, priority: Priority = Priority.PROACTIVE) -> bool:
        """Would a line of this kind be spoken now? For a source that has to compose its
        line first: a model is not asked to phrase what nobody will hear. The line itself
        is judged again when it arrives."""
        evt = make_event(Ev.STIMULUS, Source.SYSTEM, {"kind": kind}, priority=priority)
        return decide(evt, self._state, self._floor, self.owner_absent(),
                      self._hush(priority, kind, self.attention())) != "SHOW"

    async def deliver(self, text: str, *, kind: str = "routine",
                      priority: Priority = Priority.PROACTIVE, ttl_s: Optional[float] = None,
                      private: bool = False, public_say: Optional[str] = None) -> Verdict:
        """A line from a source that used to call the speaker itself (the routine scheduler,
        the overnight worker). Returns what became of it, after it has been spoken."""
        return await self.handle(make_event(
            Ev.STIMULUS, Source.SYSTEM,
            {"kind": kind, "say": text, "private": private, "public_say": public_say},
            priority=priority, ttl_s=ttl_s))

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
        text = _show_text(evt)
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
        hush = self._hush(evt.priority, evt.payload.get("kind"), seen)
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
            text = self._guarded(evt, masked)
            if masked and text:
                self._show(evt)              # he still gets the whole of it, in silence
            if not text:
                verdict = "SHOW"
                why = "guest-present" if masked else "guard-refused"
            else:
                self._note(evt, verdict, _why(verdict, self._state, floor_held))
                await self._say(evt, text, preempt=(verdict == "PREEMPT"))
                self._forward_user(evt)
                return verdict
        else:
            why = _why(verdict, self._state, floor_held,
                       absent and hushed_while_absent(evt.priority, evt.payload.get("kind")),
                       hush)
        if verdict == "SHOW":
            self._note(evt, "SHOW", why)
            self._show(evt)
            self._forward_user(evt)
        return verdict

    def _guarded(self, evt: JarvisEvent, masked: bool = False) -> str:
        text = str(evt.payload.get("public_say") or "").strip() if masked else _speech_text(evt)
        if not text:
            return ""
        if guard_spoken is None:
            _log.error("reasoning_guard unavailable; refusing to speak unguarded")
            return ""
        try:
            return (guard_spoken(text) or "").strip()
        except Exception as exc:  # noqa: BLE001
            _log.error("guard_spoken failed; not speaking", error=repr(exc))
            return ""

    async def _say(self, evt: JarvisEvent, text: str, *, preempt: bool) -> None:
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
        # Only now is "speaking" true. It used to be sent by each source beforehand, so the
        # HUD showed him talking through lines that were never said. The lock and the
        # greeting have frames of their own, and an alarm must not lift the lockdown screen.
        framed = (self._announce is not None and evt.type == Ev.STIMULUS and evt.priority >= Priority.TASK
                  and evt.payload.get("kind") not in SPOKEN_WHILE_ABSENT)
        try:
            if framed:
                await self._frame({"status": "speaking", "message": text, "is_proactive": True})
            await self._speak(text)
        finally:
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
        """A line that waited for his turn to end was not heard: to his phone with it."""
        text = _show_text(evt)
        if self._on_missed is None or not text or evt.payload.get("kind") not in MIRRORED_WHEN_MISSED:
            return

        async def mirror() -> None:
            try:
                await self._on_missed(text)
            except Exception as exc:  # noqa: BLE001
                _log.error("missed line not mirrored", error=repr(exc))

        self._spawn(mirror(), "orch:missed")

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
