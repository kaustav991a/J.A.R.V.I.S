// What the status pill says (components/MicIndicator.jsx). Kept free of JSX so that
// jarvis-backend/test_hud_interrupted.py can run it under Node.

const OFF = { tone: "off", label: "MIC OFF", hint: "click to wake, or say the wake word" };
const LISTENING = { tone: "listening", label: "LISTENING", hint: "speak now" };
const THINKING = { tone: "busy", label: "THINKING", hint: "processing your request" };
const SPEAKING = { tone: "speaking", label: "SPEAKING", hint: "JARVIS is responding" };
const READY = { tone: "ready", label: "READY", hint: "click to talk, or say the wake word" };
const INTERRUPTED = { tone: "interrupted", label: "INTERRUPTED", hint: "JARVIS stopped talking" };

const BY_STATUS = new Map([
  ["offline", OFF],
  ["listening", LISTENING], ["security_listening", LISTENING], ["calibrating", LISTENING],
  ["processing_llm", THINKING], ["searching", THINKING],
  ["speaking", SPEAKING],
  ["interrupted", INTERRUPTED],
]);

/**
 * `interrupted`: he was cut off within the last 1.5 s (hudStore voice.interrupted).
 * A status nobody listed here is READY, so the pill always has a word in it.
 */
export function pillState(status, interrupted = false) {
  if (!status || status === "offline") return OFF;
  if (interrupted) return INTERRUPTED;
  return BY_STATUS.get(status) || READY;
}
