import React from "react";
import { motion, AnimatePresence } from "framer-motion";
import {
  Pointer,
  Hand,
  MousePointerClick,
  Grab,
  ArrowUpDown,
  MousePointer2,
  Ban,
  ScanFace,
  VolumeX,
  MoveHorizontal,
  Minimize2,
  Maximize2,
} from "lucide-react";
import "./GestureGuide.scss";

const HUD_EASE = [0.16, 1, 0.3, 1];

// pose (from the backend gesture engine) -> which card lights up live
const POSE_TO_CARD = {
  index_only: "start",
  palm: "move",
  fist: "grab",
  two_finger: "scroll",
  back_palm: "stop",
};

const CARDS = [
  {
    id: "start",
    Icon: Pointer,
    title: "START",
    line: "Hold your INDEX FINGER up for 1 second.",
    sub: "Control always starts OFF. This arms it.",
  },
  {
    id: "move",
    Icon: Hand,
    title: "MOVE CURSOR",
    line: "Open palm facing the camera. The whole hand steers.",
    sub: "Turn the BACK of your hand briefly to freeze the cursor while you reposition.",
  },
  {
    id: "click",
    Icon: MousePointerClick,
    title: "CLICK",
    line: "Tap THUMB + INDEX together, then let go = left click.",
    sub: "Tap twice within 1 second at the same spot = double-click.",
  },
  {
    id: "rightclick",
    Icon: MousePointer2,
    title: "RIGHT CLICK",
    line: "Hold THUMB + INDEX together for 1.5 seconds, then let go.",
    sub: "Keep the fingertips touching the whole time. Let go early and it is a left click.",
  },
  {
    id: "grab",
    Icon: Grab,
    title: "GRAB & DRAG",
    line: "Close your FIST to grab, move it, open to drop.",
    sub: "Click and grab are separate — a click can never drag-select.",
  },
  {
    id: "scroll",
    Icon: ArrowUpDown,
    title: "SCROLL",
    line: "INDEX + MIDDLE fingers up. The height you start at is neutral.",
    sub: "Like a joystick: hold above it to keep scrolling up, below it to scroll down. Further away = faster.",
  },
  {
    id: "stop",
    Icon: Ban,
    title: "CONTROL OFF",
    line: "Show the BACK of your open hand for 1.5 seconds.",
    sub: "Flip the hand like a stop sign facing you.",
  },
  {
    id: "silence",
    Icon: VolumeX,
    title: "STOP SPEAKING",
    line: "Open palm to the camera, thumb out, held still for 0.35 seconds.",
    sub: "Cuts J.A.R.V.I.S. off mid-sentence. Not while your hand is steering the cursor: there an open palm only moves it.",
  },
  {
    id: "dismiss",
    Icon: Minimize2,
    title: "DISMISS",
    line: "Close an open palm into a FIST.",
    sub: "With control OFF. Closes the camera, media or map view, or else the top alert.",
  },
  {
    id: "swipe",
    Icon: MoveHorizontal,
    title: "SWIPE",
    line: "Sweep an open palm left, right, up or down, fast: a quarter of the view in 0.3 seconds.",
    sub: "With control OFF. Recognised, but no action is assigned to it yet.",
  },
  {
    id: "summon",
    Icon: Maximize2,
    title: "SUMMON",
    line: "Open a FIST into a palm.",
    sub: "With control OFF. Recognised, but no action is assigned to it yet.",
  },
  {
    id: "security",
    Icon: ScanFace,
    title: "BIOMETRIC GATE",
    line: "Gestures obey the enrolled owner only. Others are denied.",
    sub: "Leave the desk → soft-lock + screen off. Come back → your face unlocks.",
  },
];

export default function GestureGuide({ open, gesture, onClose }) {
  const pose = gesture?.pose;
  const liveCard = gesture ? POSE_TO_CARD[pose] : null;
  const engaged = !!gesture?.engaged;
  const denied = !!gesture?.denied || gesture?.state === "denied";
  const locked = !!gesture?.locked;
  const owner = !!gesture?.owner;
  const progress = Math.max(gesture?.start_progress || 0, gesture?.stop_progress || 0);
  const live = !!gesture; // any gesture_state frame ever received = daemon alive

  return (
    <AnimatePresence>
      {open && (
        <motion.aside
          key="jarvis-gesture-guide"
          className="gesture-guide"
          initial={{ opacity: 0, x: 40 }}
          animate={{ opacity: 1, x: 0 }}
          exit={{ opacity: 0, x: 40 }}
          transition={{ duration: 0.45, ease: HUD_EASE }}
        >
          <div className="gesture-guide__header">
            <span className="gesture-guide__title">
              <span className="gesture-guide__dot" aria-hidden />
              GESTURE CONTROL // FIELD MANUAL
            </span>
            <button
              type="button"
              className="gesture-guide__close"
              onClick={onClose}
              title="Close guide"
              aria-label="Close guide"
            >
              ✕
            </button>
          </div>

          <div
            className={`gesture-guide__status ${
              denied
                ? "is-denied"
                : locked
                ? "is-locked"
                : engaged
                ? "is-active"
                : ""
            }`}
          >
            {!live ? (
              <span>PRACTICE MODE OFFLINE — gesture daemon not reporting</span>
            ) : denied ? (
              <span>UNAUTHORIZED — control is locked to the enrolled owner</span>
            ) : locked ? (
              <span>DESK SOFT-LOCKED — face the camera to unlock</span>
            ) : (
              <span>
                LIVE · {engaged ? "CONTROL ACTIVE" : "CONTROL OFF"} · POSE:{" "}
                {(pose || "none").replace("_", " ").toUpperCase()} · OWNER{" "}
                {owner ? "✓" : "—"}
              </span>
            )}
            {live && progress > 0 && (
              <div className="gesture-guide__hold">
                <div
                  className="gesture-guide__hold-bar"
                  style={{ width: `${Math.round(progress * 100)}%` }}
                />
              </div>
            )}
          </div>

          <div className="gesture-guide__body">
            {CARDS.map(({ id, Icon, title, line, sub }) => (
              <div
                key={id}
                className={`gesture-card ${liveCard === id ? "is-live" : ""}`}
              >
                <div className="gesture-card__icon">
                  <Icon size={26} strokeWidth={1.6} />
                </div>
                <div className="gesture-card__text">
                  <span className="gesture-card__title">
                    {title}
                    {liveCard === id && (
                      <span className="gesture-card__seen">SEEN</span>
                    )}
                  </span>
                  <p className="gesture-card__line">{line}</p>
                  {sub && <p className="gesture-card__sub">{sub}</p>}
                </div>
              </div>
            ))}
            <p className="gesture-guide__foot">
              Voice: “hand control on / off” · “auto lock on / off”. Practice
              live — the matching card lights up as the camera sees your hand.
            </p>
          </div>
        </motion.aside>
      )}
    </AnimatePresence>
  );
}
