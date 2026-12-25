// The auto-dismiss clock of the alert toasts (components/AlertToasts.jsx). Kept free of
// JSX so that jarvis-backend/test_hud_interrupted.py can run it under Node.

export const DEFAULT_DISMISS_S = 8;

/**
 * Bring `timers` (id -> timeout) in line with the toasts on screen: one per visible
 * toast that is not critical, started when it appears. Behind the absence lock nobody
 * sees them, so there are none; each toast gets its full time from the unlock.
 */
export function syncToastTimers(timers, visible, locked, dismiss) {
  const live = new Set();
  for (const a of locked ? [] : visible) {
    if (a.level === "critical") continue;
    live.add(a.id);
    if (timers.has(a.id)) continue;
    const s = a.dismissAfterS > 0 ? a.dismissAfterS : DEFAULT_DISMISS_S;
    timers.set(a.id, setTimeout(() => {
      timers.delete(a.id);
      dismiss(a.id);
    }, s * 1000));
  }
  for (const [id, t] of Array.from(timers)) {
    if (!live.has(id)) { clearTimeout(t); timers.delete(id); }
  }
}
