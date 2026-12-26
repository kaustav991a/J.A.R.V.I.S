// HUD state store (WP-4.2).
//
// One external store fed by the bus (`jarvisBus.on("", dispatchEvent)`), read with
// `useHudStore(selector)` (useSyncExternalStore). Two kinds of state:
//
//  * the React snapshot: low-rate, immutable, produced by the PURE `reducer`
//    keyed by the wire `ev` (voice.state, gesture.*, tool.*, agent.*, sys.* ...).
//  * high-rate slices (`cursor`, `levels`): plain refs OUTSIDE the snapshot with
//    their own subscribers. Writing them never re-renders React; each notifies
//    at most once per animation frame, so a moving cursor costs no commits.
//
// The snapshot notify is rAF-coalesced as well, so React sees <= 60 updates/s.

import { useSyncExternalStore } from "react";

export const MAX_ALERTS = 50;
export const MAX_TOOLS = 50;
export const MAX_SYSLOG = 50;
export const MAX_AGENT_STEPS = 40;
/** A stop is shown this long. The backend goes on to LISTENING at once (run 222558). */
export const INTERRUPTED_MS = 1500;
/** After an unlock SYSTEM_LOG stays up this long, with what was logged meanwhile. */
export const AFTER_UNLOCK_MS = 10000;
/** The lock screen says for this long that it refused a voice. He says nothing. */
export const REFUSED_MS = 5000;
/** The last caption stays up this long once its speaker has finished. */
export const CAPTION_HOLD_MS = 2500;

/** Frames that update a ref slice and never enter the reducer snapshot. */
const HIGH_RATE = new Set(["gesture.cursor", "voice.level", "speech.level"]);

/** Snapshot keys the bus replays on sys.hello (state only, never chat/results). */
const HELLO_STATE_EVS = [
  "voice.state", "gesture.state", "sys.telemetry", "screen.context", "vision.presence",
];

export function initialState() {
  return {
    seq: 0,                 // id counter (kept in state so the reducer stays pure)
    link: { hello: false, schema: null },
    voice: {
      state: "OFFLINE", prev: null, user: null, reason: "", status: null,
      partial: "", final: "", latency: null,
      working: false,       // a turn is being worked on
      interrupted: false,   // he was just cut off; the pill says so for INTERRUPTED_MS
      followup: null,       // FOLLOWUP_LISTENING with a time limit: {endsAt, total} in ms
    },
    speech: { speaking: false, utteranceId: null, text: "", interrupted: false },
    // The one line on screen: {who: "jarvis"|"user", text, provisional, ending} or null.
    // Whoever spoke last has it. `ending` = finished, going in CAPTION_HOLD_MS.
    caption: null,
    gesture: null,          // last gesture.state payload (+ legacy shape) or null
    intent: null,           // last gesture.intent
    vision: {
      presence: null, detections: [], auth: null, stranger: null,
      frame: { w: 0, h: 0, camera: null }, detectionsAt: 0,   // set by vision.detections
    },
    screen: null,           // last screen.context
    telemetry: null,        // last sys.telemetry payload
    daemons: {},            // name -> last sys.daemon payload
    alerts: [],             // bounded, newest last
    tools: [],              // bounded tool activity, newest last
    syslog: [],             // bounded, real sys.* / tool.* lines only
    // `live` is the step of the turn in progress. `steps` outlives the turn, for the trace.
    agent: { steps: [], confirm: null, live: null },
    absenceLock: false,     // the backend's lock while he is away (modules/absence_lock.py)
    lockSeq: 0,             // `seq` when it came up
    lockRefused: false,     // it has just refused a voice command
    awayLog: null,          // just unlocked: his spoken lines and alerts of the absence
  };
}

function cap(list, max) {
  return list.length > max ? list.slice(list.length - max) : list;
}

