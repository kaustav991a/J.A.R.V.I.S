from __future__ import annotations

import abc
import threading
import time
import uuid
from enum import Enum, IntEnum
from typing import Annotated, Any, Callable, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from modules import phrasing

SCHEMA_VERSION = 1


# ── Envelope ────────────────────────────────────────────────────────────────
class Priority(IntEnum):
    SAFETY = 0      # intruder, lock, stop / barge-in
    USER = 1        # speech, HUD command, remote command
    CONFIRM = 2     # CONFIRM-tier read-back
    TASK = 3        # tool / worker completion
    PROACTIVE = 4   # greeting, reminder, threshold
    AMBIENT = 5     # telemetry, levels, cursor (coalesced, never spoken)


class Source(str, Enum):
    VOICE = "voice"; VISION = "vision"; GESTURE = "gesture"; SCREEN = "screen"
    HUD = "hud"; BRAIN = "brain"; TOOL = "tool"; MEMORY = "memory"
    SYSTEM = "system"; REMOTE = "remote"


class Ev(str, Enum):
    # voice in
    VOICE_STATE = "voice.state"; VOICE_WAKE = "voice.wake"
    VOICE_PARTIAL = "voice.partial"; VOICE_FINAL = "voice.final"
    VOICE_LEVEL = "voice.level"; VOICE_LATENCY = "voice.latency"
    # speech out
    SPEECH_START = "speech.start"; SPEECH_SENTENCE = "speech.sentence"
    SPEECH_LEVEL = "speech.level"; SPEECH_END = "speech.end"
    SPEECH_INTERRUPTED = "speech.interrupted"
    # eyes
    GESTURE_STATE = "gesture.state"; GESTURE_CURSOR = "gesture.cursor"
    GESTURE_INTENT = "gesture.intent"
    VISION_PRESENCE = "vision.presence"; VISION_DETECTIONS = "vision.detections"
    VISION_AUTH = "vision.auth"; VISION_STRANGER = "vision.stranger"
    SCREEN_CONTEXT = "screen.context"
    # mind / hands
    TOOL_START = "tool.start"; TOOL_RESULT = "tool.result"; TOOL_PROGRESS = "tool.progress"
    AGENT_STEP = "agent.step"; AGENT_CONFIRM = "agent.confirm"; AGENT_PARKED = "agent.parked"
    MEMORY_WRITE = "memory.write"; STIMULUS = "brain.stimulus"
    # face
    HUD_STATE = "hud.state"; HUD_COMMAND = "hud.command"
    # system
    SYS_HELLO = "sys.hello"; SYS_TELEMETRY = "sys.telemetry"
    SYS_DAEMON = "sys.daemon"; SYS_ALERT = "sys.alert"
    AMBIENT_STATE = "ambient.state"


COALESCED: frozenset[Ev] = frozenset({
    Ev.GESTURE_CURSOR, Ev.VOICE_LEVEL, Ev.SPEECH_LEVEL,
    Ev.VISION_DETECTIONS, Ev.SYS_TELEMETRY,
})

#: New event type -> the `type` value the pre-bus HUD already switches on.
LEGACY_TYPE: dict[Ev, str] = {
    Ev.GESTURE_STATE: "gesture_state", Ev.AGENT_STEP: "agent_step",
    Ev.AGENT_CONFIRM: "agent_confirm", Ev.AGENT_PARKED: "agent_parked",
    Ev.HUD_STATE: "ui_state",
}


