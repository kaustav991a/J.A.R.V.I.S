import React from "react";
import { useHudStore } from "../hudStore";
import "./UplinkOverlay.scss";

// What he is doing right now, in one line below the core. Every word here comes from
// the backend: the `status` of the turn, or the last agent.step of it. AgentTrace keeps
// the history; this shows only the newest step, and nothing once the turn is over.

const STATUS_LABEL = {
  processing_llm: "ANALYZING REQUEST...",
  executing: "EXECUTING...",
  searching: "SEARCHING...",
};

// `detail` is only for events whose ready-made `message` says nothing: the narrator
// (agent_runner.make_narrator) sends the bare event name for the last two.
// `over` = nothing is running any more, so the pulse stops.
const STEPS = {
  model_turn: { label: "THINKING", tone: "work", detail: (d) => (d.step ? `step ${d.step}` : "") },
  tool_start: { label: "TOOL", tone: "work" },
  tool_ok: { label: "RESULT", tone: "ok" },
  tool_error: { label: "TOOL FAILED", tone: "bad" },
  answer: { label: "ANSWER READY", tone: "ok", detail: () => "", over: true },
  denied: { label: "REFUSED", tone: "bad" },
  repair: { label: "CORRECTING", tone: "work" },
  compacted: { label: "TRIMMING CONTEXT", tone: "work" },
  cap: { label: "STOPPED", tone: "bad", over: true },
  provider_failed: { label: "MODEL UNREACHABLE", tone: "bad", over: true },
  parked: { label: "WAITING ON YOUR PHONE", tone: "ask", over: true },
  tool_search: { label: "FINDING A TOOL", tone: "work", detail: (d) => d.query || "" },
  skill_loaded: { label: "SKILL LOADED", tone: "ok", detail: (d) => d.name || "" },
};

function describe(step) {
  const event = String(step.event || "");
  const helper = event.startsWith("sub:");   // a sub-agent, inside one step of the run
  const kind = helper ? event.slice(4) : event;
  const style = STEPS[kind];
  if (!style) return { label: "WORKING", tone: "work", detail: step.message || "" };
  if (!style.detail) return { ...style, detail: step.message || "" };
  const detail = String(style.detail(step.detail || {}));
  if (!helper) return { ...style, detail };
  // a helper's answer is a result for him, not the answer
  if (kind === "answer") return { label: "HELPER DONE", tone: "ok", detail: "" };
  return { ...style, detail: `Helper: ${detail}` };
}

export default function UplinkOverlay({ status }) {
  const step = useHudStore((s) => s.agent.live);
  const asking = useHudStore((s) => s.agent.confirm !== null);

  if (!STATUS_LABEL[status]) return null;

  let line = { label: STATUS_LABEL[status], tone: "work", detail: "" };
  if (asking) line = { label: "AWAITING YOUR APPROVAL", tone: "ask", detail: "", over: true };
  else if (step) line = describe(step);

  return (
    <div className={`uplink-ribbon is-${line.tone}`} role="status">
      <span className="uplink-ribbon__label">{line.label}</span>
      {line.detail && <span className="uplink-ribbon__detail">{line.detail}</span>}
      {!line.over && <i className="uplink-ribbon__pulse" aria-hidden />}
    </div>
  );
}
