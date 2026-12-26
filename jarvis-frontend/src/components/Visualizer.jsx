import React, { useEffect, useRef, memo } from "react";
import * as THREE from "three";
import { EffectComposer } from "three/examples/jsm/postprocessing/EffectComposer.js";
import { RenderPass } from "three/examples/jsm/postprocessing/RenderPass.js";
import { UnrealBloomPass } from "three/examples/jsm/postprocessing/UnrealBloomPass.js";
import { OutputPass } from "three/examples/jsm/postprocessing/OutputPass.js";
import { useHudStore, subscribeLevels, getLevels } from "../hudStore";
import { visualState } from "../voiceVisual";

// WP-4.3: the visualiser no longer opens the browser microphone. The backend
// owns the mic and publishes `voice.level` (LISTENING) and `speech.level`
// (SPEAKING); both arrive through the hud store's high-rate level slice, which
// never re-renders React.
const LEVEL_STALE_MS = 400;     // a level frame older than this reads as silence

// CSS pixels, both ways. The orb is the same size in both; the full one has air around it
// for the ring and for the glow to fade out in, or the glow ends in a square edge.
const SIZE = 380;
const LITE_SIZE = 300;
const CAMERA_Z = 2.4;
const MAX_PIXEL_RATIO = 1.5;    // the 8 GB card is shared with the local models
const BANDS = 8;                // modules/audio_hub.py N_BANDS
const RING_PARTICLES = 1600;

// Bloom is a halo around the crisp core, not a second light source. Only what is
// brighter than the threshold (linear, before tone mapping) glows at all.
// `mips`: how much each blur adds, narrow to wide. The two widest would light the whole
// canvas on one this small.
const BLOOM = { strength: 0.2, radius: 0, threshold: 0.25, mips: [1, 0.8, 0.06, 0, 0] };

// Minimum gap between rendered frames. A gap only ever ends on a display refresh,
// so each is set 2ms short of the refresh it aims for. Asking for 28 fps outright
// (35.7ms) would miss the second refresh of a 60 Hz screen and land on 20 fps.
const ACTIVE_FRAME_MS = 1000 / 60 - 2;
const IDLE_FRAME_MS = 1000 / 30 - 2;    // 30 fps at 60 Hz, 29 at 144 Hz

// A cut-off collapses the orb for this long. The backend goes on to LISTENING at once,
// and he is being spoken to: the orb has to be back before the sentence is.
const COLLAPSE_MS = 450;

// What each state looks like. `tint` is a colour token, `ring` the resting light of the
// particle ring, `drift` how fast its particles travel round (radians a second).
const LOOKS = {
  idle: { tint: "cyan", timeScale: 0.6, brightness: 1.1, scale: 0.18, rotationSpeedY: 0.004, ring: 0.34, drift: 0.05 },
  listening: { tint: "ice", timeScale: 0.9, brightness: 1.2, scale: 0.18, rotationSpeedY: 0.006, ring: 0.6, drift: 0.1 },
  followup: { tint: "ice", timeScale: 0.5, brightness: 1.0, scale: 0.18, rotationSpeedY: 0.003, ring: 0.42, drift: 0.04 },
  thinking: { tint: "amber", timeScale: 2.5, brightness: 1.3, scale: 0.25, rotationSpeedY: 0.03, ring: 0.5, drift: 0.45 },
  // working: tight and fast; pulses on a clock, not on audio
  executing: { tint: "amber", timeScale: 2.0, brightness: 1.35, scale: 0.2, rotationSpeedY: 0.02, ring: 0.6, drift: 0.7 },
  speaking: { tint: "cyan", timeScale: 1.5, brightness: 1.25, scale: 0.2, rotationSpeedY: 0.01, ring: 0.5, drift: 0.14 },
  // sharp collapse: dim, slow, amber
  interrupted: { tint: "amber", timeScale: 0.3, brightness: 0.4, scale: 0.1, rotationSpeedY: 0.001, ring: 0.12, drift: 0.02 },
  lockdown: { tint: "crimson", timeScale: 1.2, brightness: 1.3, scale: 0.2, rotationSpeedY: 0.008, ring: 0.6, drift: 0.2 },
  // before he is up, and after the link is gone: said by the legacy status only
  booting: { tint: "cyan", timeScale: 0.3, brightness: 0.5, scale: 0.12, rotationSpeedY: 0.002, ring: 0.12, drift: 0.02 },
  uplinking: { tint: "cyan", timeScale: 0.8, brightness: 0.9, scale: 0.16, rotationSpeedY: 0.008, ring: 0.3, drift: 0.2 },
  sync: { tint: "cyan", timeScale: 1.5, brightness: 1.5, scale: 0.22, rotationSpeedY: 0.015, ring: 0.5, drift: 0.4 },
  offline: { tint: "cyan", timeScale: 0.05, brightness: 0.1, scale: 0.08, rotationSpeedY: 0.0005, ring: 0.05, drift: 0.01 },
};

