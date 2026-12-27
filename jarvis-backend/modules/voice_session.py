"""voice_session.py -- the voice loop leaves the socket (blueprint WP-2.7, section 2.8).

Until now the wake -> face-auth -> conversation loop lived INSIDE the `/ws` handler,
so it started when a HUD connected, stopped when the HUD went, and its microphone
ownership was a socket token. With no HUD open he was deaf.

`VoiceSession` is the process singleton that owns the microphone instead. It holds
lifecycle, state and ownership; the turn loop body itself is supplied by `main` as an
injected coroutine function (`run_body`) -- the SAME module-level code the legacy socket
handler runs, so the security branches (F-23 retry budget, F-27 override judgement,
F-35 re-ask, F-43, governance/CONFIRM, `_DESK_PENDING`) exist exactly once.

Frames: `safe_send(dict)` is no longer a per-socket write. A frame that names a voice
state goes through `set_state(state, legacy=dict)` (the orchestrator publishes
`VOICE_STATE`, the WS hub fans it to EVERY connected HUD, wire format identical to the
old `send_ui_update` path); any other frame is broadcast as-is. The last state-bearing
frame is remembered so a HUD that connects later is told the current state at once.

Also here, because lifespan wires them together: `start_audio_stack` (PIN B -- the shared
AudioHub + KeywordSpotter) and `start_barge_in` (WP-2.5 controller). A hub that cannot
start is logged and the legacy microphone path keeps working -- never a crash.
"""
from __future__ import annotations

import asyncio
from typing import Any, Awaitable, Callable, Optional

from modules.contracts import Ev, Source, VoiceState, make_event
from modules.jlog import get_logger
from modules.voice_loop import ownership as _default_ownership

_log = get_logger("VSESSION")

STANDBY_FRAME = {"status": "offline", "message": "SYSTEM OFFLINE // STANDBY FOR VOICE INPUT"}

#: legacy `status` -> the VoiceState the orchestrator should hold. Frames whose status
#: is not here (sync, complete, toggle_*, search_result ...) are broadcast only.
STATUS_TO_STATE = {
    "offline": VoiceState.STANDBY,
    "security_locked": VoiceState.AUTH,
    "security_listening": VoiceState.AUTH,
    "security_override": VoiceState.AUTH,
    "booting": VoiceState.BOOTING,
    "waking": VoiceState.BOOTING,
    "online": VoiceState.STANDBY,
    "listening": VoiceState.LISTENING,
    "processing_llm": VoiceState.THINKING,
    "executing": VoiceState.EXECUTING,
    "speaking": VoiceState.SPEAKING,
}

#: Longest the session will hold off a capture because he is still speaking.
QUIET_WAIT_MAX_S = 120.0


