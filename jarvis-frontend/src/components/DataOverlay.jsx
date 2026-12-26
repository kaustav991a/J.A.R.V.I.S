import { memo, useEffect, useRef } from "react";
import { motion } from "framer-motion";
import { X } from "lucide-react";
import "./DataOverlay.scss";

const TICK_CHARS = 6;
const TICK_CHAR_W = 6.7; // one 11px monospace character, in viewBox units

/**
 * Inline-SVG chart for `render_chart` payloads — no external chart lib (CSP-safe).
 * points: [{ label, value }, ...]; type: 'bar' | 'line' | 'pie'.
 */
function HudChart({ type = "bar", points = [] }) {
  const data = (Array.isArray(points) ? points : [])
    .map((p) => ({ label: String(p?.label ?? ""), value: Number(p?.value) || 0 }))
    .slice(0, 24);
  if (!data.length) {
    return <p className="data-chart__empty">No data to plot.</p>;
  }
  const W = 380;
  const H = 220;
  const max = Math.max(...data.map((d) => d.value), 1);

  if (type === "pie") {
    const sum = (list) => list.reduce((s, d) => s + Math.max(d.value, 0), 0);
    const total = sum(data) || 1;
    const cx = 110, cy = 110, r = 90;
    const slices = data.map((d, i) => {
      const frac = Math.max(d.value, 0) / total;
      const before = sum(data.slice(0, i)) / total;
      const a0 = before * 2 * Math.PI - Math.PI / 2;
      const a1 = (before + frac) * 2 * Math.PI - Math.PI / 2;
      const large = frac > 0.5 ? 1 : 0;
      const x0 = cx + r * Math.cos(a0), y0 = cy + r * Math.sin(a0);
      const x1 = cx + r * Math.cos(a1), y1 = cy + r * Math.sin(a1);
      const hue = (i * 47) % 360;
      return (
        <path key={i} d={`M${cx},${cy} L${x0},${y0} A${r},${r} 0 ${large} 1 ${x1},${y1} Z`}
          fill={`hsl(${180 + hue / 3}, 80%, ${45 + (i % 4) * 8}%)`} stroke="#0b1220" strokeWidth="1.5" />
      );
    });
    return (
      <div className="data-chart">
        <svg viewBox="0 0 220 220" className="data-chart__svg data-chart__svg--pie">{slices}</svg>
        <ul className="data-chart__legend">
          {data.map((d, i) => (
            <li key={i} className="data-row">
              <span className="data-row__name">{d.label}</span>
              <span className="data-row__value">{d.value}</span>
            </li>
          ))}
        </ul>
      </div>
    );
  }

  if (type === "line") {
    const stepX = W / Math.max(data.length - 1, 1);
    const pts = data.map((d, i) => `${i * stepX},${H - (d.value / max) * (H - 30) - 10}`);
    return (
      <div className="data-chart">
        <svg viewBox={`0 0 ${W} ${H}`} className="data-chart__svg">
          <polyline className="data-chart__line" points={pts.join(" ")} />
          {data.map((d, i) => (
            <circle key={i} className="data-chart__point" cx={i * stepX} cy={H - (d.value / max) * (H - 30) - 10} r="3" />
          ))}
        </svg>
        <div className="data-chart__ends">
          <span>{data[0].label}</span><span>{data[data.length - 1].label}</span>
        </div>
      </div>
    );
  }

  // bar (default)
  const bw = W / data.length;
  // Readable labels are wider than a crowded bar: label every nth one then, rather
  // than print them over each other. Every bar still names itself on hover.
  const longest = Math.min(TICK_CHARS, Math.max(...data.map((d) => d.label.length)));
  const every = Math.max(1, Math.ceil((longest * TICK_CHAR_W + 4) / bw));
  return (
    <div className="data-chart">
      <svg viewBox={`0 0 ${W} ${H}`} className="data-chart__svg">
        {data.map((d, i) => {
          const h = (d.value / max) * (H - 34);
          return (
            <g key={i}>
              <title>{`${d.label}: ${d.value}`}</title>
              <rect className="data-chart__bar" x={i * bw + bw * 0.15} y={H - h - 18}
                width={bw * 0.7} height={h} rx="2" />
              {i % every === 0 && (
                <text className="data-chart__tick" x={i * bw + bw / 2} y={H - 4}>
                  {d.label.slice(0, TICK_CHARS)}
                </text>
              )}
            </g>
          );
        })}
      </svg>
    </div>
  );
}

/**
 * Iron Man–style HUD panel for structured backend payloads:
 * { ui_action: 'render_file_list' | 'render_process_list', data: [...] }
 *
 * @param {{ ui_action: string, data: unknown[] } | null} data
 * @param {() => void} onClose
 */
