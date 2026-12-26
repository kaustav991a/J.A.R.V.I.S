import React, { useEffect, useRef } from "react";
import gsap from "gsap";
import { useHudStore, subscribeLevels, getLevels } from "../hudStore";

const prefersReducedMotion = () =>
  typeof window !== "undefined" && window.matchMedia &&
  window.matchMedia("(prefers-reduced-motion: reduce)").matches;

// How the rings carry themselves in each state. `spin` is the rings' timeScale; `breath`
// swings the frame between its own scale/opacity and these, `seconds` each way.
const WORKING = { spin: 2.2, scale: 0.985, opacity: 0.8, breath: { scale: 1.012, opacity: 1, seconds: 0.55 } };
const POSES = {
  STANDBY: { spin: 0.6, scale: 1, opacity: 0.7 },                 // slow, meditative drift
  LISTENING: { spin: 1.6, scale: 0.97, opacity: 1 },              // drawn in, locked on
  FOLLOWUP_LISTENING: { spin: 0.35, scale: 1.02, opacity: 0.45 }, // steps back for the aperture
  THINKING: WORKING,
  EXECUTING: WORKING,
  SPEAKING: { spin: 1, scale: 1, opacity: 0.8, breath: { opacity: 1, seconds: 0.9 } },
  INTERRUPTED: { spin: 0.3, scale: 0.96, opacity: 0.5 },
  LOCKDOWN: { spin: 2.2, scale: 1, opacity: 1 },
};

const SPEECH_SWELL = 0.05;     // the most a loud syllable adds to the rings' scale
const SPEECH_SETTLE_S = 0.35;  // no level for this long, between two sentences: back to rest

/**
 * The rings around the orb. `state` is a name from voiceVisual.js; `paused` means nobody
 * can see them.
 */