class JarvisEvent(BaseModel):
    """The one packet on the bus, the perception queue and the WebSocket."""
    model_config = ConfigDict(frozen=True, extra="forbid")

    v: int = SCHEMA_VERSION
    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])
    seq: int = 0                       # assigned by EventBus.publish, monotonic per process
    ts: float = Field(default_factory=time.time)        # wall clock, display only
    mono: float = Field(default_factory=time.monotonic)  # ordering and latency maths
    type: Ev
    source: Source
    priority: Priority = Priority.AMBIENT
    corr: Optional[str] = None         # utterance / turn / trace id that ties events together
    ttl_s: Optional[float] = None      # stimulus is dropped when older than this
    dedup_key: Optional[str] = None
    payload: dict[str, Any] = Field(default_factory=dict)

    def expired(self, now: Optional[float] = None) -> bool:
        if self.ttl_s is None:
            return False
        now = time.monotonic() if now is None else now
        return (now - self.mono) > self.ttl_s

    def to_wire(self) -> dict[str, Any]:
        """Envelope under short keys plus flattened legacy keys, so the old HUD
        handler (`data.type` / `data.status` / `data.message`) keeps working."""
        wire: dict[str, Any] = {
            "v": self.v, "ev": self.type.value, "id": self.id, "seq": self.seq,
            "ts": self.ts, "src": self.source.value, "pri": int(self.priority),
            "corr": self.corr, "p": self.payload,
        }
        legacy = dict(self.payload.get("legacy") or {})
        if self.type in LEGACY_TYPE:
            legacy.setdefault("type", LEGACY_TYPE[self.type])
            for key, value in self.payload.items():
                if key != "legacy":
                    legacy.setdefault(key, value)
        for key, value in legacy.items():
            wire.setdefault(key, value)
        return wire


def make_event(type: Ev, source: Source, payload: BaseModel | dict[str, Any] | None = None, *,
               priority: Priority = Priority.AMBIENT, corr: str | None = None,
               ttl_s: float | None = None, dedup_key: str | None = None) -> JarvisEvent:
    body = payload.model_dump(mode="json") if isinstance(payload, BaseModel) else dict(payload or {})
    return JarvisEvent(type=type, source=source, payload=body, priority=priority,
                       corr=corr, ttl_s=ttl_s, dedup_key=dedup_key)


# ── Payloads (validate with these before make_event) ────────────────────────
class VoiceState(str, Enum):
    OFFLINE = "OFFLINE"; AUTH = "AUTH"; BOOTING = "BOOTING"; STANDBY = "STANDBY"
    LISTENING = "LISTENING"; THINKING = "THINKING"; EXECUTING = "EXECUTING"
    SPEAKING = "SPEAKING"; INTERRUPTED = "INTERRUPTED"; LOCKDOWN = "LOCKDOWN"
    FOLLOWUP_LISTENING = "FOLLOWUP_LISTENING"   # after a reply: no wake word needed


FOLLOWUP_MAX_MS = 30000


class VoiceStatePayload(BaseModel):
    state: VoiceState
    prev: Optional[VoiceState] = None
    user: Optional[str] = None
    reason: str = ""
    legacy: dict[str, Any] = Field(default_factory=dict)   # {"status": "...", "message": "..."}
    #: FOLLOWUP_LISTENING only, and sent once as it opens: the HUD counts down by itself.
    followup_remaining_ms: Optional[int] = Field(default=None, ge=0, le=FOLLOWUP_MAX_MS)


class TranscriptPayload(BaseModel):
    text: str
    final: bool
    engine: Literal["vosk", "cloud", "local", "text"] = "cloud"
    confidence: Optional[float] = None
    provisional: bool = False          # produced before the accessibility pause elapsed


class LevelPayload(BaseModel):
    rms: float = Field(ge=0.0, le=1.0)
    peak: float = Field(ge=0.0, le=1.0)
    bands: list[float] = Field(default_factory=list, max_length=16)   # 0..1, low -> high


SPEECH_BANDS = 8
_Level = Annotated[float, Field(ge=0.0, le=1.0, allow_inf_nan=False)]


class SpeechLevelPayload(BaseModel):
    """speech.level. All zeros = he has just stopped, and nothing follows it."""
    rms: _Level
    peak: _Level
    bands: list[_Level] = Field(min_length=SPEECH_BANDS, max_length=SPEECH_BANDS)   # 80 Hz -> 8 kHz


class SpeechPayload(BaseModel):
    utterance_id: str
    text: str = ""
    index: int = 0                     # sentence index inside the utterance
    reason: Optional[Literal["voice", "gesture", "hud", "preempt", "shutdown", "error"]] = None
    spoken_chars: int = 0              # for speech.interrupted: how far playback got