class VoiceSession:
    def __init__(self, *, run_body: Callable[["VoiceSession"], Awaitable[None]],
                 broadcast: Callable[[dict], Awaitable[None]],
                 set_state: Optional[Callable[..., Awaitable[None]]] = None,
                 publish_threadsafe: Optional[Callable[[Any], None]] = None,
                 ownership: Any = None,
                 is_speaking: Optional[Callable[[], bool]] = None,
                 interrupted: Optional[Callable[[], bool]] = None,
                 get_user: Optional[Callable[[], str]] = None,
                 set_user: Optional[Callable[[str], None]] = None,
                 get_online: Optional[Callable[[], bool]] = None,
                 set_online: Optional[Callable[[bool], None]] = None,
                 speculator: Any = None) -> None:
        #: WP-2.8 -- None unless `jarvis_speculative` (main builds it behind the flag).
        self.speculator = speculator
        self._run_body = run_body
        self._broadcast = broadcast
        self._set_state = set_state
        self._publish_threadsafe = publish_threadsafe
        self._ownership = ownership if ownership is not None else _default_ownership
        self._is_speaking = is_speaking
        self._interrupted = interrupted
        self._get_user, self._set_user = get_user, set_user
        self._get_online, self._set_online = get_online, set_online
        self._user = "KAUSTAV"
        self._online = False
        self._last_frame: dict = dict(STANDBY_FRAME)
        self._task: Optional["asyncio.Task[None]"] = None
        self._closed = asyncio.Event()
        self.runs = 0

    # -- state the rest of the process reads -----------------------------------
    @property
    def active_user(self) -> str:
        return self._get_user() if self._get_user is not None else self._user

    @active_user.setter
    def active_user(self, value: str) -> None:
        if self._set_user is not None:
            self._set_user(value)
        self._user = value

    @property
    def system_online(self) -> bool:
        return bool(self._get_online()) if self._get_online is not None else self._online

    @system_online.setter
    def system_online(self, value: bool) -> None:
        if self._set_online is not None:
            self._set_online(bool(value))
        self._online = bool(value)

    @property
    def closed(self) -> bool:
        return self._closed.is_set()

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    @property
    def task(self) -> Optional["asyncio.Task[None]"]:
        return self._task

    # -- ownership ---------------------------------------------------------------
    def owns(self) -> bool:
        """The mic thread and every stage 0 ask this: am I still the one owner?"""
        return (not self._closed.is_set()) and self._ownership.owns(self)

    # -- frames ------------------------------------------------------------------
    async def safe_send(self, payload: dict) -> None:
        """Drop-in for the old per-socket `safe_send`: now a broadcast to all HUDs."""
        if not isinstance(payload, dict):
            return
        status = payload.get("status")
        state = STATUS_TO_STATE.get(status) if isinstance(status, str) else None
        if state is None:
            await self._broadcast(payload)
            return
        payload = dict(payload)
        ms = payload.pop("followup_remaining_ms", None)    # not in the frame a late HUD gets
        self._last_frame = dict(payload)
        if self._set_state is None:
            await self._broadcast(payload)
            return
        extra = {}
        if ms is not None and state == VoiceState.LISTENING:
            state, extra = VoiceState.FOLLOWUP_LISTENING, {"followup_remaining_ms": int(ms)}
        await self._set_state(state, reason=str(status), user=payload.get("user"),
                              legacy=dict(payload), **extra)

    def sync_status_update(self, status_str: str, message_str: str) -> None:
        """Called from the mic thread: publish thread-safely, never touch a socket."""
        pub = self._publish_threadsafe
        if pub is None:
            return
        try:
            pub(make_event(Ev.VOICE_STATE, Source.SYSTEM,
                           {"legacy": {"status": status_str, "message": message_str}}))
        except Exception as exc:  # noqa: BLE001 -- a status blip must not kill the capture
            _log.warn("status publish failed", error=repr(exc))

    def snapshot_frames(self) -> list:
        """What a HUD that connects now must be told first."""
        return [dict(self._last_frame)]

    def replay_state(self, send_one: Callable[[dict], Any]) -> int:
        n = 0
        for frame in self.snapshot_frames():
            try:
                send_one(frame)
                n += 1
            except Exception as exc:  # noqa: BLE001
                _log.warn("state replay failed", error=repr(exc))
        return n

    # -- the barge-in hazard -----------------------------------------------------
    async def before_listen(self, after_reply: bool = False) -> None:
        """With barge-in on the hub no longer waits for his speech to end, so a capture
        must not start while he is speaking -- except right after a barge-in, which has
        already silenced him (is_speaking drops) and set the interrupt flag.

        `after_reply`: the state is still the one of the turn. Many replies are spoken in
        the background with no frame of their own, so SPEAKING is said here."""
        if self.speculator is not None:
            self.speculator.reset()      # a new utterance: drop any stale pre-think
        if self._is_speaking is None:
            return
        if (after_reply and self._set_state is not None and self._is_speaking()
                and self._last_frame.get("status") != "speaking"):
            await self._set_state(VoiceState.SPEAKING, reason="reply")
        waited = 0.0
        while (self._is_speaking() and not (self._interrupted and self._interrupted())
               and not self._closed.is_set() and waited < QUIET_WAIT_MAX_S):
            await asyncio.sleep(0.1)
            waited += 0.1

    # -- lifecycle ---------------------------------------------------------------
    async def run(self) -> None:
        """Claim the singleton microphone and run the loop body until closed.

        An exception from the body propagates so the DaemonSupervisor restarts it. A body
        that merely returns (it lost ownership) parks here instead of exiting, so the
        supervisor does not read a deliberate stand-down as a crash.
        """
        self.runs += 1
        if not self._ownership.claim(self):
            _log.warn("microphone already owned by another listener - session parked")
        else:
            if not await asyncio.to_thread(self._ownership.wait_for_mic_release):
                print("[VOICE] previous listener has not released the microphone "
                      "in time - starting anyway.", flush=True)
            _log.info("voice session owns the microphone", run=self.runs)
            await self._run_body(self)
        if not self._closed.is_set():
            await self.safe_send(dict(STANDBY_FRAME))
            await self._closed.wait()

    def start(self, spawn: Callable[..., "asyncio.Task[None]"]) -> "asyncio.Task[None]":
        """`spawn(coro, name)` must keep a strong reference to the task (main's
        `_spawn_lifespan_task`)."""
        if self.running:
            return self._task  # type: ignore[return-value]
        self._closed = asyncio.Event()
        if self.speculator is not None:
            try:
                self.speculator.start()
            except Exception as exc:  # noqa: BLE001 -- pre-think is optional, never fatal
                _log.warn("speculator failed to start", error=repr(exc))
        self._task = spawn(self.run(), "voice_session")
        return self._task

    async def close(self, timeout_s: float = 3.0) -> None:
        self._closed.set()
        self._ownership.release(self)
        if self.speculator is not None:
            try:
                await asyncio.to_thread(self.speculator.stop)
            except Exception as exc:  # noqa: BLE001
                _log.warn("speculator stop failed", error=repr(exc))
        task = self._task
        if task is not None and not task.done():
            task.cancel()
            try:
                await asyncio.wait({task}, timeout=timeout_s)
            except Exception as exc:  # noqa: BLE001
                _log.warn("session close wait failed", error=repr(exc))