function pushLog(state, ts, level, source, text) {
  const id = state.seq + 1;
  return {
    seq: id,
    syslog: cap([...state.syslog, { id, ts, level, source, text }], MAX_SYSLOG),
  };
}

const squash = (s) => s.trim().replace(/\s+/g, " ").toLowerCase();

/**
 * An alert's title and message, without saying one line twice. A spoken line arrives
 * as the message with its first 80 characters as the title (the contract wants a
 * title), so the log read "<line> // <line>" and the toast repeated it. The same text
 * keeps the title; a title that is only the cut-off start of its message goes.
 */
const TITLE_CUT = 80;
function alertText(a) {
  const title = String(a.title || "");
  const message = String(a.message || "");
  const t = squash(title), m = squash(message);
  if (t === m) return { title, message: "" };
  if (title.length >= TITLE_CUT && m.startsWith(t)) return { title: "", message };
  return { title, message };
}

/** Nothing said while the desk is locked is kept for the screen that comes back. */
function withCaption(state, caption) {
  const next = state.absenceLock ? null : caption;
  return state.caption === next ? state : { ...state, caption: next };
}

const endCaption = (c) => (c && !c.ending ? { ...c, ending: true } : c);

/**
 * Is a turn being worked on? A voice turn says so with `p.state`, a typed command only
 * with its legacy `status`. Task and widget statuses use the same event and say nothing
 * about the turn: null.
 */
const WORKING = new Set(["THINKING", "EXECUTING", "processing_llm", "executing", "searching"]);
const NOT_WORKING = new Set([
  "online", "offline", "listening", "speaking", "interrupted", "booting", "waking",
  "security_locked", "security_listening", "security_override",
]);
function isWorking(voiceState, status) {
  if (voiceState) return WORKING.has(voiceState);
  if (WORKING.has(status)) return true;
  return NOT_WORKING.has(status) ? false : null;
}

/**
 * How long he goes on listening after a reply. The HUD counts it down by itself from one
 * `followup_remaining_ms`; a second frame in the same window must not refill the ring.
 */
function followupWindow(was, p, now) {
  if (!p.state) return was;                       // a typed command, a task: not about the mic
  if (p.state !== "FOLLOWUP_LISTENING") return null;
  const ms = Number(p.followup_remaining_ms);
  if (!(ms > 0)) return was;
  return { endsAt: now + ms, total: Math.max(ms, was?.total ?? 0) };
}

/** The absence lock comes up or goes down. Going down collects what it covered. */
function withLock(state, locked) {
  if (state.absenceLock === locked) return state;
  if (locked) return { ...state, absenceLock: true, lockSeq: state.seq, awayLog: null, caption: null };
  const lines = state.syslog.filter((l) => l.source === "alert" && l.id > state.lockSeq);
  // Whoever unlocked it is at the desk. A code typed with the camera covered leaves the
  // camera's last word at `left`, and it only speaks up on a change.
  const vision = state.vision.presence?.event === "left" ? { ...state.vision, presence: null } : state.vision;
  // the first is why it locked, the last ones are the news
  return { ...state, vision, absenceLock: false, lockRefused: false, awayLog: lines.length > 4 ? [lines[0], ...lines.slice(-3)] : lines };
}

function toolKey(frame, p) {
  return p.call_id || p.id || p.trace_id || frame.corr || null;
}

function toolName(p) {
  return p.tool || p.name || "tool";
}

function toolStatus(p) {
  if (p.denied) return "denied";
  if (p.ok === false || p.error) return "error";
  return p.verified ? "verified" : "unverified";
}

function daemonState(p) {
  return String(p.state || p.status || "UPDATE").toUpperCase();
}

/**
 * Pure reducer. `frame` is a bus frame ({ev, p, ts, corr, ...}) or a local action
 * (ev starting "hud.local."). Returns the SAME object when nothing changed.
 * `now` is injected so the function is deterministic under test.
 */