const MODE_FOR = {
  LISTENING: "listening", FOLLOWUP_LISTENING: "followup", THINKING: "thinking", EXECUTING: "executing",
  SPEAKING: "speaking", INTERRUPTED: "interrupted", LOCKDOWN: "lockdown",
};
const MODE_FOR_STATUS = {
  booting: "booting", uplinking: "uplinking", uplink_established: "sync", sync: "sync", offline: "offline",
};

// The plasma has a second, deeper colour under its bright one. These are shades of the
// tokens, not tokens: nothing outside the orb uses them.
const UNDERGLOW = { cyan: "#0084ff", ice: "#1a5cff", amber: "#b45309", crimson: "#8a0f3c" };

/** The colour tokens as THREE colours, read once from styles/_tokens.scss's properties. */
function readPalette(convert) {
  const css = getComputedStyle(document.documentElement);
  const palette = {};
  for (const tint of Object.keys(UNDERGLOW)) {
    const bright = new THREE.Color(css.getPropertyValue(`--jarvis-${tint}`).trim() || "#00ffcc");
    palette[tint] = { bright: convert(bright), under: convert(new THREE.Color(UNDERGLOW[tint])) };
  }
  return palette;
}

const prefersReducedMotion = () =>
  typeof window !== "undefined" &&
  typeof window.matchMedia === "function" &&
  window.matchMedia("(prefers-reduced-motion: reduce)").matches;

/** Frame-rate independent lerp factor: `k30` is the old per-frame factor at 30 fps. */
const dtFactor = (k30, dt) => 1 - Math.pow(1 - k30, Math.max(dt, 0) * 30);

/**
 * Read a level payload into `out`, one 0..1 value per band, and return its overall
 * amplitude. `speech.level` carries no bands today: every band then follows rms, and the
 * ring swells evenly. Speech is quiet and falls off towards the high bands, so the curve
 * is steep at the bottom and steeper for each band up. Allocates nothing.
 */
function readBands(out, p) {
  const rms = p && Number.isFinite(p.rms) ? Math.max(0, p.rms) : 0;
  const bands = p && Array.isArray(p.bands) && p.bands.length ? p.bands : null;
  let sum = 0;
  for (let i = 0; i < BANDS; i++) {
    const heard = bands ? bands[Math.floor((i * bands.length) / BANDS)] : rms;
    const v = Number.isFinite(heard) ? Math.max(0, heard) : 0;
    sum += v;
    out[i] = 1 - Math.exp(-v * (bands ? 4 + i * 1.4 : 5));
  }
  return Math.min(1, bands ? 0.6 * rms + 0.4 * (sum / BANDS) : rms);
}

/**
 * The band ring: every particle in one draw call, placed by the vertex shader. `position`
 * holds what a particle is, not where: x its angle, y its lane (0 = the inner rim), z a
 * random number. The bands run from the bottom of the ring up both sides to the top, so
 * there is no seam where the highest band meets the lowest.
 */