const HudReticle = React.memo(function HudReticle({ state = "STANDBY", paused = false }) {
  const ring1Ref = useRef(null);
  const ring2Ref = useRef(null);
  const ring3Ref = useRef(null);
  const frameRef = useRef(null);
  const apertureRef = useRef(null);
  const firstHalfRef = useRef(null);
  const secondHalfRef = useRef(null);
  const spinRef = useRef([]);
  // The time limit on a follow-up, when the backend gives one: {endsAt, total} or null.
  const followup = useHudStore((s) => s.voice.followup);

  useEffect(() => {
    // GSAP infinite rotations — no "jump" because repeat: -1 is seamless.
    //
    // Review batch 12, 2026-08-16: these were fire-and-forget. `repeat: -1`
    // tweens never complete, so GSAP holds them on its global ticker — and a
    // reference to the DOM node — for the life of the page. Nothing killed them
    // on unmount, so every open/close of a view carrying the reticle left three
    // more immortal tweens animating detached elements. The ticker cost grows
    // for the whole session and the nodes can never be collected.
    const tweens = prefersReducedMotion() ? [] : [
      gsap.to(ring1Ref.current, {
        rotation: 360,
        duration: 10,
        repeat: -1,
        ease: "none",
      }),
      gsap.to(ring2Ref.current, {
        rotation: -360,
        duration: 15,
        repeat: -1,
        ease: "none",
      }),
      gsap.to(ring3Ref.current, {
        rotation: 360,
        duration: 25,
        repeat: -1,
        ease: "none",
      }),
    ];
    spinRef.current = tweens;
    return () => tweens.forEach((t) => t.kill());
  }, []);

  // Out of sight, everything stops; GSAP's ticker then goes to sleep by itself.
  useEffect(() => {
    spinRef.current.forEach((t) => t.paused(paused));
  }, [paused]);

  // Pose, pace and breathing. Each state starts from wherever the last one had got to.
  useEffect(() => {
    if (paused) return undefined;
    const frame = frameRef.current;
    const aperture = apertureRef.current;
    const pose = POSES[state] || POSES.STANDBY;
    const open = state === "FOLLOWUP_LISTENING";
    const iris = { opacity: open ? 1 : 0, scale: open ? 1 : 0.9, rotation: open ? 0 : -24 };

    if (prefersReducedMotion()) {
      gsap.set(frame, { scale: 1, opacity: pose.opacity });
      gsap.set(aperture, { ...iris, scale: 1, rotation: 0 });
      return undefined;
    }

    // Only the reticle uses GSAP. At rest it keeps the orb's 30 frames, not the display's.
    gsap.ticker.fps(state === "STANDBY" ? 30 : 60);

    const tweens = spinRef.current.map((spin) =>
      gsap.to(spin, { timeScale: pose.spin, duration: 0.9, ease: "power2.out" }));

    const breathe = gsap.timeline().to(frame, {
      scale: pose.scale, opacity: pose.opacity, duration: 0.6, ease: "expo.out",
    });
    if (pose.breath) {
      const { seconds, ...to } = pose.breath;
      breathe.to(frame, { ...to, duration: seconds, ease: "sine.inOut", yoyo: true, repeat: -1 });
    }
    tweens.push(breathe);

    const eye = gsap.timeline().to(aperture, { ...iris, duration: open ? 0.8 : 0.35, ease: "expo.out" });
    if (open) eye.to(aperture, { scale: 1.035, opacity: 0.7, duration: 1.9, ease: "sine.inOut", yoyo: true, repeat: -1 });
    tweens.push(eye);

    // While he speaks, the rings also swell with his voice, syllable by syllable.
    let unsubscribe;
    if (state === "SPEAKING") {
      const swell = ["scaleX", "scaleY"].map((p) => gsap.quickTo(frame, p, { duration: 0.16, ease: "power2.out" }));
      const to = (scale) => swell.forEach((set) => set(scale));
      const settle = gsap.delayedCall(SPEECH_SETTLE_S, () => to(1));
      let last = null;
      unsubscribe = subscribeLevels(() => {
        const { speech } = getLevels();
        if (!speech || speech === last) return;     // it was the microphone's
        last = speech;
        const rms = Number.isFinite(speech.rms) ? Math.max(0, speech.rms) : 0;
        to(1 + SPEECH_SWELL * (1 - Math.exp(-rms * 5)));
        settle.restart(true);
      });
      tweens.push(settle, ...swell.map((set) => set.tween));
    }

    return () => {
      unsubscribe?.();
      tweens.forEach((t) => t.kill());
    };
  }, [state, paused]);

  // The countdown is local: one number from the backend, then a clock of our own. Two
  // half rings turn out of their half of the circle, so nothing but `transform` moves.
  const counting = state === "FOLLOWUP_LISTENING" ? followup : null;
  useEffect(() => {
    if (!counting || paused || prefersReducedMotion()) return undefined;
    const total = counting.total / 1000;
    const arc = gsap.timeline({ defaults: { ease: "none", duration: total / 2 } })
      .fromTo(firstHalfRef.current, { rotation: 45 }, { rotation: 225 })
      .fromTo(secondHalfRef.current, { rotation: 45 }, { rotation: 225 });
    arc.time(Math.min(total, Math.max(0, total - (counting.endsAt - Date.now()) / 1000)));
    return () => arc.kill();
  }, [counting, paused]);

  return (
    <div className="hud-reticle" aria-hidden>
      <div className="hud-reticle__frame" ref={frameRef}>
        <div className="ring ring-1" ref={ring1Ref}></div>
        <div className="ring ring-2" ref={ring2Ref}></div>
        <div className="ring ring-3" ref={ring3Ref}></div>
      </div>
      <svg className="hud-reticle__aperture" ref={apertureRef} viewBox="0 0 304 304">
        <circle cx="152" cy="152" r="150" pathLength="60" strokeDasharray="7 3" strokeDashoffset="-1.5" />
      </svg>
      <div className={`hud-reticle__countdown ${counting ? "is-counting" : ""}`}>
        <span><i ref={firstHalfRef} /></span>
        <span><i ref={secondHalfRef} /></span>
      </div>
    </div>
  );
});

export default HudReticle;