class LatencyPayload(BaseModel):
    """The stages are ms from the endpoint decision; None = stage not reached.

    WP-4.8 run 214046: action and delegated turns published nothing, and nothing
    said where first_token's 4.05 s went. `path` names the lane (stream / action
    / delegated / fast_path / fallback); `action_ms` is endpoint -> the action
    decision; the *_ms steps below are DURATIONS inside the turn (see
    modules.turn_timing), not stamps from the endpoint."""
    wake_ms: Optional[float] = None
    stt_ms: Optional[float] = None
    first_token_ms: Optional[float] = None
    first_sentence_ms: Optional[float] = None
    first_audio_ms: Optional[float] = None
    speculative_hit: bool = False
    path: Optional[str] = None
    action_ms: Optional[float] = None
    classify_intent_ms: Optional[float] = None
    ollama_probe_ms: Optional[float] = None
    context_ms: Optional[float] = None      # memory reads, alongside classify_intent
    main_llm_ttft_ms: Optional[float] = None
    process_command_ms: Optional[float] = None
    tts_synth_ms: Optional[float] = None
    tts_net_ms: Optional[float] = None      # the first clip: the cloud voice's reply
    tts_connect_ms: Optional[float] = None      # ...of which: until the WebSocket was open
    tts_first_byte_ms: Optional[float] = None   # ...and from there to the first audio byte
    tts_decode_ms: Optional[float] = None   # the first clip: decode for the AEC reference


class GesturePose(str, Enum):
    NONE = "none"; POINT = "point"; PINCH = "pinch"; OPEN_PALM = "open_palm"
    FIST = "fist"; TWO_FINGER = "two_finger"


class GestureStatePayload(BaseModel):
    """Superset of the existing `gesture_state` dict (gesture_daemon.py:82-103)."""
    model_config = ConfigDict(extra="allow")
    state: Literal["starting", "locked", "idle", "active", "disabled",
                   "suspended", "denied", "camera_error", "no_signal"]
    pose: str = "none"
    engaged: bool = False
    owner: bool = False
    stranger: bool = False
    denied: bool = False
    locked: bool = False
    suspended: bool = False
    enabled: bool = True
    auto_lock: bool = True
    last_action: Optional[str] = None
    last_action_ts: float = 0.0


class GestureCursorPayload(BaseModel):
    x: float = Field(ge=0.0, le=1.0)   # normalised, mirrored to the user's view, origin top-left
    y: float = Field(ge=0.0, le=1.0)
    z: float = 0.0                     # relative depth, negative = towards the camera
    pose: GesturePose = GesturePose.NONE
    pinch: float = Field(default=0.0, ge=0.0, le=1.0)
    engaged: bool = False
    hand: Literal["Left", "Right"] = "Right"
    landmarks: Optional[list[tuple[float, float]]] = None   # 21 points, only in practice mode


class GestureIntentPayload(BaseModel):
    intent: Literal["click", "double_click", "right_click", "drag_start", "drag_end",
                    "scroll", "stop", "swipe_left", "swipe_right", "swipe_up",
                    "swipe_down", "dismiss", "summon"]
    target: Literal["os", "hud"] = "os"
    value: float = 0.0                 # scroll delta / swipe speed
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)


class Detection(BaseModel):
    label: str
    box: tuple[float, float, float, float]   # x, y, w, h normalised 0..1
    conf: float = Field(ge=0.0, le=1.0)
    identity: Optional[str] = None           # enrolled name, or None when unknown


class VisionDetectionsPayload(BaseModel):
    detections: list[Detection] = Field(default_factory=list)
    frame_w: int = 0
    frame_h: int = 0
    camera: Optional[str] = None


class VisionPresencePayload(BaseModel):
    event: Literal["arrived", "left", "identified", "unknown", "lost_camera"]
    identity: Optional[str] = None
    people: int = 0
    away_s: float = 0.0                # how long the desk was empty before `arrived`
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)


class ScreenContextPayload(BaseModel):
    title: str
    exe: str
    pid: int = 0
    dwell_s: float = 0.0
    frame_age_s: Optional[float] = None      # None = no cached frame (excluded / cold)
    frame_hash: Optional[str] = None
    excluded: bool = False                   # privacy list matched; nothing was captured