function createBandRing(pixelRatio) {
  const seeds = new Float32Array(RING_PARTICLES * 3);
  for (let i = 0; i < RING_PARTICLES; i++) {
    seeds[i * 3] = (i / RING_PARTICLES) * Math.PI * 2;
    seeds[i * 3 + 1] = Math.pow(Math.random(), 2.4);   // most of them on the rim
    seeds[i * 3 + 2] = Math.random();
  }
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", new THREE.BufferAttribute(seeds, 3));
  const material = new THREE.ShaderMaterial({
    uniforms: {
      uTime: { value: 0 },
      uDrift: { value: 0 },
      uBands: { value: new Float32Array(BANDS) },
      uColor: { value: new THREE.Color() },
      uLight: { value: 0 },
      uPixelRatio: { value: pixelRatio },
    },
    vertexShader: `
            uniform float uTime;
            uniform float uDrift;
            uniform float uBands[${BANDS}];
            uniform float uLight;
            uniform float uPixelRatio;
            varying float vAlpha;
            const float TAU = 6.283185307;
            void main() {
                float lane = position.y;
                float rnd = position.z;
                float a = mod(position.x + uDrift * (0.6 + 0.8 * rnd), TAU);

                float at = (1.0 - abs(a / (0.5 * TAU) - 1.0)) * ${(BANDS - 1).toFixed(1)};
                int lo = int(min(floor(at), ${(BANDS - 2).toFixed(1)}));
                float level = mix(uBands[lo], uBands[lo + 1], smoothstep(0.0, 1.0, at - float(lo)));

                float shimmer = 0.012 * sin(a * 9.0 + uTime * 1.3 + rnd * TAU);
                float r = 1.22 + lane * 0.12 + shimmer + level * (0.05 + 0.3 * lane);
                vec4 mvPosition = modelViewMatrix *
                    vec4(sin(a) * r, -cos(a) * r, (rnd - 0.5) * 0.14, 1.0);
                gl_Position = projectionMatrix * mvPosition;
                gl_PointSize = uPixelRatio * (1.5 + 1.3 * rnd + 1.4 * level);
                float twinkle = 0.75 + 0.25 * sin(uTime * 1.7 + rnd * 40.0);
                vAlpha = min(1.0, uLight * twinkle * (1.0 - 0.45 * lane) + 0.55 * level);
            }
        `,
    fragmentShader: `
            uniform vec3 uColor;
            varying float vAlpha;
            void main() {
                float d = length(gl_PointCoord - vec2(0.5));
                float disc = 1.0 - smoothstep(0.2, 0.5, d);
                if (disc <= 0.0) discard;
                gl_FragColor = vec4(uColor, disc * vAlpha);
            }
        `,
    transparent: true,
    blending: THREE.AdditiveBlending,
    depthWrite: false,
  });
  const points = new THREE.Points(geometry, material);
  points.frustumCulled = false;   // `position` is not a place, so three cannot judge
  return { points, geometry, material, uniforms: material.uniforms };
}

/** Scene, half-size bloom, then tone mapping and sRGB. Returns {render, dispose}. */
function createGlow(renderer, scene, camera) {
  const size = renderer.getDrawingBufferSize(new THREE.Vector2());
  // The pass chain bypasses the canvas's own anti-aliasing, so its target has it instead.
  const target = new THREE.WebGLRenderTarget(size.x, size.y, {
    type: THREE.HalfFloatType, samples: 4, depthBuffer: false,
  });
  const composer = new EffectComposer(renderer, target);
  const scenePass = new RenderPass(scene, camera);
  const halfW = Math.floor(size.x / 2);
  const halfH = Math.floor(size.y / 2);
  const bloom = new UnrealBloomPass(
    new THREE.Vector2(halfW, halfH), BLOOM.strength, BLOOM.radius, BLOOM.threshold);
  bloom.compositeMaterial.uniforms.bloomFactors.value = BLOOM.mips;
  const output = new OutputPass();
  composer.addPass(scenePass);
  composer.addPass(bloom);
  composer.addPass(output);
  bloom.setSize(halfW, halfH);    // addPass() has just put it back to full size
  return {
    render: (dt) => composer.render(dt),
    dispose() {
      scenePass.dispose();
      bloom.dispose();
      bloom.materialHighPassFilter.dispose();   // three 0.184 leaves this one behind
      output.dispose();
      composer.dispose();                       // its two targets and its copy pass
    },
  };
}

/**
 * `paused`: the orb is covered or off screen, so draw nothing until it is not.
 * `lite`: the bare orb, without the ring and the bloom. The notch window draws it 10px wide.
 */
