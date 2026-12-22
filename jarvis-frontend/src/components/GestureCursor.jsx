import React, { useEffect, useRef, useState } from "react";
import { jarvisBus } from "../bus";
import "./GestureCursor.scss";

/**
 * WP-3.3 — HUD gesture cursor.
 *
 * Subscribes to the bus `gesture.cursor` stream and draws a reticle at the
 * normalised (x, y) with a pinch fill ring. It hit-tests `[data-gesture-target]`
 * elements under the reticle (document.elementFromPoint + closest), highlights
 * the hovered one and clicks it when the payload's `click_seq` goes up -- the
 * backend bumps it once per click the gesture ENGINE commits, so the HUD and
 * the Windows cursor share one pinch decision. (Until 2026-12-22 the HUD ran
 * its own pinch >= 0.9 threshold: a pinch the engine rejected could still click
 * here, and a pinch-and-hold clicked on the way in.) The ring still shows the
 * live pinch amount. `gesture.intent`
 * swipes are re-dispatched as DOM CustomEvents `jarvis:gesture-swipe`
 * ({detail:{direction}}); `dismiss` closes the top widget (the last
 * `[data-gesture-close]` / `.activity-stage__close` button in the DOM, else a
 * `jarvis:gesture-dismiss` CustomEvent); `summon` fires `jarvis:gesture-summon`.
 * The reticle hides when no cursor event has arrived for ~1 s. Position is
 * written straight to the element (no React state per frame).
 */

const HIDE_AFTER_MS = 1000;
const SMOOTH = 0.35;    // per-display-frame lerp toward the latest sample
const RING_R = 15;
const RING_C = 2 * Math.PI * RING_R;
const HOVER_CLASS = "is-gesture-hover";

function topCloseButton() {
  const list = document.querySelectorAll("[data-gesture-close], .activity-stage__close");
  return list.length ? list[list.length - 1] : null;
}

export default function GestureCursor() {
  const rootRef = useRef(null);
  const ringRef = useRef(null);
  const [visible, setVisible] = useState(false);

  useEffect(() => {
    let hideTimer = null;
    let hovered = null;
    let lastSeq = null;     // click_seq last seen; null until the first payload
    let shown = false;
    // Render-side smoothing: the backend already filters (One-Euro + deadzone)
    // and holds through dropouts; this lerp only interpolates its ~30 Hz
    // samples to display rate.
    let tx = 0, ty = 0, cx = 0, cy = 0, raf = 0;

    const tick = () => {
      raf = 0;
      cx += (tx - cx) * SMOOTH;
      cy += (ty - cy) * SMOOTH;
      const root = rootRef.current;
      if (root) root.style.transform = `translate3d(${cx}px, ${cy}px, 0)`;
      if (shown && Math.hypot(tx - cx, ty - cy) > 0.3) raf = requestAnimationFrame(tick);
    };

    const setHover = (el) => {
      if (hovered === el) return;
      if (hovered) hovered.classList.remove(HOVER_CLASS);
      hovered = el;
      if (hovered) hovered.classList.add(HOVER_CLASS);
    };
    const hide = () => {
      shown = false;
      setVisible(false);
      setHover(null);
    };

    const onCursor = (frame) => {
      const p = frame && frame.p;
      if (!p || typeof p.x !== "number" || typeof p.y !== "number") return;
      const px = p.x * window.innerWidth;
      const py = p.y * window.innerHeight;
      const pinch = Math.min(Math.max(p.pinch || 0, 0), 1);
      if (ringRef.current) {
        ringRef.current.style.strokeDashoffset = String(RING_C * (1 - pinch));
      }
      tx = px; ty = py;
      if (!shown) {
        shown = true; setVisible(true);
        cx = px; cy = py;          // first sample: appear in place, no glide-in
      }
      if (!raf) raf = requestAnimationFrame(tick);
      // Grace hold: the reticle persists HIDE_AFTER_MS (> 300 ms) after the last
      // sample, so a 1-5 frame detector dropout never blinks it out.
      clearTimeout(hideTimer);
      hideTimer = setTimeout(hide, HIDE_AFTER_MS);

      const under = document.elementFromPoint(cx, cy);
      const target = under && under.closest ? under.closest("[data-gesture-target]") : null;
      setHover(target);
      // One click per engine click: the first payload only sets the baseline,
      // so a reconnect or a re-shown reticle can never replay an old click.
      const seq = typeof p.click_seq === "number" ? p.click_seq : null;
      if (seq !== null) {
        if (lastSeq !== null && seq > lastSeq && target) target.click();
        lastSeq = seq;
      }
    };

    const onIntent = (frame) => {
      const p = frame && frame.p;
      if (!p || !p.intent) return;
      const intent = p.intent;
      if (intent.startsWith("swipe_")) {
        window.dispatchEvent(new CustomEvent("jarvis:gesture-swipe",
          { detail: { direction: intent.slice(6) } }));
      } else if (intent === "dismiss") {
        const btn = topCloseButton();
        if (btn) btn.click();
        else window.dispatchEvent(new CustomEvent("jarvis:gesture-dismiss"));
      } else if (intent === "summon") {
        window.dispatchEvent(new CustomEvent("jarvis:gesture-summon"));
      }
    };

    const offCursor = jarvisBus.on("gesture.cursor", onCursor);
    const offIntent = jarvisBus.on("gesture.intent", onIntent);
    return () => {
      offCursor();
      offIntent();
      clearTimeout(hideTimer);
      if (raf) cancelAnimationFrame(raf);
      setHover(null);
    };
  }, []);

  return (
    <div
      ref={rootRef}
      className={`gesture-cursor${visible ? " is-visible" : ""}`}
      aria-hidden
    >
      <svg viewBox="-20 -20 40 40" width="40" height="40">
        <circle className="gesture-cursor__ring-bg" r={RING_R} />
        <circle
          ref={ringRef}
          className="gesture-cursor__ring"
          r={RING_R}
          strokeDasharray={RING_C}
          strokeDashoffset={RING_C}
          transform="rotate(-90)"
        />
        <circle className="gesture-cursor__dot" r="2.5" />
        <path className="gesture-cursor__tick" d="M0 -20 V-10 M0 20 V10 M-20 0 H-10 M20 0 H10" />
      </svg>
    </div>
  );
}
