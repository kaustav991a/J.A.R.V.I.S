import asyncio
import os
import threading
import time
import datetime
import random
import sensors
from ambient_vision import shared_optical_cache
from modules import absence_lock
from modules.config import get_settings
from modules.contracts import (AlertPayload, Ev, Priority, Source, StimulusPayload,
                               VoiceState, make_event)
from modules.jlog import get_logger
from modules.orchestrator import hushed_while_absent

_plog = get_logger("PROACTIVE")

OWNER_NAME = "KAUSTAV"
#: Fixed persona lines (WP-4.1): a greeting never costs an LLM call.
GREETING_LINES = ("Welcome back, Sir.", "Good to see you again, Sir.",
                  "Welcome back, Sir. Everything is in order.")
GREETING_TTL_S = 20.0
#: An unnamed arrival followed by an "identified" inside this window is a return.
RETURN_IDENTIFY_WINDOW_S = 120.0
#: What a known person hears when they come back to the absence lock.
_WELCOME_BACK = {
    "KAUSTAV": "Welcome back, sir. I've been keeping the systems secure in your absence. Unlocking the interface now.",
    "MOUSUMI": "Welcome back, Miss Mousumi. Unlocking the interface.",
    "KINSHUK": "Welcome back, Mr. Kinshuk. Unlocking the interface.",
}
#: The same greeting when the absence lock could not be armed: nothing was secured, so
#: he does not say it was.
_WELCOME_BACK_OPEN = {
    "KAUSTAV": "Welcome back, sir.",
    "MOUSUMI": "Welcome back, Miss Mousumi.",
    "KINSHUK": "Welcome back, Mr. Kinshuk.",
}
CRITICAL_SUSTAIN_S = 60.0
#: A due calendar reminder is TASK-class; if it cannot be spoken inside this it is stale.
REMINDER_TTL_S = 120.0
#: A local model / tool run is expected CPU load: the CPU sustain clock does not
#: accumulate in these voice states. RAM is never suppressed.
CPU_SUPPRESSED_STATES = frozenset({VoiceState.THINKING, VoiceState.EXECUTING})
#: sys.telemetry carries `status` (NOMINAL/ELEVATED/CRITICAL/OFFLINE) plus raw
#: cpu_percent / ram_percent. Nothing sets `status` today, so the raw fields are
#: judged against these levels as well.
CPU_CRITICAL_PCT = 95.0
RAM_CRITICAL_PCT = 95.0
THRESHOLD_COOLDOWN_S = 600.0


def _default_top_process(kind: str):
    """(name, percent) of the heaviest process by cpu or ram, or None. Blocking."""
    try:
        import psutil
        best = None
        for p in psutil.process_iter(["name", "cpu_percent", "memory_percent"]):
            info = p.info
            val = info.get("memory_percent" if kind == "ram" else "cpu_percent") or 0.0
            if info.get("name") and (best is None or val > best[1]):
                best = (info["name"], float(val))
        return best
    except Exception:  # noqa: BLE001
        return None


def _default_owner_at_desk() -> bool:
    """The gesture daemon's fresh owner verdict. False when it is not running."""
    try:
        from modules import presence_probe
        return bool(presence_probe.at_desk())
    except Exception:  # noqa: BLE001
        return False


def _default_owner_match_age():
    """Seconds since the gesture camera last knew his face. None: it never did."""
    try:
        from modules import presence_probe
        return presence_probe.owner_match_age()
    except Exception:  # noqa: BLE001
        return None


def _default_desk_locked() -> bool:
    """A lock overlay is on screen: the gesture daemon's away lock, or one he
    asked for by voice."""
    try:
        from modules.screen_context import _soft_lock_up
        return _soft_lock_up()
    except Exception:  # noqa: BLE001
        return False


#: Voice states that mean he is talking to it right now.
_VOICE_ACTIVE = frozenset({VoiceState.LISTENING, VoiceState.FOLLOWUP_LISTENING, VoiceState.THINKING})


def _default_queue_results(owner=OWNER_NAME):
    """Finished, not-yet-reported worker tasks. Blocking sqlite."""
    from modules import task_queue
    return task_queue.get_unreported_finished(owner)