#: What an unprompted line is about, as `ambient.dismiss` names it. An intruder alarm is not
#: on the list: it cannot be dismissed from here.
ProactiveCategory = Literal["greeting", "absence", "briefing", "reminder", "break", "late_night", "weather",
                            "routine", "task_done", "task_report", "proactive",
                            "cpu", "ram", "disk", "battery"]


class AmbientDismissArgs(BaseModel):
    """ambient.dismiss: "not now", from a chip on the HUD. `event_id` is the id (`corr`) the
    toast came with; `category` is enough when there is no toast to point at."""
    model_config = ConfigDict(extra="forbid")

    category: Optional[ProactiveCategory] = None
    event_id: Optional[str] = Field(default=None, pattern=r"^[A-Za-z0-9_:\-]{1,64}$")

    @model_validator(mode="after")
    def _names_something(self) -> "AmbientDismissArgs":
        if self.category is None and self.event_id is None:
            raise ValueError("ambient.dismiss needs a category or an event_id")
        return self


class HudCommandPayload(BaseModel):
    cmd: Literal["stop", "listen", "text", "confirm", "deny", "set_gestures",
                 "set_auto_lock", "open_widget", "close_widget", "snapshot", "ping",
                 "ambient.dismiss"]
    args: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _args_fit(self) -> "HudCommandPayload":
        if self.cmd == "ambient.dismiss":
            self.args = AmbientDismissArgs(**self.args).model_dump(exclude_none=True)
        return self


class AlertPayload(BaseModel):
    level: Literal["info", "warn", "critical"]
    title: str
    message: str = ""
    speak: bool = False
    dismiss_after_s: Optional[float] = 8.0


class StimulusPayload(BaseModel):
    """What a proactive source hands the Orchestrator instead of speaking."""
    kind: str                          # "greeting" | "reminder" | "threshold" | "task_done" | ...
    say: Optional[str] = None          # ready-to-speak line, already persona-correct
    prompt: Optional[str] = None       # or: ask the brain to phrase it
    hud: Optional[AlertPayload] = None
    cooldown_s: float = 300.0
    #: Not for a guest's ears (an event title, a message he queued). With somebody else in
    #: view `public_say` is spoken instead; without one the line stays on the HUD.
    private: bool = False
    public_say: Optional[str] = None
    # A reminder only. If a game hides the HUD or he is out, it is held until `starts_at`
    # (seconds since 1970). `later_say` is the line that is still true by then.
    subject: Optional[str] = None
    starts_at: Optional[float] = None
    later_say: Optional[str] = None
    mirrored: bool = False             # his phone has it already

    @field_validator("say", "public_say", "later_say")
    @classmethod
    def _tidy(cls, line: Optional[str]) -> Optional[str]:
        return phrasing.tidy(line)

    @field_validator("hud")
    @classmethod
    def _tidy_hud(cls, hud: Optional[AlertPayload]) -> Optional[AlertPayload]:
        """The HUD shows this part the moment it is published, before anybody has judged it."""
        return hud and hud.model_copy(update={"title": phrasing.tidy(hud.title),
                                              "message": phrasing.tidy(hud.message)})


AppCategory = Literal["coding", "browser", "gaming", "call", "media", "creative", "system", "idle"]
AmbientMode = Literal["available", "focused", "busy", "quiet", "away", "locked"]


class AmbientStatePayload(BaseModel):
    """ambient.state. It goes to every HUD client, so it says what KIND of thing he is
    doing and nothing about which: no window title, no program name, no event name."""
    model_config = ConfigDict(extra="forbid")

    app_category: AppCategory
    mode: AmbientMode
    fullscreen: bool = False
    in_call: bool = False
    in_meeting: bool = False
    guest_present: bool = False
    quiet_hours: bool = False
    budget_used: int = Field(default=0, ge=0)     # routine lines spoken in the last hour
    budget_cap: int = Field(default=0, ge=0)
    idle_sec: Optional[int] = Field(default=None, ge=0)   # when it was sent; None = cannot tell


def ambient_state_event(state: AmbientStatePayload) -> JarvisEvent:
    return make_event(Ev.AMBIENT_STATE, Source.SYSTEM, state, priority=Priority.AMBIENT)


# ── Tools and actions ───────────────────────────────────────────────────────
ToolStatus = Literal["running", "done", "failed", "timed_out", "cancelled", "refused"]


