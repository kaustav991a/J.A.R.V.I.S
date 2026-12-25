r"""
gesture_calibration.py — persist live-tuned gesture knobs across restarts (G4)
==============================================================================

The gesture tuning that matters most is discovered LIVE: sensitivity (+/- keys
in gesture_spike.py), the mirror flip (m key — IP-Webcam streams arrive pre-
mirrored on some phones), palm_sign, smoothing. Before G4 those printed "persist
with JARVIS_… env=X" and were lost on the next run. This module persists them to
a small JSON so a calibrated setup survives restarts without editing .env.

Resolution order everywhere: GestureConfig defaults  <  this JSON  <  JARVIS_*
env vars. The JSON is the live-tuning layer; an env var stays a hard per-session
override (so CI / scripted runs can still pin a value).

Path: models/gesture_calibration.json (override with JARVIS_GESTURE_CALIBRATION).
Pure json+os — no cv2/numpy — so the daemon, the spike tool, and the harness all
share one loader and it unit-tests with no hardware.
"""
from __future__ import annotations

import json
import os
import tempfile

DEFAULT_PATH = os.path.join("models", "gesture_calibration.json")


def _to_bool(v) -> bool:
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("1", "true", "yes", "on")


def _mapping_mode(v) -> str:
    """Coerce to a valid GestureConfig.mapping_mode ("absolute" | "relative")."""
    return "relative" if str(v).strip().lower() == "relative" else "absolute"


def _mirror_map(v) -> dict:
    """{camera key: bool}. Anything but a dict is rejected (skipped by load)."""
    if not isinstance(v, dict):
        raise TypeError("mirror_by_source must be an object")
    return {str(k): _to_bool(b) for k, b in v.items()}


# Persistable knobs and their coercers. Every GestureConfig field here is safe to
# round-trip; "mirror" is not a GestureConfig field (the frame flip lives in the
# camera loop) but is the other main live knob, so it rides along in the JSON.
SCHEMA = {
    "sensitivity": float,
    "min_cutoff": float,
    "beta": float,
    "deadzone": float,
    "pinch_down": float,
    "pinch_up": float,
    # G6.2 click/grab tuning
    "dwell_right_click_s": float,
    "grab_after_pinch_s": float,
    "grab_transit_s": float,
    "curled_tap_down": float,
    # joystick scroll. The old "scroll_gain" (finger travel) is dropped on load.
    "scroll_rate": float,
    "scroll_deadzone": float,
    "start_hold_s": float,
    "stop_hold_s": float,
    "palm_sign": int,
    "require_palm_facing": _to_bool,
    # LEGACY global flip. Since 2026-12-22 it applies to network streams only;
    # see resolve_mirror. New saves write mirror_by_source instead.
    "mirror": _to_bool,
    "mirror_by_source": _mirror_map,
    # G5.1 relative-trackpad knobs
    "mapping_mode": _mapping_mode,
    "base_gain": float,
    # G5.5 precision (fine-target damping) — env-only until 2026-07-25
    "precision": _to_bool,
    "precision_gain": float,
    "precision_v_lo": float,
    "precision_v_hi": float,
    # WP-3.3 command gestures (absent in older files -> GestureConfig defaults)
    "palm_stop_hold_s": float,
    "palm_stop_max_speed": float,
    "swipe_dist": float,
    "swipe_window_s": float,
    "swipe_refractory_s": float,
}


def path() -> str:
    """Calibration file path (env-overridable, e.g. for tests)."""
    return os.getenv("JARVIS_GESTURE_CALIBRATION") or DEFAULT_PATH


def _coerce(key, val):
    try:
        return SCHEMA[key](val)
    except (TypeError, ValueError):
        return None


