import React, { useState } from "react";
import { API_BASE } from "../api";
import { useHudStore } from "../hudStore";
import "./AbsenceLock.scss";

/**
 * The desk while he is away. The lock itself is the backend's
 * (modules/absence_lock.py): this screen covers the HUD and takes the unlock code.
 * It never decides that the desk is open. The backend's unlock frame takes it away.
 */
export default function AbsenceLock({ active, onNotLocked }) {
  const refused = useHudStore((s) => s.lockRefused);
  if (!active) return null;
  return (
    <div className="absence-lock" role="dialog" aria-modal="true" aria-label="Desk locked">
      <h1 className="absence-lock__title">DESK LOCKED</h1>
      <p className="absence-lock__hint" role="status">
        {refused && "Voice command refused. "}Let the camera see you, or type your unlock code.
      </p>
      <UnlockForm onNotLocked={onNotLocked} />
    </div>
  );
}

function UnlockForm({ onNotLocked }) {
  const [code, setCode] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);

  const submit = async (e) => {
    e.preventDefault();
    const typed = code.trim();
    if (!typed || busy) return;
    setCode("");
    setBusy(true);
    try {
      const res = await fetch(`${API_BASE}/api/unlock`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ code: typed }),
      });
      const body = await res.json().catch(() => ({}));
      if (body.reason === "not_locked") onNotLocked();
      else if (body.reason === "too_many") setNote(`Too many wrong codes. Try again in ${body.retry_s} s.`);
      else if (body.reason === "wrong_code") setNote("Wrong code.");
      else setNote(res.ok ? "" : `The backend refused that (HTTP ${res.status}).`);
    } catch {
      setNote("The backend does not answer. Is it running?");
    } finally {
      setBusy(false);
    }
  };

  return (
    <form className="absence-lock__form" onSubmit={submit}>
      <input
        className="absence-lock__input"
        type="password"
        autoComplete="off"
        autoFocus
        aria-label="Unlock code"
        value={code}
        onChange={(e) => setCode(e.target.value)}
      />
      <button className="absence-lock__go" type="submit" disabled={busy}>
        UNLOCK
      </button>
      <p className="absence-lock__note" role="alert">{note}</p>
    </form>
  );
}

/**
 * Hides its children and takes them out of reach (mouse, Tab, screen reader) without
 * unmounting them: his notes and a half-typed command are as he left them.
 */
export function LockVeil({ locked, children }) {
  return (
    <div inert={locked} style={{ display: "contents", visibility: locked ? "hidden" : undefined }}>
      {children}
    </div>
  );
}
