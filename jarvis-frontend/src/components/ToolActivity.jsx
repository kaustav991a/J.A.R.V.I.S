import React, { useEffect, useMemo, useState } from "react";
import { useHudStore } from "../hudStore";
import "./ToolActivity.scss";

// WP-4.3: one card per tool.start, resolved by its tool.result (correlated on
// trace_id in the store). Resolved cards fade after FADE_AFTER_MS; at most
// MAX_CARDS are shown (running ones are never hidden by finished ones).
const FADE_AFTER_MS = 6000;
const MAX_CARDS = 4;

const GLYPH = {
  running: "…",
  verified: "✔",        // solid tick: an observer saw the effect
  unverified: "✓",      // outline tick: ok, but nothing confirmed it
  denied: "!",
  error: "✕",
};
const WORD = {
  running: "RUNNING",
  verified: "VERIFIED",
  unverified: "DONE, UNVERIFIED",
  denied: "DENIED",
  error: "FAILED",
};

function visibleTools(tools, now, fadeMs = FADE_AFTER_MS, max = MAX_CARDS) {
  const live = tools.filter((t) => t.status === "running" || (t.endedAt != null && now - t.endedAt < fadeMs));
  return live.length > max ? live.slice(live.length - max) : live;
}

export default function ToolActivity() {
  const tools = useHudStore((s) => s.tools);
  const [now, setNow] = useState(() => Date.now());

  // Wake only while a resolved card is waiting to fade; idle HUD = no timer.
  const nextExpiry = useMemo(() => {
    let soonest = null;
    for (const t of tools) {
      if (t.endedAt != null) {
        const at = t.endedAt + FADE_AFTER_MS;
        if (at > now && (soonest === null || at < soonest)) soonest = at;
      }
    }
    return soonest;
  }, [tools, now]);

  useEffect(() => {
    if (nextExpiry === null) return undefined;
    const id = setTimeout(() => setNow(Date.now()), Math.max(50, nextExpiry - Date.now() + 20));
    return () => clearTimeout(id);
  }, [nextExpiry]);

  const cards = visibleTools(tools, now);
  if (!cards.length) return null;

  return (
    <section className="tool-activity" aria-label="Tool activity" aria-live="polite">
      {cards.map((t) => (
        <article key={t.id} className={`tool-card is-${t.status}`} data-status={t.status}>
          <span className={`tool-card__tick tool-card__tick--${t.status}`} aria-hidden>
            {GLYPH[t.status] || "?"}
          </span>
          <div className="tool-card__body">
            <span className="tool-card__name">{t.tool}</span>
            <span className="tool-card__state">
              {WORD[t.status] || t.status.toUpperCase()}
              {t.durationMs != null && ` · ${Math.round(t.durationMs)} ms`}
            </span>
            {t.error && <span className="tool-card__err">{String(t.error).slice(0, 80)}</span>}
          </div>
        </article>
      ))}
    </section>
  );
}
