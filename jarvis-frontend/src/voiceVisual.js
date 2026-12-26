// The one answer to "what is he doing", for everything on screen that changes colour or
// pace with it: the orb, the reticle around it and the light in the room. Free of JSX, so
// it can be run under Node like voicePill.js.

/** Bus states that speak for themselves. FOLLOWUP_LISTENING: still open after a reply. */
const SPOKEN = new Set([
  "LISTENING", "FOLLOWUP_LISTENING", "THINKING", "EXECUTING", "SPEAKING", "INTERRUPTED", "LOCKDOWN",
]);

// A typed command never moves the bus state: it arrives as a legacy status alone.
const BY_STATUS = new Map([
  ["listening", "LISTENING"], ["security_listening", "LISTENING"],
  ["calibrating", "LISTENING"], ["waking", "LISTENING"],
  ["processing_llm", "THINKING"], ["searching", "THINKING"],
  ["executing", "EXECUTING"],
  ["speaking", "SPEAKING"],
  ["interrupted", "INTERRUPTED"],
]);

/** One of the names in SPOKEN, or STANDBY when nothing is going on. */
export function visualState(voiceState, status) {
  if (status === "security_override") return "LOCKDOWN";
  if (SPOKEN.has(voiceState)) return voiceState;
  return BY_STATUS.get(status) || "STANDBY";
}
