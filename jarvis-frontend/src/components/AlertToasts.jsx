import React, { useEffect, useRef } from "react";
import { useHudStore, dispatchEvent } from "../hudStore";
import "./AlertToasts.scss";

// WP-4.4. Renders sys.alert + stimulus HUD payloads (both land in `s.alerts`).
// At most MAX_VISIBLE toasts show, newest on top; older ones wait in the queue and
// their auto-dismiss clock only starts once they are visible. `critical` persists
// until dismissed (click, palm `dismiss` intent, or the DOM dismiss event).
export const MAX_VISIBLE = 3;
export const DEFAULT_DISMISS_S = 8;
const DOM_DEDUP_MS = 400;

const dismiss = (id) => dispatchEvent({ ev: "hud.local.dismiss_alert", p: { id } });

export default function AlertToasts() {
  const alerts = useHudStore((s) => s.alerts);
  const intent = useHudStore((s) => s.intent);

  // newest first, capped; the rest stay queued in the store
  const visible = alerts.slice(-MAX_VISIBLE).reverse();
  const queued = Math.max(0, alerts.length - visible.length);
  const topId = visible.length ? visible[0].id : null;

  const topRef = useRef(null);
  topRef.current = topId;
  const lastDismissAt = useRef(0);
  const seenIntent = useRef(intent ? intent._rxAt : 0);

  const dismissTop = () => {
    if (topRef.current == null) return;
    lastDismissAt.current = Date.now();
    dismiss(topRef.current);
  };

  // Auto-dismiss timers: one per visible non-critical toast, started when it appears.
  const timers = useRef(new Map());
  const visibleKey = visible.map((a) => `${a.id}:${a.level}:${a.dismissAfterS}`).join("|");
  useEffect(() => {
    const live = new Set();
    for (const a of visible) {
      if (a.level === "critical") continue;
      live.add(a.id);
      if (timers.current.has(a.id)) continue;
      const s = a.dismissAfterS > 0 ? a.dismissAfterS : DEFAULT_DISMISS_S;
      timers.current.set(a.id, setTimeout(() => {
        timers.current.delete(a.id);
        dismiss(a.id);
      }, s * 1000));
    }
    for (const [id, t] of Array.from(timers.current)) {
      if (!live.has(id)) { clearTimeout(t); timers.current.delete(id); }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [visibleKey]);
  useEffect(() => () => {
    timers.current.forEach((t) => clearTimeout(t));
    timers.current.clear();
  }, []);

  // Palm dismiss from the store. GestureCursor already clicks an open overlay's close
  // button on the same intent, so only act when none is open (no double dismissal).
  useEffect(() => {
    if (!intent || intent.intent !== "dismiss" || intent._rxAt === seenIntent.current) return;
    seenIntent.current = intent._rxAt;
    if (document.querySelector("[data-gesture-close], .activity-stage__close")) return;
    dismissTop();
  }, [intent]);

  // DOM event fallback (GestureCursor re-dispatches it when no overlay is open);
  // skipped when the store path just handled the same gesture.
  useEffect(() => {
    const onDismiss = () => {
      if (Date.now() - lastDismissAt.current < DOM_DEDUP_MS) return;
      dismissTop();
    };
    window.addEventListener("jarvis:gesture-dismiss", onDismiss);
    return () => window.removeEventListener("jarvis:gesture-dismiss", onDismiss);
  }, []);

  const hasCritical = visible.some((a) => a.level === "critical");

  return (
    <div
      className="alert-toasts"
      aria-live={hasCritical ? "assertive" : "polite"}
      aria-atomic="false"
      data-alert-count={alerts.length}
    >
      {visible.map((a) => (
        <div
          key={a.id}
          className={`alert-toast is-${a.level}`}
          role={a.level === "critical" ? "alert" : "status"}
        >
          <div className="alert-toast__body">
            {a.title && <div className="alert-toast__title">{a.title}</div>}
            {a.message && a.message !== a.title && (
              <div className="alert-toast__message">{a.message}</div>
            )}
          </div>
          <button
            type="button"
            className="alert-toast__close"
            data-gesture-target="alert-dismiss"
            aria-label={`Dismiss alert: ${a.title || a.message}`}
            onClick={() => dismiss(a.id)}
          >
            ×
          </button>
        </div>
      ))}
      {queued > 0 && <div className="alert-toasts__queued">+{queued} QUEUED</div>}
    </div>
  );
}
