import React, { useState, useEffect, useRef } from 'react';
import Visualizer from './components/Visualizer';
import TypewriterText from './components/TypewriterText';
import './NotchView.scss';
import { WS_BASE } from './api';

/**
 * NOTCH VIEW — rendered inside the tiny top-center Electron window.
 * Shows the voice visualizer orb + a one-line status/listening indicator.
 */
export default function NotchView() {
  const [status, setStatus] = useState('offline');
  const [statusLabel, setStatusLabel] = useState('STANDBY');
  const socket = useRef(null);

  useEffect(() => {
    socket.current = new WebSocket(`${WS_BASE}/ws`);

    socket.current.onopen = () => {
      setStatus('online');
      setStatusLabel('ONLINE');
    };

    socket.current.onmessage = (event) => {
      // A frame that is not JSON must cost that frame, not the handler. An
      // uncaught throw here aborts onmessage and the view silently stops
      // updating while the socket stays open — indistinguishable from an idle
      // assistant.
      let data;
      try {
        data = JSON.parse(event.data);
      } catch {
        console.warn('[NotchView] dropped a frame that was not JSON');
        return;
      }

      // sys.hello is the first frame on every connection and carries the
      // CURRENT voice state inside its snapshot, not as a top-level `status`.
      // Without this the pill showed whatever it last heard — a notch opened
      // mid-login sat on a stale label until the next state change.
      if (data.ev === 'sys.hello') {
        const snap = (data.p && data.p.snapshot) || {};
        const vs = snap['voice.state'];
        data = vs && typeof vs.status === 'string' ? { status: vs.status } : { status: 'online' };
      }

      // Mirror the status lifecycle from the main App so the orb animates.
      if (data.status) {
        setStatus(data.status);

        // A login is starting or has just succeeded: put the full HUD on screen,
        // where the face scan and the boot sequence are actually drawn.
        if (['booting', 'waking', 'auth_face_scanning'].includes(data.status)) {
          window.jarvisAPI?.showHud?.();
        }

        const labels = {
          // "booting" is sent on ACCESS GRANTED and holds while the briefing is
          // being written, which is a model call — not the backend starting up.
          booting:       'PREPARING BRIEFING…',
          waking:        'WAKING',
          online:        'ONLINE',
          listening:     'LISTENING…',
          calibrating:   'CALIBRATING',
          processing_llm:'THINKING…',
          searching:     'SEARCHING…',
          executing:     'EXECUTING',
          speaking:      'SPEAKING',
          offline:       'STANDBY',
        };
        setStatusLabel(labels[data.status] || data.status.toUpperCase());
      }
    };

    socket.current.onerror = () => {
      setStatus('offline');
      setStatusLabel('OFFLINE');
    };

    socket.current.onclose = () => {
      setStatus('offline');
      setStatusLabel('DISCONNECTED');
    };

    return () => socket.current?.close();
  }, []);

  // Derive a glow colour class from status
  const glowClass =
    status === 'listening' || status === 'waking' ? 'notch--listening' :
    status === 'speaking' || status === 'executing' ? 'notch--speaking' :
    status === 'processing_llm' || status === 'searching' ? 'notch--thinking' :
    status === 'offline' ? 'notch--offline' :
    'notch--idle';

  return (
    <div className={`notch-root ${glowClass}`}>
      {/* Drag handle — the entire pill is draggable via -webkit-app-region */}
      <div className="notch-drag" />

      <div className="notch-orb">
        <Visualizer status={status} lite />
      </div>

      <div className="notch-info">
        <span className="notch-status-dot" aria-hidden />
        <span className="notch-label">
          <TypewriterText text={statusLabel} speed={20} />
        </span>
      </div>

      {/* Only inside the Electron shell: in a browser tab the full HUD is the page. */}
      {typeof window !== 'undefined' && window.jarvisAPI?.toggleHud && (
        <button
          type="button"
          className="notch-expand"
          title="Show or hide the full HUD"
          aria-label="Show or hide the full HUD"
          onClick={() => window.jarvisAPI.toggleHud()}
        >
          <svg viewBox="0 0 16 16" width="13" height="13" aria-hidden="true">
            <path d="M2 6V2h4M14 6V2h-4M2 10v4h4M14 10v4h-4" fill="none"
                  stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
          </svg>
        </button>
      )}
    </div>
  );
}