class ToolProgressPayload(BaseModel):
    """tool.start and tool.progress of a queued step or a long tool. Every HUD client gets
    these, so they say which KIND of work is going on and nothing about its content: there
    is no field for an argument, a result, a file name or an error text, and an unknown
    field is refused. Built by modules/tool_events.py, which also keeps them apart in time."""
    model_config = ConfigDict(extra="forbid")

    trace_id: str                                  # one card on the HUD: start, progress, result
    task_id: str = ""                              # "" = not from the queue
    tool: str                                      # the name the HUD reads
    tool_name: str                                 # the same name
    step_index: int = Field(default=1, ge=1)
    step_total: int = Field(default=1, ge=1)
    label: str = Field(default="", max_length=60)
    stage: str = Field(default="", max_length=60)  # one of tool_events.STAGES
    percent: Optional[int] = Field(default=None, ge=0, le=100)
    status: ToolStatus = "running"
    elapsed_ms: int = Field(default=0, ge=0)
    summary: str = Field(default="", max_length=80)


class ToolResultPayload(ToolProgressPayload):
    """tool.result: the last one, always sent."""
    ok: bool
    verified: bool = False                         # as ActionResult.verified: somebody looked
    denied: bool = False
    error: Optional[str] = Field(default=None, max_length=80)
    duration_ms: int = Field(default=0, ge=0)


Tier = Literal["AUTO", "CONFIRM", "BLOCK"]


class ToolDefinition(BaseModel):
    """Serializable view of `agent_tools.ToolEntry`. The registry stays the owner;
    this is what crosses the bus, the HUD and the MCP boundary."""
    model_config = ConfigDict(frozen=True)
    name: str
    description: str
    input_schema: dict[str, Any] = Field(default_factory=lambda: {"type": "object", "properties": {}})
    action_type: str
    tier: Tier
    aliases: tuple[str, ...] = ()
    category: Literal["os", "files", "web", "mail", "calendar", "tv", "memory",
                      "hud", "git", "media", "system", "partner", "mcp", "misc"] = "misc"
    read_only: bool = False
    parallel_safe: bool = False        # AUTO + read_only + network-bound + no shared state
    timeout_s: float = 30.0

    @property
    def definition(self) -> dict[str, Any]:
        return {"name": self.name, "description": self.description,
                "input_schema": self.input_schema}


Sentinel = Literal["GOVERNANCE_BLOCKED", "GOVERNANCE_CONFIRM", "TIER_BLOCKED",
                   "VALIDATION_ERROR", "ACCESS_DENIED"]
_SENTINEL_PREFIX: dict[str, Sentinel] = {
    "GOVERNANCE_BLOCKED:": "GOVERNANCE_BLOCKED", "GOVERNANCE_CONFIRM:": "GOVERNANCE_CONFIRM",
    "TIER_BLOCKED:": "TIER_BLOCKED", "Validation Error:": "VALIDATION_ERROR",
    "Access denied": "ACCESS_DENIED",
}


class ActionResult(BaseModel):
    ok: bool
    tool: str
    action_type: str
    output: str = ""                   # what the model / HUD may read
    data: Optional[dict[str, Any]] = None
    error: Optional[str] = None
    sentinel: Optional[Sentinel] = None
    denied: bool = False
    #: True only when the handler OBSERVED the effect (file exists, window focused,
    #: ADB returned state). Nothing unverified may be reported as done.
    verified: bool = False
    evidence: list[str] = Field(default_factory=list)
    spoken: Optional[str] = None       # brevity-filtered line; None = let the brain phrase it
    duration_ms: float = 0.0
    trace_id: Optional[str] = None

    @classmethod
    def from_engine_output(cls, raw: Any, *, tool: str, action_type: str,
                           duration_ms: float = 0.0, trace_id: str | None = None) -> "ActionResult":
        text = "" if raw is None else str(raw)
        for prefix, name in _SENTINEL_PREFIX.items():
            if text.startswith(prefix):
                return cls(ok=False, tool=tool, action_type=action_type, output=text,
                           error=text, sentinel=name, denied=name != "VALIDATION_ERROR",
                           duration_ms=duration_ms, trace_id=trace_id)
        return cls(ok=True, tool=tool, action_type=action_type, output=text,
                   duration_ms=duration_ms, trace_id=trace_id)