export function reducer(state, frame, now = Date.now()) {
  if (!frame || typeof frame.ev !== "string" || HIGH_RATE.has(frame.ev)) return state;
  const ev = frame.ev;
  const p = (frame.p && typeof frame.p === "object") ? frame.p : {};
  const ts = typeof frame.ts === "number" ? frame.ts * 1000 : now;

  switch (ev) {
    case "sys.hello": {
      // A HUD that opens or reconnects while he is away starts locked, and one that
      // comes back to a restarted backend does not stay behind a lock that is gone.
      let next = {
        ...withLock(state, p.absence_lock === true),
        link: { hello: true, schema: frame.v ?? null },
      };
      const snap = (p.snapshot && typeof p.snapshot === "object") ? p.snapshot : {};
      for (const key of HELLO_STATE_EVS) {
        const f = snap[key];
        if (f && typeof f === "object") next = reducer(next, { ...f, ev: key }, now);
      }
      return next;
    }

    case "voice.state": {
      const status = (p.legacy && p.legacy.status) || frame.status || null;
      const told = isWorking(p.state, status);
      const working = told ?? state.voice.working;
      const moved = working !== state.voice.working;
      let caption = state.caption;
      if (caption?.who === "user" && told !== null) {   // speech.* owns the other speaker's
        caption = told ? endCaption(caption) : null;    // being worked on, or an old subject
      }
      return {
        ...state,
        caption,
        agent: moved && state.agent.live ? { ...state.agent, live: null } : state.agent,
        voice: {
          ...state.voice,
          state: p.state || state.voice.state,
          working,
          prev: p.prev ?? state.voice.state,
          user: p.user ?? null,
          reason: p.reason || "",
          status,
          // a fresh turn starts with a clean partial transcript
          partial: p.state === "LISTENING" ? "" : state.voice.partial,
          interrupted: p.state === "INTERRUPTED" || state.voice.interrupted,
          followup: followupWindow(state.voice.followup, p, now),
        },
      };
    }
    case "voice.partial": {
      // The recogniser repeats itself every 20 ms of audio: only a change is a change.
      const text = p.text || "";
      const provisional = p.provisional === true;   // he paused, and may go on
      const c = state.caption;
      const shown = c?.who === "user" && !c.ending && c.text === text && c.provisional === provisional;
      if (text === state.voice.partial && (shown || !text || state.absenceLock)) return state;
      const caption = text ? { who: "user", text, provisional, ending: false } : c?.who === "user" ? null : c;
      return { ...withCaption(state, caption), voice: { ...state.voice, partial: text } };
    }
    case "voice.final":
      return {
        ...state,
        caption: state.caption?.who === "user" ? endCaption(state.caption) : state.caption,
        voice: { ...state.voice, final: p.text || "", partial: "" },
      };
    case "voice.latency":
      return { ...state, voice: { ...state.voice, latency: p } };
    case "voice.wake":
      return state;

    case "speech.start":
      // `text` is the whole reply here. The caption waits for the sentence he is saying.
      return {
        ...state,
        caption: null,
        voice: state.voice.interrupted ? { ...state.voice, interrupted: false } : state.voice,
        speech: { speaking: true, utteranceId: p.utterance_id ?? null, text: p.text || "", interrupted: false },
      };
    case "speech.sentence":
      return {
        ...withCaption(state, p.text ? { who: "jarvis", text: p.text, provisional: false, ending: false } : state.caption),
        speech: { ...state.speech, speaking: true, text: p.text || state.speech.text },
      };
    case "speech.end":
      return {
        ...state,
        caption: state.caption?.who === "jarvis" ? endCaption(state.caption) : state.caption,
        speech: { ...state.speech, speaking: false },
      };
    case "speech.interrupted":
      return { ...state, caption: null, speech: { ...state.speech, speaking: false, interrupted: true } };

    case "gesture.state":
      return { ...state, gesture: { ...p, type: "gesture_state", _rxAt: now } };
    case "gesture.intent":
      return { ...state, intent: { ...p, _rxAt: now } };

    case "vision.presence":
      // `event` is arrived|left|identified|unknown|lost_camera (VisionPresencePayload)
      return { ...state, vision: { ...state.vision, presence: { ...p, _rxAt: now } } };
    case "vision.detections":
      // boxes are NORMALISED [x, y, w, h] in 0..1; frame_w/h is the analysed frame size
      return {
        ...state,
        vision: {
          ...state.vision,
          detections: Array.isArray(p.detections) ? p.detections : [],
          frame: { w: Number(p.frame_w) || 0, h: Number(p.frame_h) || 0, camera: p.camera ?? null },
          detectionsAt: now,
        },
      };
    case "vision.auth":
      return { ...state, vision: { ...state.vision, auth: p } };
    case "vision.stranger":
      return { ...state, vision: { ...state.vision, stranger: { ...p, _rxAt: now } } };
    case "screen.context":
      return { ...state, screen: p };

    case "tool.start": {
      const id = state.seq + 1;
      const entry = {
        // real emitter (EngineController.execute) sends `arguments`, not `args`
        id, key: toolKey(frame, p), tool: toolName(p), args: p.arguments ?? p.args ?? null,
        status: "running", startedAt: now, endedAt: null,
        verified: false, output: "", evidence: [], error: null, durationMs: null,
      };
      const log = pushLog({ ...state, seq: id }, ts, "info", "tool", `TOOL ${entry.tool.toUpperCase()} STARTED`);
      return { ...state, ...log, tools: cap([...state.tools, entry], MAX_TOOLS) };
    }
    case "tool.result": {
      const key = toolKey(frame, p);
      const name = toolName(p);
      let idx = -1;
      for (let i = state.tools.length - 1; i >= 0; i--) {
        const t = state.tools[i];
        if (t.status !== "running") continue;
        if ((key && t.key === key) || (!key && t.tool === name) || (key && !t.key && t.tool === name)) {
          idx = i;
          break;
        }
      }
      const status = toolStatus(p);
      const tools = state.tools.slice();
      const done = {
        status, endedAt: now, verified: !!p.verified, output: p.output || "",
        evidence: Array.isArray(p.evidence) ? p.evidence : [],
        error: p.error || null, durationMs: p.duration_ms ?? null,
      };
      if (idx >= 0) {
        tools[idx] = { ...tools[idx], ...done };
      } else {
        // a result with no matching start (missed frame): still show it
        const id = state.seq + 1;
        tools.push({ id, key, tool: name, args: null, startedAt: now, ...done });
        state = { ...state, seq: id };
      }
      const level = status === "error" ? "error" : status === "denied" ? "warn" : "info";
      const log = pushLog(state, ts, level, "tool", `TOOL ${name.toUpperCase()} ${status.toUpperCase()}`);
      return { ...state, ...log, tools: cap(tools, MAX_TOOLS) };
    }

    case "agent.step": {
      const prev = state.agent.steps;
      const fresh = prev.length && prev[0].goal !== p.goal ? [] : prev;
      const live = { ...p, type: "agent_step" };
      const steps = cap([...fresh, live], MAX_AGENT_STEPS);
      const closes = p.event === "answer" || p.event === "cap" || p.event === "provider_failed";
      return { ...state, agent: { steps, confirm: closes ? null : state.agent.confirm, live } };
    }
    case "agent.parked": {
      const prev = state.agent.steps;
      const live = { ...p, type: "agent_parked", event: "parked", goal: prev[0]?.goal };
      return { ...state, agent: { steps: cap([...prev, live], MAX_AGENT_STEPS), confirm: null, live } };
    }
    case "agent.confirm":
      // the same event reports the resolution, so a resolved prompt clears
      return { ...state, agent: { ...state.agent, confirm: p.resolved ? null : { ...p, type: "agent_confirm" } } };

    case "sys.telemetry":
      return { ...state, telemetry: p };
    case "sys.daemon": {
      // The gauges need every beat, the log only a change: a line per beat had
      // SYSTEM_LOG retyping the same "RUNNING" every 2 s for a whole session.
      const name = p.name || p.daemon || "daemon";
      const next = { ...state, daemons: { ...state.daemons, [name]: p } };
      const before = state.daemons[name];
      if (before && daemonState(before) === daemonState(p)) return next;
      const log = pushLog(state, ts, "info", "daemon",
        `DAEMON ${String(name).toUpperCase()} ${daemonState(p)}`);
      return { ...next, ...log };
    }
    case "sys.alert":
    case "brain.stimulus": {
      // sys.alert = AlertPayload. brain.stimulus = StimulusPayload whose HUD part is
      // `hud` (an AlertPayload); a stimulus with no `hud` has nothing to show. The
      // orchestrator also re-emits a SHOWn stimulus as sys.alert carrying the
      // stimulus' corr (its id when it had none). brain.stimulus reaches the HUD
      // first, so BOTH directions de-dup on that key: one stimulus, one toast.
      const a = ev === "sys.alert" ? p : (p.hud && typeof p.hud === "object" ? p.hud : null);
      if (!a) return state;
      const corr = frame.corr ?? (ev === "brain.stimulus" ? (frame.id ?? null) : null);
      if (corr && state.alerts.some((x) => x.corr === corr)) return state;
      const level = a.level === "warn" || a.level === "critical" ? a.level : "info";
      const id = state.seq + 1;
      const alert = {
        id, ts, corr, level, ...alertText(a),
        speak: !!a.speak, dismissAfterS: typeof a.dismiss_after_s === "number" ? a.dismiss_after_s : null,
      };
      const lvl = alert.level === "critical" ? "error" : alert.level === "warn" ? "warn" : "info";
      const log = pushLog({ ...state, seq: id }, ts, lvl, "alert",
        [alert.title, alert.message].map((s) => s.trim()).filter(Boolean).join(" // "));
      return { ...state, ...log, alerts: cap([...state.alerts, alert], MAX_ALERTS) };
    }

    // ---- local actions (not wire events) ----
    case "hud.local.dismiss_alert":
      return state.alerts.some((a) => a.id === p.id)
        ? { ...state, alerts: state.alerts.filter((a) => a.id !== p.id) }
        : state;
    case "hud.local.gesture_expire": {
      const maxAge = typeof p.maxAgeMs === "number" ? p.maxAgeMs : 6000;
      const g = state.gesture;
      return g && g._rxAt && now - g._rxAt > maxAge ? { ...state, gesture: null } : state;
    }
    case "hud.local.clear_gesture":
      return state.gesture ? { ...state, gesture: null } : state;
    case "hud.local.clear_agent_confirm":
      return state.agent.confirm ? { ...state, agent: { ...state.agent, confirm: null } } : state;
    // The lock and unlock frames carry no `ev`; App.jsx translates them. Losing the
    // backend does not open the desk: only an unlock or the next hello does.
    case "hud.local.absence_lock":
      return p.locked === true && p.refused === true
        ? { ...withLock(state, true), lockRefused: true } : withLock(state, p.locked === true);
    // dispatchEvent sends these four itself, when their time is up
    case "hud.local.caption_over":
      return state.caption?.ending ? { ...state, caption: null } : state;
    case "hud.local.refused_over":
      return state.lockRefused ? { ...state, lockRefused: false } : state;
    case "hud.local.interrupted_over":
      return state.voice.interrupted
        ? { ...state, voice: { ...state.voice, interrupted: false } } : state;
    case "hud.local.away_log_over":
      return state.awayLog ? { ...state, awayLog: null } : state;
    case "hud.local.disconnected":
      return {
        ...state,
        link: { hello: false, schema: null },
        gesture: null,
        screen: null,       // what he was looking at is no longer known
        caption: null,
        agent: state.agent.live ? { ...state.agent, live: null } : state.agent,
        voice: { ...state.voice, state: "OFFLINE", status: "offline", working: false, interrupted: false, followup: null },
        speech: { ...state.speech, speaking: false },
      };
    default:
      return state;
  }
}