class ProactiveAgent:
    """
    The autonomous background intelligence engine.
    Instead of random chatter, monitors real environmental factors
    and speaks up only when there's something genuinely useful to say.

    WP-4.1: the agent no longer speaks on the converted paths. Each rule returns
    a StimulusPayload and it is published as Ev.STIMULUS; the Orchestrator
    decides whether and when it is spoken. `speak_callback` is only used when no
    bus is attached (and by the morning-briefing RoutineEngine, unconverted).
    """
    def __init__(self, broadcast_callback, speak_callback, is_system_online_callback=None,
                 *, owner=OWNER_NAME, clock=time.monotonic, settings_fn=None,
                 queue_results_fn=None, top_process_fn=None, rng=None,
                 owner_at_desk_fn=None, desk_locked_fn=None, lock=None,
                 owner_match_age_fn=None):
        self.broadcast_callback = broadcast_callback
        self.speak_callback = speak_callback
        self.is_system_online_callback = is_system_online_callback
        self.owner = str(owner).upper()
        self._clock = clock
        self._lock = lock if lock is not None else absence_lock.LOCK
        self._settings_fn = settings_fn or get_settings
        self._queue_results_fn = queue_results_fn or (lambda: _default_queue_results(self.owner))
        self._top_process_fn = top_process_fn or _default_top_process
        self._rng = rng or random.Random()
        # event wiring (attach())
        self._bus = None
        self._orch = None
        self._unsubs = []
        self._tracked_state = VoiceState.STANDBY
        self._last_greet_t = None
        self._pending_arrival = None         # (clock, away_s): an arrival not yet named
        self._crit_since = None
        self._crit_fired = False
        self.is_running = False
        self.is_focus_mode_active = False
        self.session_start_time = time.time()
        
        # State tracking for delta detection
        self.last_weather = None
        self.last_ambient_time = 0
        self.last_health_alert_time = 0
        self.last_late_night_nudge = 0
        self.health_alert_cooldown = 300     # 5 min between health alerts
        self.ambient_cooldown = 300          # 5 min between ambient messages
        self.late_night_cooldown = 900       # 15 min between late-night nudges
        self.last_calendar_check = 0
        self.calendar_check_interval = 300   # 5 min between calendar checks
        self.last_email_digest = 0
        self.email_digest_cooldown = 3600    # 1 hour between email digests
        self.reminded_events = set()         # Track already-reminded event names

        # ── F-19: identity flaps, so one reading is not a verdict ─────────────
        #
        # Four minutes after a successful MATCH: KAUSTAV, on this agent's
        # 60-second poll — timestamps exactly 60s apart, so it was the poll and
        # not an event — the owner was announced as an unrecognized presence, it
        # escalated to a lockdown alert that reached his phone, and the NEXT
        # cycle greeted him by name with "I've been monitoring the systems in
        # your absence." He never left. The ambient resolver returned UNKNOWN and
        # KAUSTAV for the same seated man on consecutive cycles.
        #
        # A security alarm that cries wolf at its owner is one that gets ignored
        # on the day it is right, which is why the false-positive direction is
        # the worse direction here.
        #
        # Two guards, and the pattern is already in this codebase — `face_gate`
        # has a `StrangerConfirmer` for exactly this, described as "debounce for
        # 'a stranger is at the desk'". This is that idea at the ambient layer.
        #
        #   1. a streak: an unknown face has to survive consecutive cycles;
        #   2. a grace: an unknown reading shortly after a KNOWN person was
        #      identified is noise, because a recognised owner 60 seconds ago is
        #      much stronger evidence than one failed resolve now.
        #
        # A real intruder outlasts both — they are delays on the alarm, not an
        # exemption from it.
        self._unknown_streak = 0
        self._intruder_streak = 0
        self._last_known_person_t = 0.0
        self.stranger_confirm_cycles = int(
            os.getenv("JARVIS_STRANGER_CONFIRM_CYCLES", "2"))
        self.known_person_grace_s = float(
            os.getenv("JARVIS_KNOWN_PERSON_GRACE_S", "180"))

        # ── One presence grace, fed by every sensor that can see him ──────────
        #
        # WP-4.8 run 214046: the ambient camera alone stamped the grace above,
        # so 180 s without IT recognising him raised a lockdown and a phone
        # alert (D:348) while he was saying wake words (D:337, D:367) and the
        # gesture camera was looking at him. Ambient's 30 s "no person" also
        # announced "stepped away" (D:527) a second before he said "jarvis stop".
        #
        # Now the gesture daemon's owner verdict (presence_probe.at_desk) and a
        # voice turn (THINKING: an utterance was captured) refresh that grace,
        # and an absence is only acted on once there has been no person, no
        # owner sighting AND no voice activity for `absence_quiet_s`.
        self._owner_at_desk_fn = owner_at_desk_fn or _default_owner_at_desk
        self._last_owner_sighting_t = 0.0
        # Run 010607: that verdict is asked for once a minute. The camera knew his face
        # between two questions, the answer was "no" both times, and the alarm went off
        # right after a match (log line 1335). So for this long after a real match, no
        # alarm. The same 90 s as the gesture camera's own stranger alert.
        self._owner_match_age_fn = owner_match_age_fn or _default_owner_match_age
        self.face_match_grace_s = float(os.getenv("JARVIS_FACE_MATCH_GRACE_S", "90"))
        self._last_voice_t = 0.0
        self.absence_quiet_s = float(os.getenv("JARVIS_ABSENCE_QUIET_S", "30"))

        # The absence lock: "stepped away" has been said, and the HUD is locked
        # until `_welcome_back`. Read by `owner_absent`, the absence gate's answer.
        self.absence_notified = False
        self.was_absent = False
        self._desk_locked_fn = desk_locked_fn or _default_desk_locked

    _KNOWN_PEOPLE = ("KAUSTAV", "MOUSUMI", "KINSHUK")

    def _identity_is_trustworthy_as_unknown(self, now: float) -> bool:
        """Is "I do not recognise this person" worth acting on yet?

        False while a known person was identified inside the grace window, or
        before the streak has been met. Both are about the same thing: this
        resolver is not reliable enough for one reading to raise an alarm.
        """
        if (now - self._last_known_person_t) <= self.known_person_grace_s:
            return False
        if self._face_match_age() is not None:
            return False
        return self._unknown_streak >= self.stranger_confirm_cycles

    # ── WP-4.1: event wiring ──────────────────────────────────────────────
    def attach(self, bus, orchestrator=None) -> bool:
        """Subscribe the rules to the bus. Safe with no bus (returns False) and
        idempotent. `orchestrator` supplies the voice state; without it the state
        is tracked from VOICE_STATE events. In return it gets `owner_absent`, the
        answer its absence gate asks for. Call on the loop thread."""
        if bus is None:
            return False
        if self._bus is not None:
            return True
        self._bus, self._orch = bus, orchestrator
        self._give_absence_answer(self.owner_absent)
        for ev, handler, name in (
                (Ev.VISION_PRESENCE, self._on_presence, "proactive.presence"),
                (Ev.SYS_TELEMETRY, self._on_telemetry, "proactive.telemetry"),
                (Ev.TOOL_RESULT, self._on_tool_result, "proactive.tool_result"),
                (Ev.VOICE_STATE, self._on_voice_state, "proactive.voice_state")):
            try:
                self._unsubs.append(bus.subscribe(ev, handler, name=name))
            except Exception as exc:  # noqa: BLE001
                _plog.error("proactive subscribe failed", name=name, error=repr(exc))
        return True

    def detach(self) -> None:
        for unsub in self._unsubs:
            try:
                unsub()
            except Exception:  # noqa: BLE001
                pass
        self._unsubs.clear()
        self._give_absence_answer(None)
        self._bus = self._orch = None

    def _give_absence_answer(self, fn) -> None:
        hook = getattr(self._orch, "set_absent_fn", None)
        if hook is not None:
            hook(fn)

    def _auto_attach(self) -> None:
        if self._bus is not None:
            return
        try:
            from modules.event_bus import get_bus
            self.attach(get_bus())
        except Exception:  # noqa: BLE001 -- no bus (legacy boot / tests): speak_callback path
            pass

    def voice_state(self):
        if self._orch is not None:
            try:
                return self._orch.voice_state()
            except Exception:  # noqa: BLE001
                pass
        return self._tracked_state

    async def _on_voice_state(self, evt):
        try:
            self._tracked_state = VoiceState(evt.payload.get("state"))
        except ValueError:
            return
        self._note_voice(self._tracked_state, evt.payload.get("user"), time.time())

    def _note_voice(self, state, user, now: float) -> None:
        """Voice activity holds off an absence; a captured utterance from the
        owner's session (THINKING) also refreshes the F-19 grace."""
        if state not in _VOICE_ACTIVE:
            return
        self._last_voice_t = now
        if state == VoiceState.THINKING and (not user or str(user).upper() == self.owner):
            self._last_known_person_t = now
            self._unknown_streak = 0

    def _seen_at_desk(self) -> bool:
        """The gesture camera's owner verdict, right now."""
        try:
            return bool(self._owner_at_desk_fn())
        except Exception:  # noqa: BLE001
            return False

    def _face_match_age(self):
        """Seconds since his face was matched, while that is inside the grace; else None."""
        try:
            age = self._owner_match_age_fn()
            return age if age is not None and 0 <= age <= self.face_match_grace_s else None
        except Exception:  # noqa: BLE001 -- a broken probe must not silence the alarm
            return None

    def _note_owner_signals(self, now: float) -> None:
        """Poll the gesture camera's owner verdict once per cycle."""
        if self._seen_at_desk():
            self._last_owner_sighting_t = now
            self._last_known_person_t = now
            self._unknown_streak = 0

    def _owner_quiet_for(self, now: float, secs: float) -> bool:
        """No owner sighting and no voice activity for `secs`."""
        return (now - self._last_owner_sighting_t) > secs and \
            (now - self._last_voice_t) > secs

    def _sensed_absent(self, now: float) -> bool:
        """The sensors agree that he has left. Ambient's "no person for 30 s" is
        one sensor: he is not absent while the gesture camera still sees him or
        he is still talking."""
        return bool(shared_optical_cache.get("camera_active")
                    and shared_optical_cache.get("user_absent")
                    and self._owner_quiet_for(now, self.absence_quiet_s)
                    and not self._seen_at_desk())

    def _desk_locked(self) -> bool:
        try:
            return bool(self._desk_locked_fn())
        except Exception:  # noqa: BLE001
            return False

    def owner_absent(self, now=None) -> bool:
        """Is there nobody here to speak to? The ONE answer behind the absence
        gate (modules/orchestrator.py), whoever asks.

        True while any lock is up, and already when the sensors agree that he has
        left: the lock waits for the next 60 s cycle. Reads only, so any thread
        may call it (ScheduleDaemon does).
        """
        return (self.was_absent or self._desk_locked()
                or self._sensed_absent(time.time() if now is None else now))

    def _publish(self, evt) -> bool:
        if self._bus is None:
            return False
        try:
            self._bus.publish(evt)
            return True
        except Exception as exc:  # noqa: BLE001
            _plog.error("stimulus publish failed", error=repr(exc))
            return False

    def _emit(self, stim, priority, ttl_s=None, dedup_key=None) -> bool:
        return self._publish(make_event(Ev.STIMULUS, Source.SYSTEM, stim,
                                        priority=priority, ttl_s=ttl_s, dedup_key=dedup_key))

    async def _say(self, message, *, kind, priority=Priority.PROACTIVE, ttl_s=None,
                   dedup_key=None, cooldown_s=300.0, level="info"):
        """Hand a line to the Orchestrator. Falls back to speak_callback only when
        no bus is attached (legacy boot); that path keeps the same absence gate."""
        if self._bus is None:
            if hushed_while_absent(priority, kind) and self.owner_absent():
                _plog.info("not spoken, he is away", kind=kind, text=repr(message[:60]))
                return
            await self.speak_callback(message)
            return
        stim = StimulusPayload(kind=kind, say=message, cooldown_s=cooldown_s,
                               hud=AlertPayload(level=level, title=message[:80], message=message))
        self._emit(stim, priority, ttl_s, dedup_key)

    # rules: each returns a StimulusPayload or None
    async def _rule_greeting(self, p):
        if p.get("event") != "arrived":
            return None
        ident = p.get("identity")
        if not ident or str(ident).upper() != self.owner:
            return None
        cfg = self._settings_fn()
        if float(p.get("away_s") or 0.0) < cfg.jarvis_greet_after_s:
            return None
        if self.voice_state() != VoiceState.STANDBY:
            return None
        now = self._clock()
        if self._last_greet_t is not None and (now - self._last_greet_t) < cfg.jarvis_greet_cooldown_s:
            return None
        text = self._rng.choice(GREETING_LINES)
        try:
            items = await asyncio.to_thread(self._queue_results_fn)
        except Exception:  # noqa: BLE001
            items = []
        done = [i for i in (items or []) if not isinstance(i, dict) or i.get("status", "done") == "done"]
        if done:
            first = done[0].get("title") if isinstance(done[0], dict) else None
            if len(done) == 1 and first:
                text += f" While you were away, '{first}' completed."
            else:
                text += f" While you were away, {len(done)} queued tasks completed."
        self._last_greet_t = now
        return StimulusPayload(kind="greeting", say=text, cooldown_s=cfg.jarvis_greet_cooldown_s)

    def _rule_critical(self, tele):
        """CPU/RAM critical sustained CRITICAL_SUSTAIN_S -> one alert; re-arms after recovery."""
        cpu = float(tele.get("cpu_percent") or 0.0)
        ram = float(tele.get("ram_percent") or 0.0)
        # CPU load while the voice pipeline is THINKING/EXECUTING is expected: it
        # neither alerts nor accumulates (a window must be sustained OUTSIDE those
        # states). Memory exhaustion is real regardless, so RAM is never suppressed.
        cpu_hot = cpu >= CPU_CRITICAL_PCT
        cpu_quiet = cpu_hot and self.voice_state() in CPU_SUPPRESSED_STATES
        ram_hot = ram >= RAM_CRITICAL_PCT
        crit = ((tele.get("status") == "CRITICAL" and not (cpu_quiet and not ram_hot))
                or (cpu_hot and not cpu_quiet) or ram_hot)
        now = self._clock()
        if not crit:
            self._crit_since, self._crit_fired = None, False
            return None
        if self._crit_since is None:
            self._crit_since = now
        if self._crit_fired or (now - self._crit_since) < CRITICAL_SUSTAIN_S:
            return None
        self._crit_fired = True
        return "ram" if (ram_hot and (ram >= cpu or cpu_quiet)) else "cpu", cpu, ram

    @staticmethod
    def _rule_task_done(p):
        if p.get("ok") is False:
            return None
        if not (p.get("kind") == "task_done" or p.get("status") == "task_done" or p.get("worker")):
            return None
        title = str(p.get("title") or p.get("tool") or "your task").strip()
        return StimulusPayload(kind="task_done", say=f"I've completed the task you queued, Sir: {title}.",
                               cooldown_s=60.0)

    async def _welcome_back(self, person: str, *, via: str) -> None:
        """Lift the absence lock for a known person and greet them, once.

        Both doors use it: the presence event (as soon as the face is named)
        and the 60 s poll (the fallback). The flags are cleared BEFORE the
        awaits, so the other door cannot slip in between and greet twice.
        """
        self.absence_notified = False
        self.was_absent = False
        locked = self._lock.disarm("face")
        self._last_greet_t = self._clock()
        print(f"[PRESENCE] return greeting + unlock sent for {person} (via {via}) "
              f"at {datetime.datetime.now().strftime('%H:%M:%S.%f')[:-3]}", flush=True)
        # `unlock` marks THE frame that lifts the absence lock above,
        # so the HUD can let it through its asleep gate without
        # letting every proactive "online" revert unlock the UI.
        await self.broadcast_callback({"status": "online", "message": "USER DETECTED. UNLOCKING UI.",
                                       "is_proactive": True, "unlock": True})
        line = (_WELCOME_BACK if locked else _WELCOME_BACK_OPEN)[person]
        await self._say(line, kind="greeting", dedup_key="greeting:" + person,
                        ttl_s=GREETING_TTL_S,
                        cooldown_s=self._settings_fn().jarvis_greet_cooldown_s)

    async def lift_lock(self, via: str, *, status: bool = True) -> None:
        """Lift the absence lock for someone the presence rule did not greet: the code
        was typed, or the wake-up face scan named them.

        The camera may still see nobody (that is what the code is for), and locking the
        desk again a minute later would make the code useless. So this absence stays
        spent until the camera has seen someone. `status=False` leaves the HUD's status
        to the login that is under way.
        """
        self.was_absent = False
        self.absence_notified = True
        self._lock.disarm(via)
        frame = {"is_proactive": True, "unlock": True}
        if status and (self.is_system_online_callback is None or self.is_system_online_callback()):
            frame.update(status="online", message="DESK UNLOCKED.")
        await self.broadcast_callback(frame)

    # handlers
    async def _on_presence(self, evt):
        p = evt.payload
        ident = p.get("identity")
        if ident and str(ident).upper() in self._KNOWN_PEOPLE:
            # F-19: a known sighting stamps the grace and resets the unknown streak.
            self._unknown_streak = 0
            self._last_known_person_t = time.time()
        event = p.get("event")
        if event == "left":
            self._pending_arrival = None
            return
        if event == "arrived" and not ident:
            # WP-4.8 run 000541, Step 10: he came back and the first frame
            # could not name him. The arrival carried no identity, the
            # "identified" that followed was ignored, and the 60 s poll was
            # left to greet and unlock him (~10 s and more).
            self._pending_arrival = (self._clock(), float(p.get("away_s") or 0.0))
        elif event == "identified":
            pend = self._pending_arrival
            if (pend is None or not ident
                    or (self._clock() - pend[0]) > RETURN_IDENTIFY_WINDOW_S):
                return
            self._pending_arrival = None
            p = {**p, "event": "arrived", "away_s": pend[1], "via": "identified"}
        elif event != "arrived":
            return
        if self.voice_state() == VoiceState.OFFLINE:
            # Wake the HUD only. Nothing unlocks and no auth state changes.
            self._publish(make_event(Ev.HUD_STATE, Source.SYSTEM, {"hud_phase": "attentive"},
                                     priority=Priority.AMBIENT))
            return
        person = str(p.get("identity") or "").upper()
        if self.was_absent and person in _WELCOME_BACK:
            # The absence lock is up: lift it now, not at the next 60 s poll.
            await self._welcome_back(person, via=p.get("via", "arrived"))
            return
        stim = await self._rule_greeting(p)
        if stim is not None:
            self._emit(stim, Priority.PROACTIVE, GREETING_TTL_S, "greeting:" + self.owner)

    async def _on_telemetry(self, evt):
        hit = self._rule_critical(evt.payload)
        if hit is None:
            return
        kind, cpu, ram = hit
        top = None
        try:
            top = await asyncio.to_thread(self._top_process_fn, kind)
        except Exception:  # noqa: BLE001
            top = None
        what = (f"CPU at {cpu:.0f}%" if kind == "cpu" else f"memory at {ram:.0f}%")
        who = f" The heaviest process is {top[0]}." if top else ""
        msg = f"Sir, {what} has been critical for {int(CRITICAL_SUSTAIN_S)} seconds.{who}"
        stim = StimulusPayload(kind="threshold", say=msg, cooldown_s=THRESHOLD_COOLDOWN_S,
                               hud=AlertPayload(level="critical", title=msg[:80], message=msg))
        self._emit(stim, Priority.PROACTIVE, 30.0, f"threshold:{kind}")
        # The spoken line is rate-limited by the Orchestrator's cooldown; the phone
        # push is not, and a load hovering at the line re-arms every time it dips.
        # Same cooldown here, so one busy afternoon is one push, not twenty.
        _now = time.time()
        if _now - getattr(self, "_threshold_phone_t", 0.0) >= THRESHOLD_COOLDOWN_S:
            self._threshold_phone_t = _now
            await self._alert_phone(msg)

    async def _on_tool_result(self, evt):
        stim = self._rule_task_done(evt.payload)
        if stim is not None:
            tid = evt.payload.get("task_id") or evt.payload.get("trace_id") or evt.id
            self._emit(stim, Priority.TASK, 60.0, f"task_done:{tid}")

    async def start(self):
        self.is_running = True
        self._auto_attach()
        print("[PROACTIVE AGENT] Background intelligence activated. Waiting for system baseline...", flush=True)
        
        # Give the system 15 seconds to boot and settle
        await asyncio.sleep(15) 
        
        while self.is_running:
            try:
                await self._check_cycle()
            except Exception as e:
                print(f"[PROACTIVE AGENT] Check cycle error: {e}", flush=True)
            
            # Main loop interval: check every 60 seconds
            await asyncio.sleep(60)

    async def _check_cycle(self):
        """Runs all environmental checks in priority order."""
        # Phase 4.1/4.2: standby no longer silences the agent entirely. Safety-
        # class checks (intruder, system health) still run and reach the owner's
        # PHONE via the owner-notify fan-out — only desk TTS and the ambient/
        # convenience checks are suppressed while offline.
        online = not (self.is_system_online_callback and not self.is_system_online_callback())

        # Don't interrupt while JARVIS is actively speaking or user is in
        # conversation (standby never speaks, so the gate only matters online).
        if online:
            try:
                import speaker
                if speaker.is_system_speaking:
                    return
            except Exception:
                pass

        now = time.time()
        hour = datetime.datetime.now().hour
        self._note_owner_signals(now)

        # ==========================================
        # 1. INTRUDER DETECTION (Phase 8) — SECURITY FIRST
        # Moved ahead of every wellness/briefing check: each cycle returns after
        # one event, so a break nudge used to mask an intruder for a full cycle.
        # ==========================================
        # F-19: the raw flag is one reading from a resolver that returned UNKNOWN
        # and KAUSTAV for the same seated person on consecutive cycles. It has to
        # survive a streak, and it is ignored outright while a KNOWN person was
        # identified inside the grace window.
        _raw_intruder = bool(shared_optical_cache.get("camera_active")
                             and shared_optical_cache.get("intruder_detected"))
        if _raw_intruder:
            self._intruder_streak += 1
        else:
            self._intruder_streak = 0

        _owner_seen_recently = (now - self._last_known_person_t) <= self.known_person_grace_s
        _face_age = self._face_match_age()
        _intruder_confirmed = (_raw_intruder
                               and self._intruder_streak >= self.stranger_confirm_cycles
                               and not _owner_seen_recently
                               and _face_age is None)
        if _raw_intruder and not _intruder_confirmed:
            print(f"[PROACTIVE AGENT] F-19: intruder reading held — streak "
                  f"{self._intruder_streak}/{self.stranger_confirm_cycles}"
                  f"{', a known person was identified ' + str(int(now - self._last_known_person_t)) + 's ago' if _owner_seen_recently else ''}"
                  f"{'' if _face_age is None else f', his face was matched {_face_age:.0f}s ago'}.",
                  flush=True)

        if _intruder_confirmed:
            if not getattr(self, "intruder_alerted", False):
                # F-21, root cause #4: this claimed to be "initiating lockdown
                # protocols" and then returned, having locked nothing. The exact
                # same false claim was found and fixed at the OTHER door — the
                # voice-command path in main.py, which now says "Lockdown display
                # engaged" and states plainly that no firewall or network setting
                # changed, guarded by test_review_batch1_medium.py. The harness
                # proved the sentence at one door and said nothing about this one.
                #
                # It says what it does. A security system that overstates what it
                # did is worse than one that does less, because the owner stops
                # taking his own precautions.
                message = ("Security alert. I am detecting an unrecognized "
                           "individual in the room. I have put the display into "
                           "lockdown and alerted your phone. I have not locked "
                           "the machine or changed any network setting.")
                await self.broadcast_callback({"status": "security_override", "message": "INTRUDER DETECTED. LOCKDOWN DISPLAY ENGAGED.", "is_proactive": True})
                if online:
                    # SAFETY priority: never suppressed by a greeting cooldown
                    # (own dedup key), and the Orchestrator preempts for it.
                    await self._say(message, kind="intruder", priority=Priority.SAFETY,
                                    ttl_s=30.0, dedup_key="intruder", cooldown_s=60.0,
                                    level="critical")
                await self._alert_phone("🚨 " + message)
                self.intruder_alerted = True
                return
        else:
            self.intruder_alerted = False

        # ==========================================
        # 2. SYSTEM HEALTH CHECK
        # ==========================================
        if now - self.last_health_alert_time > self.health_alert_cooldown:
            try:
                telemetry = await asyncio.to_thread(sensors.get_system_telemetry)

                if telemetry["cpu_percent"] > 90:
                    message = f"Sir, I'm detecting sustained CPU utilisation at {telemetry['cpu_percent']}%. You may have a runaway process. Shall I investigate?"
                    await self._trigger_event(message, critical=True, speak=online,
                                              dedup_key="threshold:cpu")
                    self.last_health_alert_time = now
                    return

                if telemetry["ram_percent"] > 85:
                    message = f"A word of caution, sir. System memory is at {telemetry['ram_percent']}% — {telemetry['ram_used_gb']}GB of {telemetry['ram_total_gb']}GB consumed. You may want to close some applications."
                    await self._trigger_event(message, critical=True, speak=online,
                                              dedup_key="threshold:ram")
                    self.last_health_alert_time = now
                    return

                if telemetry["disk_percent"] > 90:
                    message = f"Sir, disk utilisation has exceeded 90%. Only {telemetry['disk_free_gb']}GB remaining. I'd recommend some housekeeping."
                    await self._trigger_event(message, critical=True, speak=online,
                                              dedup_key="threshold:disk")
                    self.last_health_alert_time = now
                    return
            except Exception as e:
                print(f"[PROACTIVE AGENT] Health check failed: {e}", flush=True)

        # Standby: safety-class checks are done; everything below is
        # convenience/ambient and stays quiet while the system is offline.
        if not online:
            return

        # The lines below are for him. With nobody here none of them runs: the
        # Orchestrator would not speak it, but it would use up its cooldown, and
        # with one event per cycle it would hold back the lock further down.
        absent = self.owner_absent(now)
        if absent:
            self.session_start_time = now    # being away is the break it suggests

        # ==========================================
        # 2. WORK SESSION TIMER (Existing, improved)
        # ==========================================
        hours_active = (now - self.session_start_time) / 3600
        if not self.is_focus_mode_active and hours_active > 2.0:
            messages = [
                "Pardon the interruption, sir, but you've been at this for over two hours. Even I run garbage collection periodically. Might I suggest a brief recess?",
                "Sir, you've been working continuously for over two hours now. Your cognitive performance may benefit from a short break. Just a thought.",
                "Two hours and counting, sir. I don't mean to nag, but your wellbeing is rather important to the continued operation of this household.",
            ]
            await self._trigger_event(random.choice(messages))
            self.session_start_time = now  # Reset to avoid spamming
            return
            
        # ==========================================
        # 3. LATE NIGHT WELLNESS CHECK
        # ==========================================
        if not absent and not self.is_focus_mode_active and (hour >= 1 and hour < 5) and (now - self.last_late_night_nudge > self.late_night_cooldown):
            late_messages = [
                f"Sir, it is currently {datetime.datetime.now().strftime('%I:%M %p')}. I appreciate the dedication, but your body may have a dissenting opinion about this schedule.",
                f"The time is {datetime.datetime.now().strftime('%I:%M %p')}, sir. I'm rather certain your circadian rhythm would prefer you horizontal at this hour.",
                f"It's past {datetime.datetime.now().strftime('%I %p')}, sir. Even the most determined minds require rest. Shall I begin shutdown protocols?",
            ]
            await self._trigger_event(random.choice(late_messages))
            self.last_late_night_nudge = now
            return
        

        
        # ==========================================
        # 5. MORNING BRIEFING (Phase 9)
        # ==========================================
        if not absent and not self.is_focus_mode_active and (8 <= hour <= 9) and (now - self.last_email_digest > self.email_digest_cooldown):
            # Only trigger if someone is actually in the room to hear it
            if shared_optical_cache.get("camera_active") and shared_optical_cache.get("people_in_view"):
                try:
                    from modules.routines import RoutineEngine
                    engine = RoutineEngine(self.broadcast_callback, self.speak_callback)
                    await engine.run_morning_briefing()
                    self.last_email_digest = now
                    return
                except Exception as e:
                    print(f"[PROACTIVE AGENT] Morning briefing failed: {e}", flush=True)
        
        # ==========================================
        # 5. USER ABSENCE DETECTION (Phase 8)
        # ==========================================
        if shared_optical_cache.get("camera_active"):
            user_absent = self._sensed_absent(now)
            last_known = shared_optical_cache.get("last_known_user")
            if (self.absence_notified and not self.was_absent
                    and not shared_optical_cache.get("user_absent")):
                self.absence_notified = False    # lifted by code, and someone was seen since

            if user_absent and last_known and not self.absence_notified:
                # He left: the desk takes no commands until he is seen, or types the code.
                message = "I notice you've stepped away, sir."
                if self._lock.arm():
                    message += " Securing the interface until your return."
                    await self.broadcast_callback(dict(absence_lock.LOCK_FRAME))
                await self._say(message, kind="absence", dedup_key="absence", ttl_s=30.0)
                self.absence_notified = True
                self.was_absent = True
                return
            
            if not user_absent and self.was_absent:
                # User returned! Greet and unlock. The presence event usually
                # gets here first (_on_presence); this poll is the fallback.
                people = list(shared_optical_cache.get("people_in_view", set()))
                if people:
                    person = people[0]
                    if person not in _WELCOME_BACK:
                        # If DeepFace hasn't verified them yet, just wait. Intruder protocol will handle it if they remain unknown.
                        return
                    await self._welcome_back(person, via="poll")
                    return
        
        # ==========================================
        # 6. OPTICAL CONTEXT (Welcome Back Protocol)
        # ==========================================
        if shared_optical_cache.get("camera_active") and shared_optical_cache.get("people_in_view"):
            people = list(shared_optical_cache["people_in_view"])
            person = people[0]
            
            # Debounce: track last greeting time per person
            if not hasattr(self, "last_greeting_time"):
                self.last_greeting_time = {}
                
            last_greeted = self.last_greeting_time.get(person, 0)

            # F-19. Every branch below is a claim about WHO is in the room, and
            # the resolver behind `person` is not reliable enough for one reading
            # to make one. A known name resets the streak and stamps the grace; an
            # unknown one accumulates and is held until it has earned the
            # sentence.
            if person in self._KNOWN_PEOPLE:
                self._unknown_streak = 0
                self._last_known_person_t = now
            else:
                self._unknown_streak += 1

            # Only greet once every 15 minutes (900s)
            if now - last_greeted > 900:
                if self._bus is not None and person in self._KNOWN_PEOPLE:
                    # WP-4.1: with the bus attached the arrival rule owns every
                    # known-person greeting (cooldown + away threshold); this
                    # poll would say "welcome back" to a man who never left.
                    self.last_greeting_time[person] = now
                    return
                if person == "KAUSTAV":
                    await self._trigger_event("Welcome back, sir. I've been monitoring the systems in your absence.")
                elif person == "MOUSUMI":
                    await self._trigger_event("Good to see you, Miss Mousumi. Let me know if you need anything.")
                elif person == "KINSHUK":
                    await self._trigger_event("Welcome back, Mr. Kinshuk.")
                elif self._identity_is_trustworthy_as_unknown(now):
                    await self._trigger_event("I detect an unrecognized presence in the room. Please identify yourself.")
                else:
                    # Held, not dropped: it will be said if the reading survives.
                    # Saying it to the owner is what made the alarm ignorable.
                    print(f"[PROACTIVE AGENT] F-19: unrecognized-presence line "
                          f"held — streak {self._unknown_streak}/"
                          f"{self.stranger_confirm_cycles}, last known person "
                          f"{int(now - self._last_known_person_t)}s ago.", flush=True)
                    return

                self.last_greeting_time[person] = now
                return

        if absent:
            return                           # weather and small talk are for him too

        # ==========================================
        # 5. WEATHER DELTA DETECTION
        # ==========================================
        try:
            current_weather = await sensors.get_weather_data()
            if current_weather and self.last_weather:
                # Temperature swing > 5 degrees
                temp_delta = abs(current_weather["temp"] - self.last_weather["temp"])
                if temp_delta >= 5:
                    direction = "risen" if current_weather["temp"] > self.last_weather["temp"] else "dropped"
                    message = f"Sir, the temperature has {direction} significantly — now {current_weather['temp']}°C, a {temp_delta}° shift. You may want to adjust accordingly."
                    await self._trigger_event(message)
                    self.last_weather = current_weather
                    return
                
                # Condition change (e.g., Clear → Rain)
                if current_weather["condition"] != self.last_weather["condition"]:
                    old_cond = self.last_weather["condition"]
                    new_cond = current_weather["condition"]
                    
                    if new_cond.lower() in ["rain", "thunderstorm", "drizzle"]:
                        message = f"Weather advisory, sir. Conditions have shifted from {old_cond} to {new_cond}. You may want to ensure the windows are secured."
                    else:
                        message = f"Weather update: conditions have changed from {old_cond} to {new_cond}. Currently {current_weather['temp']}°C."
                    await self._trigger_event(message)
                    self.last_weather = current_weather
                    return
            
            # Always update the cached weather
            if current_weather:
                self.last_weather = current_weather
        except Exception as e:
            print(f"[PROACTIVE AGENT] Weather check failed: {e}", flush=True)
        
        # ==========================================
        # 6. TIME-AWARE AMBIENT MESSAGES (Low Priority)
        # ==========================================
        if not self.is_focus_mode_active and now - self.last_ambient_time > self.ambient_cooldown:
            # §2.3: context gate — stay quiet when WORKING/AWAY/ASLEEP. Ambient
            # chatter is low-priority, so only RELAXING/IDLE lets it through.
            _ctx_ok = True
            try:
                from modules.context_state import context_state
                _ctx_ok = context_state.should_offer_proactive(
                    "low", focus_mode=self.is_focus_mode_active
                )
            except Exception:
                pass
            # Guarantee a message on first boot, or 25% chance per cycle afterwards
            if _ctx_ok and (self.last_ambient_time == 0 or random.random() < 0.25):
                message = self._get_contextual_ambient(hour)
                if message:
                    await self._trigger_event(message)
                    self.last_ambient_time = now

    def _get_contextual_ambient(self, hour: int) -> str:
        """Returns a time-appropriate ambient message instead of generic ones."""
        if 5 <= hour < 9:
            messages = [
                "Morning diagnostics complete. All local subsystems are operating within nominal parameters.",
                "I've refreshed the weather data and cleared the overnight cache. Ready when you are, sir.",
            ]
        elif 9 <= hour < 12:
            messages = [
                "Local network traffic remains secure. No anomalies detected on the subnet.",
                "All background tasks are running efficiently. Standing by for further instructions.",
            ]
        elif 12 <= hour < 17:
            messages = [
                "Afternoon status check complete. All systems nominal. Memory banks optimised.",
                "Running a routine network sweep. All ports secure, no unusual activity.",
            ]
        elif 17 <= hour < 21:
            messages = [
                "Evening protocols engaged. I've adjusted system priorities for your personal session.",
                "All scheduled background processes have completed successfully for today.",
            ]
        else:
            messages = [
                "Night mode active. I've reduced non-essential system polling to conserve resources.",
                "Running a quiet background optimisation pass on the memory banks.",
            ]
        return random.choice(messages)

    async def _alert_phone(self, message):
        """Phase 4.1: push a safety-class alert to the owner's phone via the
        owner-notify fan-out. Logs (never raises) when no remote route is up."""
        try:
            from modules.owner_notify import send_to_phone
            if not await send_to_phone(message):
                print("[PROACTIVE AGENT] ⚠ No phone route live — alert was desk-only.", flush=True)
        except Exception as e:
            print(f"[PROACTIVE AGENT] Phone alert failed: {e}", flush=True)

    async def _trigger_event(self, message, *, critical=False, speak=True, dedup_key=None):
        """Broadcasts a proactive message to the frontend and speaks it.
        critical=True additionally pushes it to the owner's phone (Phase 4.1);
        speak=False suppresses desk TTS (standby)."""
        print(f"\n[PROACTIVE AGENT] {message[:80]}...", flush=True)
        await self.broadcast_callback({"status": "speaking", "message": message, "is_proactive": True})
        if speak:
            await self._say(message, kind="threshold" if critical else "proactive",
                            dedup_key=dedup_key, ttl_s=30.0,
                            cooldown_s=600.0 if critical else 300.0,
                            level="warn" if critical else "info")
        if critical:
            await self._alert_phone(message)
        # Give the UI time to revert to standby
        await asyncio.sleep(5)
        await self.broadcast_callback({"status": "online", "message": "SYSTEM ONLINE // STANDBY", "is_proactive": True})