function Visualizer({ status, paused = false, lite = false }) {
  const mountRef = useRef(null);
  // The bus says what he is doing; the legacy `status` prop covers a typed command and
  // a bus that has said nothing (the notch window has none).
  const voiceState = useHudStore((s) => s.voice.state);
  const wasCutOff = useHudStore((s) => s.voice.interrupted);
  const visual = visualState(voiceState, status);
  const mode = MODE_FOR[visual] || MODE_FOR_STATUS[status] || "idle";
  // STANDBY, and a status at rest. Booting has no bus state and is not rest.
  const atRest = mode === "idle" || mode === "offline";

  const modeRef = useRef("idle");
  const frameMsRef = useRef(ACTIVE_FRAME_MS);
  const pausedRef = useRef(paused);
  const syncRef = useRef(null);
  const cutOffAtRef = useRef(-Infinity);

  useEffect(() => {
    modeRef.current = mode;
    frameMsRef.current = atRest ? IDLE_FRAME_MS : ACTIVE_FRAME_MS;
    syncRef.current?.();
  }, [mode, atRest]);

  useEffect(() => {
    if (wasCutOff) cutOffAtRef.current = performance.now();
  }, [wasCutOff]);

  useEffect(() => {
    pausedRef.current = paused;
    syncRef.current?.();
  }, [paused]);

  useEffect(() => {
    const scene = new THREE.Scene();
    const size = lite ? LITE_SIZE : SIZE;
    // 75 degrees over 300px; a larger canvas sees further round, at the same scale.
    const halfView = Math.tan(THREE.MathUtils.degToRad(75 / 2)) * (size / LITE_SIZE);
    const camera = new THREE.PerspectiveCamera(2 * THREE.MathUtils.radToDeg(Math.atan(halfView)), 1, 0.1, 100);
    camera.position.z = CAMERA_Z;

    const renderer = new THREE.WebGLRenderer({
      canvas: mountRef.current,
      antialias: lite,   // the glow chain brings its own
      alpha: true,
    });
    const pixelRatio = Math.min(window.devicePixelRatio || 1, MAX_PIXEL_RATIO);
    renderer.setPixelRatio(pixelRatio);
    renderer.setSize(size, size);
    // Neutral, because the colour is the message here. ACES bleaches a bright cyan or amber
    // towards white, and the louder he spoke the less it was his colour.
    renderer.toneMapping = THREE.NeutralToneMapping;
    renderer.toneMappingExposure = 0.9;

    const mainGroup = new THREE.Group();
    scene.add(mainGroup);

    // --- GLSL NOISE FUNCTIONS ---
    const noiseFunctions = `
        vec3 mod289(vec3 x) { return x - floor(x * (1.0 / 289.0)) * 289.0; }
        vec4 mod289(vec4 x) { return x - floor(x * (1.0 / 289.0)) * 289.0; }
        vec4 permute(vec4 x) { return mod289(((x*34.0)+1.0)*x); }
        vec4 taylorInvSqrt(vec4 r) { return 1.79284291400159 - 0.85373472095314 * r; }

        float snoise(vec3 v) {
            const vec2  C = vec2(1.0/6.0, 1.0/3.0) ;
            const vec4  D = vec4(0.0, 0.5, 1.0, 2.0);
            vec3 i  = floor(v + dot(v, C.yyy) );
            vec3 x0 = v - i + dot(i, C.xxx) ;
            vec3 g = step(x0.yzx, x0.xyz);
            vec3 l = 1.0 - g;
            vec3 i1 = min( g.xyz, l.zxy );
            vec3 i2 = max( g.xyz, l.zxy );
            vec3 x1 = x0 - i1 + C.xxx;
            vec3 x2 = x0 - i2 + C.yyy;
            vec3 x3 = x0 - D.yyy;
            i = mod289(i);
            vec4 p = permute( permute( permute(
                        i.z + vec4(0.0, i1.z, i2.z, 1.0 ))
                    + i.y + vec4(0.0, i1.y, i2.y, 1.0 ))
                    + i.x + vec4(0.0, i1.x, i2.x, 1.0 ));
            float n_ = 0.142857142857;
            vec3  ns = n_ * D.wyz - D.xzx;
            vec4 j = p - 49.0 * floor(p * ns.z * ns.z);
            vec4 x_ = floor(j * ns.z);
            vec4 y_ = floor(j - 7.0 * x_ );
            vec4 x = x_ *ns.x + ns.yyyy;
            vec4 y = y_ *ns.x + ns.yyyy;
            vec4 h = 1.0 - abs(x) - abs(y);
            vec4 b0 = vec4( x.xy, y.xy );
            vec4 b1 = vec4( x.zw, y.zw );
            vec4 s0 = floor(b0)*2.0 + 1.0;
            vec4 s1 = floor(b1)*2.0 + 1.0;
            vec4 sh = -step(h, vec4(0.0));
            vec4 a0 = b0.xzyw + s0.xzyw*sh.xxyy ;
            vec4 a1 = b1.xzyw + s1.xzyw*sh.zzww ;
            vec3 p0 = vec3(a0.xy,h.x);
            vec3 p1 = vec3(a0.zw,h.y);
            vec3 p2 = vec3(a1.xy,h.z);
            vec3 p3 = vec3(a1.zw,h.w);
            vec4 norm = taylorInvSqrt(vec4(dot(p0,p0), dot(p1,p1), dot(p2, p2), dot(p3,p3)));
            p0 *= norm.x; p1 *= norm.y; p2 *= norm.z; p3 *= norm.w;
            vec4 m = max(0.6 - vec4(dot(x0,x0), dot(x1,x1), dot(x2,x2), dot(x3,x3)), 0.0);
            m = m * m;
            return 42.0 * dot( m*m, vec4( dot(p0,x0), dot(p1,x1), dot(p2,x2), dot(p3,x3) ) );
        }

        float fbm(vec3 p) {
            float total = 0.0;
            float amplitude = 0.5;
            float frequency = 1.0;
            for (int i = 0; i < 3; i++) { 
                total += snoise(p * frequency) * amplitude;
                amplitude *= 0.5;
                frequency *= 2.0;
            }
            return total;
        }
    `;

    const pointLight = new THREE.PointLight(0x00ffcc, 2.0, 10);
    mainGroup.add(pointLight);

    // Fine enough that a loud syllable ripples the surface instead of creasing it.
    const [across, down] = lite ? [32, 32] : [64, 48];
    const shellGeo = new THREE.SphereGeometry(1.0, across, down);
    const shellMat = new THREE.ShaderMaterial({
      vertexShader: `
            uniform float uSpike;
            uniform float uTime;
            varying vec3 vNormal;
            varying vec3 vViewPosition;
            ${noiseFunctions}
            void main() {
                vNormal = normalize(normalMatrix * normal);
                float noiseVal = fbm(position * 8.0 + uTime);
                float displacement = noiseVal * uSpike * 0.2; 
                vec3 newPosition = position + normal * displacement;
                
                vec4 mvPosition = modelViewMatrix * vec4(newPosition, 1.0);
                vViewPosition = -mvPosition.xyz;
                gl_Position = projectionMatrix * mvPosition;
            }
        `,
      fragmentShader: `
            varying vec3 vNormal;
            varying vec3 vViewPosition;
            uniform vec3 uColor;
            uniform float uOpacity;
            void main() {
                float facing = dot(normalize(vNormal), normalize(vViewPosition));
                // A loud ripple turns bits of the far side towards us: not part of the rim.
                float rim = pow(1.0 - max(facing, 0.0), 2.5) * smoothstep(-0.3, 0.0, facing);
                gl_FragColor = vec4(uColor, rim * uOpacity);
            }
        `,
      uniforms: {
        uColor: { value: new THREE.Color(0x00ffcc) },
        uOpacity: { value: 0.5 },
        uTime: { value: 0 },
        uSpike: { value: 0 },
      },
      transparent: true,
      blending: THREE.AdditiveBlending,
      side: THREE.FrontSide,
      depthWrite: false,
    });

    const shellMesh = new THREE.Mesh(shellGeo, shellMat);
    mainGroup.add(shellMesh);

    // --- PLASMA (Core) ---
    const plasmaGeo = new THREE.SphereGeometry(0.998, across, down);
    const plasmaMat = new THREE.ShaderMaterial({
      uniforms: {
        uTime: { value: 0 },
        uScale: { value: 0.2 },
        uBrightness: { value: 1.31 },
        uThreshold: { value: 0.09 },
        uSpike: { value: 0 },
        uColorDeep: { value: new THREE.Color(0x020b12) },
        uColorMid: { value: new THREE.Color(0x0084ff) },
        uColorBright: { value: new THREE.Color(0x00ffcc) },
      },
      vertexShader: `
            uniform float uSpike;
            uniform float uTime;
            varying vec3 vPosition;
            varying vec3 vNormal;
            varying vec3 vViewPosition;
            ${noiseFunctions}
            void main() {
                vNormal = normalize(normalMatrix * normal);
                float noiseVal = fbm(position * 6.0 - uTime);
                float displacement = noiseVal * uSpike * 0.12; 
                vec3 newPosition = position + normal * displacement;
                
                vPosition = newPosition; 
                vec4 mvPosition = modelViewMatrix * vec4(newPosition, 1.0);
                vViewPosition = -mvPosition.xyz; 
                gl_Position = projectionMatrix * mvPosition;
            }
        `,
      fragmentShader: `
            uniform float uTime;
            uniform float uScale;
            uniform float uBrightness;
            uniform float uThreshold;
            uniform vec3 uColorDeep;
            uniform vec3 uColorMid;
            uniform vec3 uColorBright;
            varying vec3 vPosition;
            varying vec3 vNormal;
            varying vec3 vViewPosition;
            ${noiseFunctions}
            void main() {
                vec3 p = vPosition * uScale; 
                vec3 q = vec3(
                    fbm(p + vec3(0.0, uTime * 0.05, 0.0)),
                    fbm(p + vec3(5.2, 1.3, 2.8) + uTime * 0.05),
                    fbm(p + vec3(2.2, 8.4, 0.5) - uTime * 0.02)
                );
                float density = fbm(p + 2.0 * q);
                float t = (density + 0.4) * 0.8;
                float alpha = smoothstep(uThreshold, 0.7, t);
                vec3 cWhite = vec3(1.0, 1.0, 1.0);
                vec3 color = mix(uColorDeep, uColorMid, smoothstep(uThreshold, 0.5, t));
                color = mix(color, uColorBright, smoothstep(0.5, 0.8, t));
                color = mix(color, cWhite, smoothstep(0.8, 1.0, t));
                float facing = dot(normalize(vNormal), normalize(vViewPosition));
                float depthFactor = (facing + 1.0) * 0.5;
                float finalAlpha = alpha * (0.02 + 0.98 * depthFactor);
                gl_FragColor = vec4(color * uBrightness, finalAlpha);
            }
        `,
      transparent: true,
      blending: THREE.AdditiveBlending,
      side: THREE.DoubleSide,
      depthWrite: false,
    });

    const plasmaMesh = new THREE.Mesh(plasmaGeo, plasmaMat);
    mainGroup.add(plasmaMesh);

    // --- PARTICLES ---
    const pCount = 150;
    const pPos = new Float32Array(pCount * 3);
    const pSizes = new Float32Array(pCount);
    for (let i = 0; i < pCount; i++) {
      const r = 0.95 * Math.cbrt(Math.random());
      const theta = Math.random() * Math.PI * 2;
      const phi = Math.acos(2 * Math.random() - 1);
      pPos[i * 3] = r * Math.sin(phi) * Math.cos(theta);
      pPos[i * 3 + 1] = r * Math.sin(phi) * Math.sin(theta);
      pPos[i * 3 + 2] = r * Math.cos(phi);
      pSizes[i] = Math.random();
    }
    const pGeo = new THREE.BufferGeometry();
    pGeo.setAttribute("position", new THREE.BufferAttribute(pPos, 3));
    pGeo.setAttribute("aSize", new THREE.BufferAttribute(pSizes, 1));

    const pMat = new THREE.ShaderMaterial({
      uniforms: {
        uTime: { value: 0 },
        uColor: { value: new THREE.Color(0x00ffff) },
      },
      vertexShader: `
            uniform float uTime;
            attribute float aSize;
            varying float vAlpha;
            void main() {
                vec3 pos = position;
                pos *= 1.2; 
                pos.y += sin(uTime * 0.5 + pos.x) * 0.05;
                vec4 mvPosition = modelViewMatrix * vec4(pos, 1.0);
                gl_Position = projectionMatrix * mvPosition;
                gl_PointSize = (12.0 * aSize + 4.0) * (1.0 / -mvPosition.z); 
                vAlpha = 0.8 + 0.2 * sin(uTime + aSize * 10.0);
            }
        `,
      fragmentShader: `
            uniform vec3 uColor;
            varying float vAlpha;
            void main() {
                vec2 uv = gl_PointCoord - vec2(0.5);
                float dist = length(uv);
                if(dist > 0.5) discard;
                float glow = pow(1.0 - (dist * 2.0), 1.2); 
                gl_FragColor = vec4(uColor, glow * vAlpha * 2.0); 
            }
        `,
      transparent: true,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
    });
    mainGroup.add(new THREE.Points(pGeo, pMat));

    // --- BAND RING + GLOW ---
    // The ring hangs in the scene, not in mainGroup: that one tumbles, and would turn it
    // edge-on.
    const ring = lite ? null : createBandRing(pixelRatio);
    if (ring) scene.add(ring.points);
    const glow = lite ? null : createGlow(renderer, scene, camera);
    const draw = (dt) => (glow ? glow.render(dt) : renderer.render(scene, camera));

    // --- LEVELS (no React involved) ---
    // `subscribeLevels` fires at most once per animation frame. We only stamp
    // the arrival time of each payload here; the render loop reads the refs.
    let voiceP = null;
    let speechP = null;
    let voiceAt = 0;
    let speechAt = 0;
    const onLevels = () => {
      const l = getLevels();
      const now = performance.now();
      if (l.voice !== voiceP) { voiceP = l.voice; voiceAt = now; }
      if (l.speech !== speechP) { speechP = l.speech; speechAt = now; }
    };
    const unsubLevels = subscribeLevels(onLevels);
    onLevels();

    // Everything the loop writes to is made here, once.
    const heard = new Float32Array(BANDS);                             // this frame's target
    const bands = ring ? ring.uniforms.uBands.value : new Float32Array(BANDS);

    /** Fill `heard`, and return how far the state pushes the surface of the orb. */
    function listen(t, mode, now) {
      const mic = mode === "listening" || mode === "followup";
      if (mic || mode === "speaking") {
        const fresh = now - (mic ? voiceAt : speechAt) < LEVEL_STALE_MS;
        const a = readBands(heard, fresh ? (mic ? voiceP : speechP) : null);
        return a > 0.02 ? Math.min(a * 5.0, 0.9) : 0;   // the ring carries the rest
      }
      if (mode === "executing") {       // a steady clock pulse (activity, not audio)
        const beat = 0.5 + 0.5 * Math.sin(t * 6);
        heard.fill(0.12 + 0.3 * beat);
        return 0.1 + 0.5 * beat;
      }
      if (mode === "thinking") {        // a swell that climbs both sides of the ring
        for (let i = 0; i < BANDS; i++) heard[i] = 0.06 + 0.4 * Math.pow(0.5 + 0.5 * Math.sin(t * 3.2 - i * 0.9), 3);
        return 0;
      }
      heard.fill(0);
      return 0;
    }

    // The glow chain ends in an sRGB conversion. The bare orb has none, so its colours
    // are converted before they go in.
    const palette = readPalette((c) => (lite ? c.convertLinearToSRGB() : c));
    const bright = palette.cyan.bright.clone();
    const under = palette.cyan.under.clone();
    function applyColor() {
      shellMat.uniforms.uColor.value.copy(bright);
      plasmaMat.uniforms.uColorBright.value.copy(bright);
      plasmaMat.uniforms.uColorMid.value.copy(under);
      pMat.uniforms.uColor.value.copy(bright);
      if (ring) ring.uniforms.uColor.value.copy(bright);
      pointLight.color.copy(bright);
    }

    // --- ANIMATION LOOP ---
    const current = { timeScale: 0.1, brightness: 0.2, scale: 0.1, rotationSpeedY: 0.001, ring: 0, drift: 0 };
    let currentSpike = 0;
    let animationFrameId;
    const reduced = prefersReducedMotion();
    let elapsed = 0;  // seconds actually rendered, so a pause does not make the orb jump
    // The noise clock adds up its own pace. As `elapsed * timeScale` a change of pace moved
    // it by the whole session: an hour in, every state change was a burst of flicker.
    let churn = 0;
    let lastTime = 0;

    // prefers-reduced-motion: no easing loop. State changes snap to the state's
    // static look and render exactly one frame.
    function renderStatic() {
      const look = LOOKS[modeRef.current];
      bright.copy(palette[look.tint].bright);
      under.copy(palette[look.tint].under);
      applyColor();
      shellMat.uniforms.uTime.value = 0;
      shellMat.uniforms.uSpike.value = 0;
      plasmaMat.uniforms.uTime.value = 0;
      plasmaMat.uniforms.uBrightness.value = look.brightness;
      plasmaMat.uniforms.uScale.value = look.scale;
      plasmaMat.uniforms.uSpike.value = 0;
      if (ring) ring.uniforms.uLight.value = look.ring;
      draw(0);
    }

    function animate(time) {
      animationFrameId = requestAnimationFrame(animate);

      if (time - lastTime < frameMsRef.current) return;
      const dt = Math.min((time - lastTime) / 1000, 0.1);
      lastTime = time;

      elapsed += dt;
      const t = elapsed;
      const now = performance.now();
      const cutOff = now - cutOffAtRef.current < COLLAPSE_MS;
      const mode = cutOff ? "interrupted" : modeRef.current;
      const look = LOOKS[mode];
      const collapsing = mode === "interrupted";

      const push = listen(t, mode, now);

      // Interrupted collapses in ~150 ms (tau 50 ms); otherwise a slow lerp
      // keeps the spike from snapping violently.
      const fast = 1 - Math.exp(-dt / 0.05);
      currentSpike = THREE.MathUtils.lerp(currentSpike, push, collapsing ? fast : dtFactor(0.1, dt));
      const rise = 1 - Math.exp(-dt / 0.045);
      const fall = collapsing ? fast : 1 - Math.exp(-dt / 0.18);
      for (let i = 0; i < BANDS; i++) bands[i] += (heard[i] - bands[i]) * (heard[i] > bands[i] ? rise : fall);

      // --- SMOOTH SCALING FIX ---
      // Slow lerps keep the offline/listening transition from being jarring.
      const kSlow = dtFactor(0.03, dt);
      const kTint = collapsing ? fast : dtFactor(0.08, dt);
      current.timeScale = THREE.MathUtils.lerp(current.timeScale, look.timeScale, kSlow);
      current.scale = THREE.MathUtils.lerp(current.scale, look.scale, kSlow);
      current.rotationSpeedY = THREE.MathUtils.lerp(current.rotationSpeedY, look.rotationSpeedY, kSlow);
      current.drift = THREE.MathUtils.lerp(current.drift, look.drift, kSlow);
      current.ring = THREE.MathUtils.lerp(current.ring, look.ring, kTint);
      current.brightness = THREE.MathUtils.lerp(current.brightness, look.brightness + currentSpike * 0.3, kTint);

      bright.lerp(palette[look.tint].bright, kTint);
      under.lerp(palette[look.tint].under, kTint);
      applyColor();

      churn += current.timeScale * dt;
      shellMat.uniforms.uTime.value = churn;
      shellMat.uniforms.uSpike.value = currentSpike;

      plasmaMat.uniforms.uTime.value = churn;
      plasmaMat.uniforms.uBrightness.value = current.brightness;
      plasmaMat.uniforms.uScale.value = current.scale;
      plasmaMat.uniforms.uSpike.value = currentSpike;

      plasmaMesh.rotation.y = t * 0.08;
      mainGroup.rotation.y += current.rotationSpeedY * dt * 30;
      mainGroup.rotation.x += 0.002 * dt * 30;

      if (ring) {
        ring.uniforms.uTime.value = t;
        ring.uniforms.uDrift.value += current.drift * dt;
        ring.uniforms.uLight.value = current.ring;
        ring.points.rotation.x = 0.16 * Math.sin(t * 0.23);
        ring.points.rotation.y = 0.16 * Math.sin(t * 0.17 + 1.0);
      }

      draw(dt);
    }

    // Bring the loop in line with what is visible. Called on every state change:
    // with the loop already running it does nothing, and under reduced motion it
    // draws the one static frame.
    function sync() {
      if (document.hidden || pausedRef.current) {
        if (animationFrameId !== undefined) cancelAnimationFrame(animationFrameId);
        animationFrameId = undefined;
      } else if (reduced) {
        renderStatic();
      } else if (animationFrameId === undefined) {
        // Capture the FIRST frame's id too. `animate` assigns it on every later
        // frame, but an unmount inside the ~16ms before the first callback ran left
        // `animationFrameId` undefined — so cancelAnimationFrame was a no-op and one
        // frame rendered through a renderer the cleanup had already disposed.
        animationFrameId = requestAnimationFrame(animate);
      }
    }
    syncRef.current = sync;
    document.addEventListener("visibilitychange", sync);
    sync();

    return () => {
      if (animationFrameId !== undefined) cancelAnimationFrame(animationFrameId);
      syncRef.current = null;
      document.removeEventListener("visibilitychange", sync);
      unsubLevels();
      scene.clear();
      shellGeo.dispose();
      shellMat.dispose();
      plasmaGeo.dispose();
      plasmaMat.dispose();
      pGeo.dispose();
      pMat.dispose();
      ring?.geometry.dispose();
      ring?.material.dispose();
      glow?.dispose();
      renderer.dispose();
    };
  }, [lite]);

  const side = `${lite ? LITE_SIZE : SIZE}px`;
  return <canvas ref={mountRef} style={{ display: "block", width: side, height: side }} />;
}

export default memo(Visualizer);