# -- PIN B: the shared audio stack ------------------------------------------------

class AudioStack:
    def __init__(self) -> None:
        self.hub: Any = None
        self.spotter: Any = None
        self.barge: Any = None
        self._kws: Any = None
        self._recorder: Any = None


async def start_audio_stack(*, hub_factory: Callable[[], Any], kws: Any, recorder: Any,
                            supervisor: Any = None) -> AudioStack:
    """Order: hub.start -> kws.set_hub -> recorder.set_hub -> spotter start -> supervise.

    Any failure is logged and leaves the legacy mic path (recorder with no hub, wakeword
    window loop) in force. Never raises.
    """
    stack = AudioStack()
    hub = None
    try:
        hub = hub_factory()
        await asyncio.to_thread(hub.start)
    except Exception as exc:  # noqa: BLE001
        _log.error("audio hub failed to start - legacy microphone path stays", error=repr(exc))
        if hub is not None:
            try:
                await asyncio.to_thread(hub.stop)
            except Exception:  # noqa: BLE001
                pass
        return stack
    stack.hub, stack._kws, stack._recorder = hub, kws, recorder
    try:
        kws.set_hub(hub)
        recorder.set_hub(hub)
    except Exception as exc:  # noqa: BLE001
        _log.error("hub hand-over failed - legacy microphone path stays", error=repr(exc))
    try:
        stack.spotter = await asyncio.to_thread(kws.get_spotter)
    except Exception as exc:  # noqa: BLE001
        _log.warn("keyword spotter failed to start - window wake loop stays", error=repr(exc))
    if stack.spotter is None:
        _log.warn("no keyword spotter (flag off, no model or no hub) - window wake loop stays")
    if supervisor is not None:
        try:
            supervisor.adopt_thread(
                "audio_hub",
                is_alive=lambda: getattr(hub, "_thread", None) is not None and hub._thread.is_alive(),
                restart=hub.start, stop=hub.stop)
            sp = stack.spotter
            if sp is not None:
                supervisor.adopt_thread(
                    "kws",
                    is_alive=lambda: getattr(sp, "_thread", None) is not None and sp._thread.is_alive(),
                    restart=sp.start, stop=sp.stop)
        except Exception as exc:  # noqa: BLE001
            _log.warn("supervisor adoption failed", error=repr(exc))
    return stack


def start_barge_in(stack: AudioStack, *, barge_factory: Callable[..., Any], bus: Any,
                   stop_fn: Callable[..., None], interrupt_flag: Any,
                   set_state: Optional[Callable[..., Awaitable[None]]], enabled: bool,
                   voice_state: Optional[Callable[[], Any]] = None,
                   own_voice_sink: Optional[Callable[[Any], None]] = None) -> Any:
    """Loop thread only. barge_in stays the ONLY barge-in trigger path.
    `voice_state` lets a barge-in outside a voice turn restore the state
    instead of leaving LISTENING behind (barge_in D6). `own_voice_sink`
    (speaker.set_own_voice) is handed the barge-in's own-voice map, so the
    speaker can report the clips it plays (barge_in D7)."""
    if not enabled:
        return None
    try:
        extra = {} if voice_state is None else {"voice_state": voice_state}
        barge = barge_factory(bus, stop_fn=stop_fn, spotter=stack.spotter,
                              interrupt_flag=interrupt_flag, set_state=set_state,
                              hub=stack.hub, **extra)
        barge.start()
        stack.barge = barge
        if own_voice_sink is not None:
            own_voice_sink(getattr(barge, "own_voice", None))
        return barge
    except Exception as exc:  # noqa: BLE001
        _log.error("barge-in failed to start", error=repr(exc))
        return None


async def stop_audio_stack(stack: AudioStack) -> None:
    """Reverse order of start. Never raises."""
    if stack.barge is not None:
        try:
            stack.barge.stop()
        except Exception as exc:  # noqa: BLE001
            _log.warn("barge-in stop failed", error=repr(exc))
    for label, fn in (("kws.set_hub", lambda: stack._kws.set_hub(None) if stack._kws else None),
                      ("recorder.set_hub", lambda: stack._recorder.set_hub(None) if stack._recorder else None)):
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            _log.warn(f"{label}(None) failed", error=repr(exc))
    if stack.spotter is not None:
        try:
            await asyncio.to_thread(stack.spotter.stop)
        except Exception as exc:  # noqa: BLE001
            _log.warn("spotter stop failed", error=repr(exc))
    if stack.hub is not None:
        try:
            await asyncio.to_thread(stack.hub.stop)
        except Exception as exc:  # noqa: BLE001
            _log.warn("hub stop failed", error=repr(exc))