class ScheduleDaemon(threading.Thread):
    """
    Zero-CPU Proactive Scheduler.
    Runs on a dedicated background thread, polling the calendar every 60 seconds
    and triggering direct TTS alerts for events starting in 5 to 10 minutes.
    """
    def __init__(self, main_loop, active_user="KAUSTAV", is_online_fn=None):
        super().__init__(daemon=True)
        self.main_loop = main_loop
        self.active_user = active_user
        # Phase 4 item 11: () -> bool; when False (standby / user away) the
        # reminder goes to the owner's phone instead of the desk speakers.
        self.is_online_fn = is_online_fn
        self.notified_events = set()
        self.last_clear_date = datetime.datetime.now().date()
        
    def run(self):
        print("[SCHEDULE DAEMON] Zero-CPU Proactive Scheduler activated.", flush=True)
        
        # Give system time to boot
        time.sleep(15)
        
        while True:
            try:
                self._check_schedule()
            except Exception as e:
                print(f"[SCHEDULE DAEMON] Error: {e}", flush=True)
            
            # Zero-CPU block
            time.sleep(60)
            
    @staticmethod
    def _resolve_bus():
        """The running bus, resolved lazily (main.py never passes it); None if absent."""
        try:
            from modules.event_bus import get_bus
            return get_bus()
        except Exception:  # noqa: BLE001 -- legacy boot / tests
            return None

    def _deliver_reminder(self, message, evt_id, online, speaker):
        """One reminder, one line. With a bus the Orchestrator decides (a due
        reminder is TASK-class, deduped per event id); `speaker` is only the
        no-bus fallback. The phone leg is kept for the away/standby case."""
        import asyncio
        bus = self._resolve_bus()
        published = False
        if bus is not None:
            stim = StimulusPayload(kind="reminder", say=message, cooldown_s=1800.0,
                                   hud=AlertPayload(level="info", title=message[:80],
                                                    message=message))
            try:
                bus.publish_threadsafe(make_event(
                    Ev.STIMULUS, Source.SYSTEM, stim, priority=Priority.TASK,
                    ttl_s=REMINDER_TTL_S, dedup_key=f"reminder:{evt_id}"))
                published = True
            except Exception as exc:  # noqa: BLE001
                _plog.error("reminder publish failed", error=repr(exc))
        if published:
            if not online:
                from modules.owner_notify import send_to_phone
                asyncio.run_coroutine_threadsafe(send_to_phone(message), self.main_loop)
        elif online:
            asyncio.run_coroutine_threadsafe(speaker.speak_text(message), self.main_loop)
        else:
            from modules.owner_notify import send_to_phone
            asyncio.run_coroutine_threadsafe(send_to_phone(message), self.main_loop)

    def _check_schedule(self):
        import speaker
        import asyncio
        
        # 1. State Management: Clear notified events at midnight
        now_date = datetime.datetime.now().date()
        if now_date > self.last_clear_date:
            self.notified_events.clear()
            self.last_clear_date = now_date
            
        # Do not interrupt if JARVIS is already speaking
        if speaker.is_system_speaking:
            return
            
        # 2. Fetch upcoming schedule
        from modules.calendar_agent import CalendarAgent, is_calendar_available
        if not is_calendar_available():
            return
            
        cal = CalendarAgent()
        upcoming = cal.get_upcoming(minutes=15)
        
        for event in upcoming:
            evt_id = event.get('id')
            if not evt_id:
                continue
                
            mins = event['minutes_until']
            if 5 <= mins <= 10 and evt_id not in self.notified_events:
                # Prepare direct TTS
                title = "Madam" if self.active_user == "MOUSUMI" else "Sir"
                message = f"Pardon the interruption, {title}. Your '{event['summary']}' starts in {mins} minute{'s' if mins != 1 else ''}."
                
                print(f"[SCHEDULE DAEMON] Triggering proactive alert: {message}", flush=True)

                # Phase 4 item 11: reminders were desk-TTS-only — spoken to an
                # empty room when the user is away/standby. Now: speak when the
                # system is engaged, otherwise push to the owner's phone.
                online = True
                try:
                    online = self.is_online_fn() if self.is_online_fn else True
                except Exception:
                    pass
                self._deliver_reminder(message, evt_id, online, speaker)

                # Mark as notified
                self.notified_events.add(evt_id)
                # Only announce one event at a time to prevent overlapping audio
                return
