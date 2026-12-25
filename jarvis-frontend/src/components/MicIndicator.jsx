import React from "react";
import { Mic, MicOff } from "lucide-react";
import { useHudStore } from "../hudStore";
import { pillState } from "../voicePill";
import "./MicIndicator.scss";

// The visible voice affordance a voice-first product was missing. It mirrors the
// REAL backend voice state (statuses already broadcast on the WS) so you can see
// whether JARVIS is listening / thinking / speaking, and it is the click-to-talk
// button: a click POSTs /api/listen, which the SERVER-side microphone loop picks
// up between listen windows (so it takes a moment, and offline it wakes him).
// After a stop it says INTERRUPTED for 1.5 s: the backend is LISTENING again at once,
// so the state itself is gone before it can be drawn.
export default function MicIndicator({ status, onClick }) {
  const interrupted = useHudStore((s) => s.voice.interrupted);
  const s = pillState(status, interrupted);
  const Icon = s.tone === "off" ? MicOff : Mic;
  return (
    <button
      type="button"
      className={`mic-indicator is-${s.tone}`}
      onClick={onClick}
      title={`Voice: ${s.label}. ${s.hint}.`}
      aria-label={`Voice status: ${s.label}. ${s.hint}.`}
    >
      <span className="mic-indicator__icon">
        <Icon size={15} strokeWidth={1.8} />
      </span>
      <span className="mic-indicator__label">{s.label}</span>
      {s.tone === "listening" && (
        <span className="mic-indicator__wave" aria-hidden>
          <i /><i /><i /><i />
        </span>
      )}
    </button>
  );
}