// ---- scheduling -------------------------------------------------------------

const raf = (fn) => (typeof requestAnimationFrame === "function"
  ? requestAnimationFrame(fn)
  : setTimeout(fn, 16));

/** A listener set that notifies at most once per animation frame. */
function makeChannel() {
  const listeners = new Set();
  let pending = false;
  return {
    subscribe(fn) {
      listeners.add(fn);
      return () => { listeners.delete(fn); };
    },
    notify() {
      if (pending) return;
      pending = true;
      raf(() => {
        pending = false;
        for (const fn of Array.from(listeners)) {
          try { fn(); } catch (e) { console.warn("[hudStore] listener error", e); }
        }
      });
    },
  };
}

const snapshotChannel = makeChannel();
const cursorChannel = makeChannel();
const levelsChannel = makeChannel();

let snapshot = initialState();
let cursor = null;                       // last gesture.cursor payload
let levels = { voice: null, speech: null };

// ---- public API -------------------------------------------------------------

export const subscribe = snapshotChannel.subscribe;
export const getSnapshot = () => snapshot;

export const subscribeCursor = cursorChannel.subscribe;
export const getCursor = () => cursor;

export const subscribeLevels = levelsChannel.subscribe;
export const getLevels = () => levels;

// Four things stay on screen for a while after the frame that brought them. The store
// notifies once per animation frame, so a state that is replaced at once is never drawn.
const holds = {};
function hold(ev, ms) {
  clearTimeout(holds[ev]);
  holds[ev] = setTimeout(() => dispatchEvent({ ev }), ms);
}

