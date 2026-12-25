import React, { useEffect, useRef, useState } from "react";
import "./CameraFeedWidget.scss";
import { API_BASE } from "../api";
import { useHudStore } from "../hudStore";

// WP-4.4: detections and presence arrive as bus events (`vision.detections`,
// `vision.presence`) through the HUD store — there is no polling of the backend.
// The widget is "offline" when the newest of those events is older than this, or
// when a `lost_camera` presence event arrived after the last detections.
const OFFLINE_AFTER_MS = 20_000;
const CLOCK_TICK_MS = 2_000; // re-evaluates staleness only; touches no network

// The backend caps a single MJPEG response at 120s so a forgotten <img> can't hold
// a reader forever. When it ends, the browser just freezes on the last frame with
// no error event — so re-request before that, and on any error.
const STREAM_RESTART_MS = 100_000;
const STREAM_RETRY_MS = 4_000;
const STREAM_FPS = 12;
const STREAM_PATH = "/api/camera/stream";
const FALLBACK_FRAME = { w: 640, h: 480 };
const NO_DETECTIONS = [];

// Box colour by what JARVIS sees: intruder/unknown = red, known person = gold, object = cyan.
function colorFor(det) {
  if (det.label === "person") {
    if (!det.identity || det.identity === "Unknown Person") return "#ff3366";
    return "#ffb800";
  }
  return "#00ffcc";
}

function labelFor(det) {
  if (det.label === "person") {
    const who = det.identity || "PERSON";
    const emo = det.emotion ? ` · ${det.emotion}` : "";
    return `${who.toUpperCase()}${emo}`;
  }
  return `${String(det.label || "OBJECT").toUpperCase()} ${Math.round((det.conf || 0) * 100)}%`;
}

// Review batch 9: a detection whose `box` is missing or the wrong shape used to
// reach `const [x1, y1, x2, y2] = det.box` and throw — and a render-time throw
// in React unmounts the whole tree, so ONE malformed frame from the vision
// daemon white-screened the HUD. That is finding 8's shape (a corrupt saved
// widget position did exactly this) arriving down the live wire instead of out
// of localStorage. Anything unusable is skipped; the rest of the frame still
// draws. The box is normalised [x, y, w, h] (0..1) on the wire.
function usableBox(det) {
  const b = det && det.box;
  if (!Array.isArray(b) || b.length !== 4) return null;
  if (!b.every((n) => typeof n === "number" && Number.isFinite(n))) return null;
  return b;
}