class ActionController(abc.ABC):
    """Base for every Hands controller (OS, TV, files, web, HUD)."""
    name: str = "controller"

    @abc.abstractmethod
    def tools(self) -> list[ToolDefinition]: ...

    @abc.abstractmethod
    async def execute(self, tool: str, arguments: dict[str, Any], *,
                      trace_id: str, user: str) -> ActionResult:
        """Never raises. Blocking work goes through asyncio.to_thread. The caller
        (ActionEngine) has already passed governance and holds COMMAND_LOCK."""

    async def health(self) -> "DaemonHealth":
        return DaemonHealth(name=self.name, state="running")


# ── Memory ──────────────────────────────────────────────────────────────────
class MemoryEntry(BaseModel):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    tier: Literal["working", "episodic", "semantic", "fact", "digest"]
    user: str = "KAUSTAV"
    role: Optional[Literal["user", "assistant", "system", "tool"]] = None
    content: str
    category: Optional[str] = None
    source: Literal["desk", "cloud", "agent", "sensor", "migration"] = "desk"
    created_ts: float = Field(default_factory=time.time)
    #: None = permanent. A claim that is only true for a while (location, mood,
    #: "is in a meeting") MUST carry an expiry.
    expires_ts: Optional[float] = None
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    sealed: bool = True                # encrypted at rest (memory_crypto)
    embedding_ref: Optional[str] = None

    def live(self, now: Optional[float] = None) -> bool:
        return self.expires_ts is None or (time.time() if now is None else now) < self.expires_ts


# ── Telemetry and daemon health ─────────────────────────────────────────────
class DemandTier(IntEnum):
    OFF = 0; IDLE = 1; WATCH = 2; ACTIVE = 3


class DaemonHealth(BaseModel):
    name: str
    state: Literal["stopped", "starting", "running", "degraded", "failed"] = "stopped"
    tier: DemandTier = DemandTier.OFF
    fps_target: float = 0.0
    fps_actual: float = 0.0
    throttle: float = 1.0
    last_beat_age_s: Optional[float] = None
    restarts: int = 0
    consecutive_errors: int = 0
    error: Optional[str] = None


class SystemTelemetry(BaseModel):
    """Superset of `sensors.get_system_telemetry()` — existing keys keep their names."""
    cpu_percent: float = 0.0
    cpu_per_core: list[float] = Field(default_factory=list)
    ram_percent: float = 0.0
    ram_used_gb: float = 0.0
    ram_total_gb: float = 0.0
    disk_percent: float = 0.0
    disk_free_gb: float = 0.0
    net_up_kbps: float = 0.0
    net_down_kbps: float = 0.0
    battery_percent: Optional[float] = None
    uptime_hours: float = 0.0
    proc_rss_mb: float = 0.0
    loop_lag_ms: float = 0.0
    status: Literal["NOMINAL", "ELEVATED", "CRITICAL", "OFFLINE"] = "NOMINAL"
    daemons: dict[str, DaemonHealth] = Field(default_factory=dict)
    ts: float = Field(default_factory=time.time)