def load(p: str | None = None) -> dict:
    """Read the calibration JSON. Returns {} on missing/corrupt (never raises).

    Unknown keys are dropped and values are coerced to the schema type; a value
    that won't coerce is skipped rather than poisoning the whole load."""
    p = p or path()
    try:
        with open(p, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    out = {}
    for k, v in raw.items():
        if k in SCHEMA:
            c = _coerce(k, v)
            if c is not None:
                out[k] = c
    return out


def save(fields: dict, p: str | None = None) -> bool:
    """Atomically write the whitelisted, coerced subset of `fields`. Never raises."""
    p = p or path()
    clean = {}
    for k, v in fields.items():
        if k in SCHEMA:
            c = _coerce(k, v)
            if c is not None:
                clean[k] = c
    try:
        d = os.path.dirname(p)
        if d:
            os.makedirs(d, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=d or ".", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(clean, fh, indent=2, sort_keys=True)
        os.replace(tmp, p)  # atomic on the same filesystem
        return True
    except OSError as e:  # noqa: BLE001
        print(f"[GESTURE-CAL] save failed: {e}", flush=True)
        return False


def apply_to(cfg, cal: dict) -> None:
    """Overlay persisted GestureConfig fields from a calibration dict.

    Skips the mirror keys (not GestureConfig fields) and any key the config
    doesn't have, so an older/newer JSON never crashes a mismatched config."""
    for k, v in cal.items():
        if k in _MIRROR_KEYS:
            continue
        if k in SCHEMA and hasattr(cfg, k):
            setattr(cfg, k, v)


def from_config(cfg, mirror: bool | None = None, source=None,
                existing: dict | None = None) -> dict:
    """Snapshot the persistable knobs off a GestureConfig (+ optional mirror flag).

    With `source`, the flag is stored for THAT camera in mirror_by_source,
    merged into the entries already saved (`existing`, default: the file)."""
    out = {k: getattr(cfg, k) for k in SCHEMA
           if k not in _MIRROR_KEYS and hasattr(cfg, k)}
    if mirror is not None and source is not None:
        return with_mirror(out, mirror, source, existing)
    if mirror is not None:
        out["mirror"] = bool(mirror)
    return out


def with_mirror(fields: dict, mirror: bool, source,
                existing: dict | None = None) -> dict:
    """`fields` plus `mirror` stored for THIS camera in mirror_by_source,
    merged into the entries already saved (`existing`, default: the file).

    `save()` rewrites the whole file, so a writer that only knows its own
    camera must carry the others over, and the network streams' legacy global
    flag with them. Never writes the global flag itself."""
    out = {k: v for k, v in fields.items() if k not in _MIRROR_KEYS}
    prior_cal = existing if existing is not None else load()
    per = dict(prior_cal.get("mirror_by_source") or {})
    per[source_key(source)] = bool(mirror)
    out["mirror_by_source"] = per
    if "mirror" in prior_cal:            # keep the network streams' legacy flag
        out["mirror"] = bool(prior_cal["mirror"])
    return out


# ── mirror: ONE resolver, per camera ────────────────────────────────────────
# Desk run 2026-12-22 (WP-4.8 step 7): the pointer moved RIGHT when his hand
# moved left. The file held one global `"mirror": false` -- most likely set for
# an IP-Webcam phone stream, which can arrive pre-mirrored -- and the session ran
# on local webcam 0, which needs the flip. The daemon also read the FILE before
# JARVIS_CAM_MIRROR (`load().get("mirror", env)`), the reverse of the order this
# module documents, so the env var could not fix it either.
#
# Order now: JARVIS_CAM_MIRROR  >  mirror_by_source[this camera]  >  default.
# The default is ON (a mirror: hand left = pointer left). The legacy global
# "mirror" is honoured for NETWORK streams only, where it was calibrated.
MIRROR_ENV = "JARVIS_CAM_MIRROR"
_MIRROR_KEYS = ("mirror", "mirror_by_source")


def source_key(source) -> str:
    """A stable per-camera key: "local:0" for a device index or name,
    "net:<host>[:<port>]" for a stream URL (never credentials, path or query)."""
    s = str(source).strip()
    if s.lstrip("-").isdigit():
        return f"local:{int(s)}"
    if "://" in s:
        import urllib.parse
        try:
            u = urllib.parse.urlsplit(s)
            host = u.hostname or ""
            port = u.port
        except ValueError:
            host, port = "", None
        if host:
            return f"net:{host}:{port}" if port else f"net:{host}"
        return "net:unknown"
    return f"local:{s}"


def resolve_mirror(source, cal: dict | None = None,
                   env: str | None = None) -> tuple[bool, str]:
    """(mirror?, where that came from) for camera `source`. Never raises.

    `cal` / `env` are injectable for the harness; by default the file and
    os.environ are read."""
    raw = os.getenv(MIRROR_ENV) if env is None else env
    if raw is not None and str(raw).strip() != "":
        return _to_bool(raw), f"env {MIRROR_ENV}"
    cal = load() if cal is None else cal
    key = source_key(source)
    per = cal.get("mirror_by_source") or {}
    if key in per:
        return bool(per[key]), f"calibration for {key}"
    local = key.startswith("local:")
    if not local and "mirror" in cal:
        return bool(cal["mirror"]), "legacy calibration 'mirror' (network stream)"
    return True, "default (local webcam)" if local else "default (network stream)"
