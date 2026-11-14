import React from "react";
import { useHudStore } from "../hudStore";
import "./TelemetryGauges.scss";

// WP-4.3: live system gauges from `sys.telemetry` plus a daemon strip.
// Honesty rule: a field the telemetry does not carry renders "—", never a
// made-up number; before the first frame the panel says "NO TELEMETRY".

const num = (v) => (typeof v === "number" && Number.isFinite(v) ? v : null);
const pct = (v) => { const n = num(v); return n === null ? null : Math.min(100, Math.max(0, n)); };

const TIER_NAMES = ["OFF", "IDLE", "WATCH", "ACTIVE"];
const tierName = (t) => (typeof t === "number" ? TIER_NAMES[t] ?? `T${t}` : t ? String(t).toUpperCase() : "—");

function fmtRate(kbps) {
  const n = num(kbps);
  if (n === null) return "—";
  if (n >= 1024) return `${(n / 1024).toFixed(1)} MB/s`;
  return `${n.toFixed(n >= 100 ? 0 : 1)} KB/s`;
}
const fmtPct = (v) => (pct(v) === null ? "—" : `${Math.round(pct(v))}%`);
const fmtMs = (v) => (num(v) === null ? "—" : `${v.toFixed(v >= 100 ? 0 : 1)} ms`);
const fmtFps = (v) => (num(v) === null ? "—" : v.toFixed(1));

function loadTone(v) {
  const n = pct(v);
  if (n === null) return "na";
  if (n >= 90) return "crit";
  if (n >= 75) return "warn";
  return "ok";
}

const R = 15.9155; // circumference 100, so dash lengths read as percentages

function Ring({ label, value, detail }) {
  const n = pct(value);
  return (
    <div className={`tgauge tgauge--${loadTone(value)}`} data-gauge={label.toLowerCase()}>
      <svg viewBox="0 0 36 36" className="tgauge__ring" aria-hidden>
        <circle className="tgauge__track" cx="18" cy="18" r={R} />
        {n !== null && (
          <circle
            className="tgauge__arc" cx="18" cy="18" r={R}
            strokeDasharray={`${n} ${100 - n}`} transform="rotate(-90 18 18)"
          />
        )}
      </svg>
      <span className="tgauge__value">{fmtPct(value)}</span>
      <span className="tgauge__label">{label}</span>
      {detail && <span className="tgauge__detail">{detail}</span>}
    </div>
  );
}

/** CPU: one arc segment per core when per-core data exists, else a single ring. */
function CpuRing({ total, cores }) {
  const list = Array.isArray(cores) ? cores.map(pct).filter((c) => c !== null) : [];
  if (list.length < 2) return <Ring label="CPU" value={total} />;
  const seg = 100 / list.length;
  const gap = Math.min(1.2, seg * 0.2);
  return (
    <div className={`tgauge tgauge--${loadTone(total)}`} data-gauge="cpu" data-cores={list.length}>
      <svg viewBox="0 0 36 36" className="tgauge__ring" aria-hidden>
        <circle className="tgauge__track" cx="18" cy="18" r={R} />
        {list.map((c, i) => (
          <circle
            key={i}
            className={`tgauge__core tgauge__core--${loadTone(c)}`}
            cx="18" cy="18" r={R}
            strokeDasharray={`${seg - gap} ${100 - seg + gap}`}
            transform={`rotate(${-90 + i * (360 / list.length)} 18 18)`}
            style={{ opacity: 0.3 + 0.7 * (c / 100) }}
          />
        ))}
      </svg>
      <span className="tgauge__value">{fmtPct(total)}</span>
      <span className="tgauge__label">CPU</span>
      <span className="tgauge__detail">{list.length} cores</span>
    </div>
  );
}

function mergeDaemons(fromTelemetry, fromEvents) {
  const out = {};
  if (fromEvents && typeof fromEvents === "object") {
    for (const [k, v] of Object.entries(fromEvents)) if (v && typeof v === "object") out[k] = v;
  }
  if (fromTelemetry && typeof fromTelemetry === "object") {
    for (const [k, v] of Object.entries(fromTelemetry)) {
      if (v && typeof v === "object") out[k] = { ...out[k], ...v };
    }
  }
  return Object.entries(out).map(([key, d]) => ({ ...d, name: d.name || key }));
}

export default function TelemetryGauges() {
  const t = useHudStore((s) => s.telemetry);
  const daemonEvents = useHudStore((s) => s.daemons);

  if (!t) {
    return (
      <aside className="telemetry-gauges telemetry-gauges--empty" aria-label="System telemetry">
        <span className="telemetry-gauges__none">NO TELEMETRY</span>
      </aside>
    );
  }

  const daemons = mergeDaemons(t.daemons, daemonEvents);
  const ram = num(t.ram_used_gb) !== null && num(t.ram_total_gb) !== null && t.ram_total_gb > 0
    ? `${t.ram_used_gb.toFixed(1)}/${t.ram_total_gb.toFixed(1)} GB` : null;
  const disk = num(t.disk_free_gb) !== null ? `${t.disk_free_gb.toFixed(0)} GB free` : null;
  const lagTone = num(t.loop_lag_ms) === null ? "na" : t.loop_lag_ms > 250 ? "crit" : t.loop_lag_ms > 100 ? "warn" : "ok";

  return (
    <aside className="telemetry-gauges" aria-label="System telemetry" data-status={t.status || ""}>
      <div className="telemetry-gauges__rings">
        <CpuRing total={t.cpu_percent} cores={t.cpu_per_core} />
        <Ring label="RAM" value={t.ram_percent} detail={ram} />
        <Ring label="DISK" value={t.disk_percent} detail={disk} />
      </div>
      <dl className="telemetry-gauges__row">
        <div><dt>NET ↑</dt><dd>{fmtRate(t.net_up_kbps)}</dd></div>
        <div><dt>NET ↓</dt><dd>{fmtRate(t.net_down_kbps)}</dd></div>
        <div className={`is-${lagTone}`}><dt>LOOP LAG</dt><dd>{fmtMs(t.loop_lag_ms)}</dd></div>
      </dl>
      {daemons.length > 0 && (
        <ul className="telemetry-gauges__daemons" aria-label="Daemons">
          {daemons.map((d) => {
            const throttle = num(d.throttle);
            return (
              <li key={d.name} className={`daemon is-${d.state || "unknown"}`} title={d.error || ""}>
                <i className="daemon__dot" aria-hidden />
                <span className="daemon__name">{d.name}</span>
                <span className="daemon__tier">{tierName(d.tier)}</span>
                <span className="daemon__fps">
                  {fmtFps(d.fps_actual)}/{fmtFps(d.fps_target)} fps
                </span>
                {throttle !== null && throttle < 1 && (
                  <span className="daemon__throttle">{`×${throttle.toFixed(2)}`}</span>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </aside>
  );
}