# ── Sensor daemon base ──────────────────────────────────────────────────────
class SensorDaemon(abc.ABC):
    """Thread-hosted sensor with tiered pacing, throttling, heartbeat and backoff.

    Subclasses implement _setup / _tick / _teardown only. `_tick` does ONE unit of
    work (one frame, one sample) and may raise; the base owns pacing and recovery.
    `publish` must be thread-safe (EventBus.publish_threadsafe, or a queue put).
    """
    name: str = "sensor"
    TIER_FPS: dict[DemandTier, float] = {
        DemandTier.OFF: 0.0, DemandTier.IDLE: 1.0, DemandTier.WATCH: 5.0, DemandTier.ACTIVE: 30.0}
    MAX_CONSECUTIVE_ERRORS = 5
    BACKOFF_S: tuple[float, ...] = (1.0, 2.0, 5.0, 10.0, 30.0)   # per consecutive error; harnesses set (0.0,)
    BEAT_EVERY_S = 2.0

    def __init__(self, publish: Callable[[JarvisEvent], None], *,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._publish = publish
        self._clock = clock
        self._tier = DemandTier.IDLE
        self._throttle = 1.0
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._state = "stopped"
        self._last_beat = 0.0
        self._last_pub_beat = 0.0
        self._errors = 0
        self._restarts = 0
        self._error: Optional[str] = None
        self._ticks = 0
        self._fps_t0 = clock()
        self._fps = 0.0

    # lifecycle -------------------------------------------------------------
    def start(self) -> None:
        """Idempotent. Restarts the thread if a previous one died."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            if self._thread is not None:
                self._restarts += 1
            self._errors = 0
            self._error = None
            self._stop.clear()
            self._state = "starting"
            self._thread = threading.Thread(target=self._run, name=f"sensor:{self.name}", daemon=True)
            self._thread.start()

    def stop(self, timeout: float = 3.0) -> None:
        self._stop.set()
        self._wake.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=timeout)
        self._state = "stopped"

    def set_demand(self, tier: DemandTier, reason: str = "") -> None:
        self._tier = tier
        self._wake.set()               # leave an OFF/IDLE sleep immediately

    def throttle(self, factor: float) -> None:
        """Governor hook: 1.0 = full rate, 0.5 = half, 0.0 = paused."""
        self._throttle = max(0.0, min(1.0, factor))

    def health(self) -> DaemonHealth:
        now = self._clock()
        alive = self._thread is not None and self._thread.is_alive()
        return DaemonHealth(
            name=self.name, state=self._state if alive else ("failed" if self._error else "stopped"),
            tier=self._tier, fps_target=self._target_fps(), fps_actual=round(self._fps, 1),
            throttle=self._throttle,
            last_beat_age_s=(now - self._last_beat) if self._last_beat else None,
            restarts=self._restarts, consecutive_errors=self._errors, error=self._error)

    # subclass surface ------------------------------------------------------
    @abc.abstractmethod
    def _setup(self) -> None: ...
    @abc.abstractmethod
    def _tick(self) -> None: ...
    @abc.abstractmethod
    def _teardown(self) -> None: ...

    # internals -------------------------------------------------------------
    def _target_fps(self) -> float:
        return self.TIER_FPS.get(self._tier, 0.0) * self._throttle

    def _run(self) -> None:
        try:
            self._setup()
            self._state = "running"
            while not self._stop.is_set():
                fps = self._target_fps()
                if fps <= 0.0:
                    self._beat()
                    self._wake.wait(timeout=0.5)
                    self._wake.clear()
                    continue
                started = self._clock()
                try:
                    self._tick()
                    self._errors = 0
                    self._error = None
                    self._state = "running"
                except Exception as exc:              # noqa: BLE001 — the loop must outlive it
                    self._errors += 1
                    self._error = f"{type(exc).__name__}: {exc}"
                    self._state = "degraded"
                    if self._errors >= self.MAX_CONSECUTIVE_ERRORS:
                        self._state = "failed"
                        self._beat(force=True)
                        return                        # supervisor decides whether to restart
                    self._stop.wait(self.BACKOFF_S[min(self._errors, len(self.BACKOFF_S)) - 1])
                self._ticks += 1
                self._beat()
                remaining = (1.0 / fps) - (self._clock() - started)
                if remaining > 0:
                    self._wake.wait(timeout=remaining)
                    self._wake.clear()
        except Exception as exc:                       # noqa: BLE001 — setup failure
            self._error = f"{type(exc).__name__}: {exc}"
            self._state = "failed"
        finally:
            try:
                self._teardown()
            except Exception:                          # noqa: BLE001
                pass
            self._beat(force=True)

    def _beat(self, force: bool = False) -> None:
        now = self._clock()
        self._last_beat = now
        if now - self._fps_t0 >= 1.0:
            self._fps = self._ticks / (now - self._fps_t0)
            self._ticks, self._fps_t0 = 0, now
        if force or now - self._last_pub_beat >= self.BEAT_EVERY_S:
            self._last_pub_beat = now
            self._publish(make_event(Ev.SYS_DAEMON, Source.SYSTEM, self.health()))