export default function CameraFeedWidget() {
  const detections = useHudStore((s) => s.vision.detections) || NO_DETECTIONS;
  const frame = useHudStore((s) => s.vision.frame);
  const detectionsAt = useHudStore((s) => s.vision.detectionsAt);
  const presence = useHudStore((s) => s.vision.presence);
  // The gesture daemon says `no_signal` when its camera stops giving frames. The
  // stream ends then, and an <img> keeps the last image of a stream that ended, so
  // without this the panel says LIVE over a frozen picture.
  const noSignal = useHudStore((s) => s.gesture?.state === "no_signal");

  const [now, setNow] = useState(() => Date.now());
  const [streamError, setStreamError] = useState(false);
  // True once the <img> has actually painted a frame of the MJPEG stream. This —
  // not the arrival of vision events — is what "the camera is live" means: with
  // JARVIS_GESTURE=0 and JARVIS_AMBIENT_VISION=0 there are no vision events at
  // all, and the panel used to say CAMERA OFFLINE without ever asking for a frame.
  const [streamLive, setStreamLive] = useState(false);
  const [nonce, setNonce] = useState(0);
  const [seenNoSignal, setSeenNoSignal] = useState(false);
  const retryRef = useRef(null);

  // Derive-during-render (React's documented alternative to set-state-in-effect).
  if (noSignal !== seenNoSignal) {
    setSeenNoSignal(noSignal);
    setStreamLive(false);
    setStreamError(noSignal);
    if (!noSignal) setNonce(nonce + 1); // the old stream is over: ask for a new one
  }

  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), CLOCK_TICK_MS);
    return () => clearInterval(t);
  }, []);

  // Re-request the stream before the server's own cap expires, so the panel
  // never sits on a silently-frozen last frame.
  useEffect(() => {
    const t = setInterval(() => setNonce((n) => n + 1), STREAM_RESTART_MS);
    return () => clearInterval(t);
  }, []);

  useEffect(() => () => clearTimeout(retryRef.current), []);

  const onStreamError = () => {
    setStreamError(true);
    setStreamLive(false);
    clearTimeout(retryRef.current);
    retryRef.current = setTimeout(() => {
      setStreamError(false);
      setNonce((n) => n + 1);
    }, STREAM_RETRY_MS);
  };

  const streamUrl = `${API_BASE}${STREAM_PATH}?fps=${STREAM_FPS}&n=${nonce}`;
  const fw = frame && frame.w > 0 ? frame.w : FALLBACK_FRAME.w;
  const fh = frame && frame.h > 0 ? frame.h : FALLBACK_FRAME.h;

  const presenceAt = presence && presence._rxAt ? presence._rxAt : 0;
  const lastEventAt = Math.max(detectionsAt || 0, presenceAt);
  const lostCamera = !!presence && presence.event === "lost_camera" && presenceAt >= (detectionsAt || 0);
  const stale = lastEventAt === 0 || now - lastEventAt > OFFLINE_AFTER_MS;
  // The stream is ALWAYS requested: asking is what starts the backend's on-demand
  // camera owner (modules/camera_owner.py) when no vision daemon is running. The
  // panel is offline only when no frame is on screen.
  const eventsOffline = lostCamera || stale;
  const showStream = !streamError;
  const offline = !streamLive;
  const intruder = !offline && !eventsOffline && !!presence && presence.event === "unknown";

  const persons = detections.filter((d) => d && d.label === "person").length;
  const objects = detections.length - persons;

  return (
    <div className="camera-feed-ui holographic-ui">
      <div className={`cam-viewport ${intruder ? "is-intruder" : ""}`}>
        {showStream && (
          <img
            className="cam-stream"
            src={streamUrl}
            alt="optical feed"
            onError={onStreamError}
            onLoad={() => {
              setStreamError(false);
              setStreamLive(true);
            }}
          />
        )}

        {/* Detection overlay — viewBox matches the analysed frame so boxes scale
            with the video (both use contain / meet, so they letterbox identically).
            Wire boxes are normalised, so they are scaled by the frame size here. */}
        {!offline && (
          <svg
            className="cam-overlay"
            viewBox={`0 0 ${fw} ${fh}`}
            preserveAspectRatio="xMidYMid meet"
          >
            {detections.map((det, i) => {
              const box = usableBox(det);
              if (!box) return null;          // skip it, never crash the panel
              const [bx, by, bw, bh] = box;
              const x1 = bx * fw;
              const y1 = by * fh;
              const w = bw * fw;
              const h = bh * fh;
              const x2 = x1 + w;
              const y2 = y1 + h;
              const c = colorFor(det);
              const bracket = Math.min(w, h) * 0.22;
              return (
                <g key={i} className="cam-det">
                  <rect x={x1} y={y1} width={w} height={h} fill="none" stroke={c} strokeWidth="2" opacity="0.85" />
                  {/* corner brackets for the targeting look */}
                  <path d={`M${x1},${y1 + bracket} L${x1},${y1} L${x1 + bracket},${y1}`} stroke={c} strokeWidth="3" fill="none" />
                  <path d={`M${x2 - bracket},${y1} L${x2},${y1} L${x2},${y1 + bracket}`} stroke={c} strokeWidth="3" fill="none" />
                  <path d={`M${x1},${y2 - bracket} L${x1},${y2} L${x1 + bracket},${y2}`} stroke={c} strokeWidth="3" fill="none" />
                  <path d={`M${x2 - bracket},${y2} L${x2},${y2} L${x2},${y2 - bracket}`} stroke={c} strokeWidth="3" fill="none" />
                  <rect x={x1} y={Math.max(0, y1 - 22)} width={Math.max(labelFor(det).length * 9 + 12, 60)} height="20" fill={c} opacity="0.85" />
                  <text x={x1 + 6} y={Math.max(14, y1 - 8)} className="cam-det-label" fill="#05121a">
                    {labelFor(det)}
                  </text>
                </g>
              );
            })}
          </svg>
        )}

        {/* Live HUD chrome */}
        <div className="cam-corner tl" />
        <div className="cam-corner tr" />
        <div className="cam-corner bl" />
        <div className="cam-corner br" />
        <div className="cam-scanline" />

        {offline && (
          <div className="cam-signal-lost" role="status">
            <span className="cam-lost-glyph">⚠</span>
            <span>{noSignal ? "NO CAMERA PICTURE" : streamError ? "CAMERA OFFLINE" : "CONNECTING"}</span>
            <span className="cam-lost-sub">
              {noSignal
                ? "the camera stopped sending pictures — opening it again"
                : lostCamera
                ? "camera lost — check the camera is plugged in"
                : streamError
                ? "no camera available — retrying; check the USB webcam is plugged in and free"
                : "connecting to the camera…"}
            </span>
          </div>
        )}

        {!offline && (
          <div className="cam-live-tag">
            <span className="cam-live-dot" /> LIVE
          </div>
        )}

        {intruder && (
          <div className="cam-intruder-banner">⚠ UNIDENTIFIED PRESENCE</div>
        )}
      </div>

      <div className="cam-status-bar">
        <span>OBJECTS: <b>{objects}</b></span>
        <span>TRACKING: <b>{persons}</b></span>
        <span className={offline ? "cam-stat-off" : "cam-stat-on"}>
          {!offline ? "● ONLINE" : streamError ? "● OFFLINE" : "● CONNECTING"}
        </span>
      </div>
    </div>
  );
}
