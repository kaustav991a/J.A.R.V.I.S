import React from "react";
import { CAPTION_HOLD_MS, useHudStore } from "../hudStore";
import "./LiveCaptions.scss";

// The sentence being spoken, or what the recogniser hears so far. The store decides who
// has the line and when it goes (`caption` in hudStore.js); this only draws it.
//
// Private text: mount it inside <LockVeil>. The store also drops it when the desk locks.

const SPEAKER = { jarvis: "J.A.R.V.I.S.", user: "YOU" };
/** Longer than this it takes the smaller type, so that two lines still hold it. */
const LONG = 140;

export default function LiveCaptions() {
  const caption = useHudStore((s) => s.caption);
  if (!caption) return null;
  const { who, text, provisional, ending } = caption;
  const mods = [
    `is-${who}`,
    provisional && "is-provisional",
    ending && "is-ending",
    text.length > LONG && "is-long",
  ].filter(Boolean).join(" ");
  return (
    <div
      className={`live-captions ${mods}`}
      style={ending ? { animationDuration: `${CAPTION_HOLD_MS}ms` } : undefined}
    >
      <span className="live-captions__who">{SPEAKER[who]}</span>
      <p className="live-captions__text"><span>{text}</span></p>
    </div>
  );
}