/** Feed one bus frame (or a local `hud.local.*` action) into the store. */
export function dispatchEvent(frame, now = Date.now()) {
  if (!frame || typeof frame.ev !== "string") return;
  const p = frame.p && typeof frame.p === "object" ? frame.p : null;
  if (frame.ev === "gesture.cursor") {
    cursor = p;
    cursorChannel.notify();
    return;
  }
  if (frame.ev === "voice.level") {
    levels = { ...levels, voice: p };
    levelsChannel.notify();
    return;
  }
  if (frame.ev === "speech.level") {
    levels = { ...levels, speech: p };
    levelsChannel.notify();
    return;
  }
  const next = reducer(snapshot, frame, now);
  if (next !== snapshot) {
    const before = snapshot;
    snapshot = next;
    if (next.voice.interrupted && (!before.voice.interrupted || next.voice.state === "INTERRUPTED")) {
      hold("hud.local.interrupted_over", INTERRUPTED_MS);
    }
    if (frame.ev === "hud.local.absence_lock" && next.lockRefused) hold("hud.local.refused_over", REFUSED_MS);
    if (next.awayLog && next.awayLog !== before.awayLog) hold("hud.local.away_log_over", AFTER_UNLOCK_MS);
    if (next.caption?.ending && !before.caption?.ending) hold("hud.local.caption_over", CAPTION_HOLD_MS);
    snapshotChannel.notify();
  }
}

/** Selector hook. The selector must return a stable reference (pick a field). */
export function useHudStore(selector = (s) => s) {
  return useSyncExternalStore(subscribe, () => selector(snapshot), () => selector(snapshot));
}

/** Test/dev helper: back to the empty state. */
export function resetHudStore() {
  snapshot = initialState();
  cursor = null;
  levels = { voice: null, speech: null };
  Object.values(holds).forEach(clearTimeout);
  snapshotChannel.notify();
  cursorChannel.notify();
  levelsChannel.notify();
}
