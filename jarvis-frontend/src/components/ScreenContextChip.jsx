import React from "react";
import { AppWindow } from "lucide-react";
import { useHudStore } from "../hudStore";
import "./ScreenContextChip.scss";

// The process name is not always what he calls the program. Everything else is its .exe
// name in capitals.
const NAMES = new Map(Object.entries({
  code: "VS CODE", "code - insiders": "VS CODE", cursor: "CURSOR", devenv: "VISUAL STUDIO",
  msedge: "EDGE", winword: "WORD", powerpnt: "POWERPOINT", olk: "OUTLOOK", "ms-teams": "TEAMS",
  windowsterminal: "TERMINAL", wt: "TERMINAL", cmd: "TERMINAL", conhost: "TERMINAL", powershell: "POWERSHELL", pwsh: "POWERSHELL",
  taskmgr: "TASK MANAGER", applicationframehost: "WINDOWS APP", systemsettings: "SETTINGS",
  "notepad++": "NOTEPAD++", idea64: "INTELLIJ", pycharm64: "PYCHARM", studio64: "ANDROID STUDIO",
  photoshop: "PHOTOSHOP", acrord32: "ACROBAT", "j.a.r.v.i.s. hud": "J.A.R.V.I.S.",
}));

/** "C:\\...\\Code.exe" to "VS CODE". Empty when there is no name in it. */
function appName(exe) {
  const file = String(exe || "").split(/[\\/]/).pop().trim().replace(/\.exe$/i, "");
  return NAMES.get(file.toLowerCase()) || file.replace(/[_-]+/g, " ").trim().toUpperCase();
}

/**
 * Which program he is looking at, from `screen.context`. The program only: a window title
 * can hold a name, a subject line or a balance. A private window (`excluded`) is not named
 * and not hinted at, and the chip goes at once, without fading out over the old name.
 */
export default function ScreenContextChip() {
  const name = useHudStore((s) => (s.absenceLock || !s.screen || s.screen.excluded ? "" : appName(s.screen.exe)));
  if (!name) return null;
  return (
    <div className="screen-chip" role="img" aria-label={`Active program: ${name}`}>
      <AppWindow size={14} strokeWidth={1.8} aria-hidden />
      <span className="screen-chip__name" key={name}>{name}</span>
    </div>
  );
}
