// HUD bus client (WP-1.5): owns the /ws connection, reconnect/backoff, cseq
// gap detection, sys.hello state restore and hud.command sending.
// The legacy App.jsx handler stays the consumer of every legacy frame via onRaw.

const STATE_EVS = [
  "voice.state", "gesture.state", "sys.telemetry", "screen.context", "vision.presence",
];
// Only these `status` values are pure state; result/sync frames are never replayed.
const PURE_STATE_STATUS = new Set([
  "online", "offline", "listening", "processing_llm", "searching", "speaking",
  "executing", "security_locked", "waking", "booting", "interrupted",
]);

class JarvisBus {
  constructor() {
    this._url = null;
    this._ws = null;
    this._want = false;
    this._timer = null;
    this._delay = 1000; // backoff 1s -> 30s
    this._listeners = []; // [prefix, fn]
    this._raw = [];
    this._hooks = {};
    this._queue = [];
    this._state = {};
    this._last = null; // last cseq seen on this connection
    this._lastSnap = 0;
  }

  state() { return this._state; }

  on(prefix, fn) {
    const entry = [prefix, fn];
    this._listeners.push(entry);
    return () => { this._listeners = this._listeners.filter((e) => e !== entry); };
  }

  onRaw(fn) {
    this._raw.push(fn);
    return () => { this._raw = this._raw.filter((f) => f !== fn); };
  }

  send(cmd, args = {}) {
    const msg = JSON.stringify({ ev: "hud.command", p: { cmd, args } });
    if (this._ws && this._ws.readyState === 1) {
      try { this._ws.send(msg); return true; } catch (e) { /* queue below */ }
    }
    if (this._queue.length < 100) this._queue.push(msg);
    return false;
  }

  /** Ask for the current state. The answer is another sys.hello. The caption opt-in
   *  belongs to the socket and starts off, so it goes along every time. */
  _snapshot() { return this.send("snapshot", { captions: true }); }

  // hooks: {onopen, onclose(ev), onerror, onconnectfail}
  connect(url, hooks = {}) {
    this._url = url;
    this._hooks = hooks;
    this._want = true;
    if (this._timer) { clearTimeout(this._timer); this._timer = null; }
    const old = this._ws;
    this._ws = null;
    try { old && old.close(1000); } catch (e) { /* noop */ }
    this._open();
  }

  close() {
    this._want = false;
    if (this._timer) { clearTimeout(this._timer); this._timer = null; }
    const old = this._ws;
    this._ws = null;
    try { old && old.close(1000); } catch (e) { /* noop */ }
  }

  _schedule() {
    if (!this._want || this._timer) return;
    const delay = this._delay;
    this._timer = setTimeout(() => { this._timer = null; this._open(); }, delay);
    this._delay = Math.min(delay * 2, 30000); // exponential backoff, cap 30s
  }

  _open() {
    if (!this._want) return;
    let ws;
    try {
      ws = new WebSocket(this._url);
    } catch (e) {
      if (this._hooks.onconnectfail) this._hooks.onconnectfail(e);
      this._schedule();
      return;
    }
    this._ws = ws;
    this._last = null;

    ws.onopen = () => {
      this._delay = 1000; // reset backoff on a healthy connection
      const q = this._queue; this._queue = [];
      q.forEach((m) => { try { ws.send(m); } catch (e) { /* drop */ } });
      if (this._hooks.onopen) this._hooks.onopen();
      if (this._ws === ws) this._snapshot();
    };
    ws.onerror = () => { if (this._hooks.onerror) this._hooks.onerror(); };
    ws.onclose = (ev) => {
      // A superseded socket (StrictMode double-mount, explicit reconnect) must not
      // schedule a reconnect of its own, or two live sockets end up running.
      if (this._ws !== ws) return;
      this._ws = null;
      if (this._hooks.onclose) this._hooks.onclose(ev);
      this._schedule();
    };
    ws.onmessage = (event) => this._handle(event);
  }

  _emit(frame) {
    const ev = frame.ev;
    if (typeof ev !== "string") return;
    for (const [prefix, fn] of this._listeners.slice()) {
      if (ev.startsWith(prefix)) {
        try { fn(frame); } catch (e) { console.warn("[bus] listener error", e); }
      }
    }
  }

  _rawOut(event) {
    for (const fn of this._raw.slice()) {
      try { fn(event); } catch (e) { console.warn("[bus] raw handler error", e); }
    }
  }

  _handle(event) {
    let frame;
    try { frame = JSON.parse(event.data); } catch (e) { return this._rawOut(event); }
    if (!frame || typeof frame !== "object" || typeof frame.ev !== "string") {
      return this._rawOut(event); // legacy-only frame
    }

    // Gap detection on cseq ONLY.
    if (typeof frame.cseq === "number") {
      if (this._last !== null && frame.cseq !== this._last + 1) {
        const now = Date.now();
        if (now - this._lastSnap > 1000) { this._lastSnap = now; this._snapshot(); }
      }
      this._last = frame.cseq;
    }

    if (frame.ev === "sys.hello") {
      const snap = (frame.p && frame.p.snapshot) || {};
      this._state = { ...snap };
      this._emit(frame);
      // Restore STATE only: never replay chat/result frames.
      for (const key of STATE_EVS) {
        const f = snap[key];
        if (!f || typeof f !== "object") continue;
        if (key === "voice.state" && !PURE_STATE_STATUS.has(f.status)) continue;
        this._rawOut({ data: JSON.stringify(f) });
      }
      return;
    }

    if (frame.ev === "sys.pong") {
      const t = frame.p && frame.p.t;
      if (typeof t === "number") {
        console.log(`[bus] rtt ${(performance.now() - t).toFixed(1)} ms`);
      }
      this._emit(frame);
      return;
    }

    if (STATE_EVS.includes(frame.ev)) {
      const status = frame.status;
      if (frame.ev !== "voice.state" || PURE_STATE_STATUS.has(status)) {
        this._state[frame.ev] = frame;
      }
    }
    this._emit(frame);
    this._rawOut(event); // legacy handler: keys are flattened on the same frame
  }
}

export const jarvisBus = new JarvisBus();
if (typeof window !== "undefined") window.jarvisBus = jarvisBus;
export default jarvisBus;