function DataOverlay({ data, onClose }) {
  const closeRef = useRef(null);
  const isOpen = !!(data && data.ui_action);

  // Escape closes + focus management: move focus into the dialog on open and
  // restore it to the previously-focused element on close (keyboard a11y).
  useEffect(() => {
    if (!isOpen) return;
    const prevFocus = document.activeElement;
    closeRef.current?.focus();
    const onKey = (e) => {
      if (e.key === "Escape") {
        e.stopPropagation();
        onClose?.();
      }
    };
    // Capture phase so this fires before any inner element can stopPropagation.
    window.addEventListener("keydown", onKey, true);
    return () => {
      window.removeEventListener("keydown", onKey, true);
      if (prevFocus && typeof prevFocus.focus === "function") prevFocus.focus();
    };
  }, [isOpen, onClose]);

  if (!isOpen) return null;

  const rows = Array.isArray(data.data) ? data.data : [];

  const isChart = data.ui_action === "render_chart";

  const title =
    data.ui_action === "render_file_list"
      ? "FILE MANIFEST"
      : data.ui_action === "render_process_list"
        ? "PROCESS MATRIX"
        : isChart
          ? String(data.title || "DATA VISUAL").toUpperCase()
          : "DATA FEED";

  const subtitle =
    data.ui_action === "render_file_list"
      ? "ARCHIVE INDEX // LOCAL VOLUME"
      : data.ui_action === "render_process_list"
        ? "RUNTIME SIGNATURE // MEMORY FOOTPRINT"
        : isChart
          ? `VISUAL ANALYSIS // ${String(data.chart_type || "bar").toUpperCase()}`
          : `${data.ui_action.toUpperCase().replace(/_/g, " ")}`;

  return (
    <motion.div
      className="data-overlay"
      role="presentation"
      initial={{ opacity: 0 }}
      animate={{ opacity: 1 }}
      exit={{ opacity: 0 }}
      transition={{ duration: 0.22 }}
      onClick={onClose}
    >
      <motion.aside
        role="dialog"
        aria-modal="true"
        aria-labelledby="data-overlay-title"
        className="data-overlay__panel"
        initial={{ x: "100%" }}
        animate={{ x: 0 }}
        exit={{ x: "100%" }}
        transition={{ type: "spring", damping: 30, stiffness: 320 }}
        onClick={(e) => e.stopPropagation()}
      >
        <header className="data-overlay__header">
          <div>
            <p className="data-overlay__subtitle">{subtitle}</p>
            <h2 id="data-overlay-title" className="data-overlay__title">{title}</h2>
            <p className="data-overlay__count">
              {rows.length} record{rows.length === 1 ? "" : "s"}
            </p>
          </div>
          <button
            ref={closeRef}
            type="button"
            onClick={onClose}
            className="data-overlay__close"
            aria-label="Dismiss data overlay (Escape)"
          >
            <X strokeWidth={2.25} />
          </button>
        </header>

        <div className="data-overlay__body">
          {isChart && <HudChart type={data.chart_type} points={rows} />}
          {!isChart && (
          <ul className="data-overlay__list">
            {data.ui_action === "render_file_list" &&
              rows.map((item, index) => (
                <li
                  key={item?.name ? `${item.name}-${index}` : `file-${index}`}
                  className="data-row"
                >
                  <span className="data-row__name" title={String(item?.name ?? "")}>
                    {String(item?.name ?? "—")}
                  </span>
                  <span className="data-row__value">{String(item?.size ?? "—")}</span>
                </li>
              ))}

            {data.ui_action === "render_process_list" &&
              rows.map((item, index) => (
                <li
                  key={
                    item?.process_name
                      ? `${item.process_name}-${index}`
                      : `proc-${index}`
                  }
                  className="data-row"
                >
                  <span className="data-row__name" title={String(item?.process_name ?? "")}>
                    {String(item?.process_name ?? "—")}
                  </span>
                  <span className="data-row__value">{String(item?.memory ?? "—")}</span>
                </li>
              ))}

            {data.ui_action !== "render_file_list" &&
              data.ui_action !== "render_process_list" &&
              rows.map((item, index) => (
                <li key={`raw-${index}`} className="data-row data-row--raw">
                  {typeof item === "object" && item !== null
                    ? JSON.stringify(item)
                    : String(item)}
                </li>
              ))}
          </ul>
          )}
        </div>

        <footer className="data-overlay__footer">J.A.R.V.I.S. // SECURE CHANNEL</footer>
      </motion.aside>
    </motion.div>
  );
}

export default memo(DataOverlay);
