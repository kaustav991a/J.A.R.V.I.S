"""
owner_notify.py — "notify the owner wherever he is" fan-out (Phase 4.1)
=======================================================================

THE PROBLEM IT SOLVES
---------------------
Proactive detections (intruder, health alarms, worker reports) were wired only
to the desk HUD + desk TTS — an alert spoken to an empty room. This module is
the single place that fans a message out to every reachable surface:

    desk HUD  (broadcast callback, injected from main.py)
    desk TTS  (speak callback, injected from main.py)
    phone     (direct Telegram poller OR the level-3 cloud bridge — whichever
               transport is actually live; main.py starts exactly one of them)

DESIGN
------
* Transport-agnostic: the phone leg tries `telegram_bot.send_text_to_owner()`
  first (direct poller), then `cloud_bridge.send_alert_to_owner()` (bridge).
  Both are cheap no-ops when their transport isn't running, so callers never
  need to know which front door is active.
* Honest delivery report: `notify_owner()` returns per-leg booleans so callers
  can log (not narrate) what actually got through. No leg raises.
* Callbacks are registered once from main.py's lifespan via `configure()`;
  before that, desk legs are skipped (phone leg still works — it only needs
  the transport modules).
"""

from __future__ import annotations

import traceback
from typing import Awaitable, Callable, Optional

from modules.contracts import AlertPayload, Ev, Priority, Source, StimulusPayload, make_event

# Injected from main.py at startup (same callbacks the daemons use).
_broadcast_fn: Optional[Callable[[dict], Awaitable[None]]] = None
_speak_fn: Optional[Callable[[str], Awaitable[None]]] = None


def configure(broadcast_fn: Callable[[dict], Awaitable[None]],
              speak_fn: Callable[[str], Awaitable[None]]) -> None:
    """Register the desk-side delivery callbacks (call from the FastAPI lifespan)."""
    global _broadcast_fn, _speak_fn
    _broadcast_fn = broadcast_fn
    _speak_fn = speak_fn


async def send_to_phone(text: str) -> bool:
    """Deliver one message to the owner's phone via whichever remote transport
    is live. Returns True only when a transport accepted the message."""
    if not text or not text.strip():
        return False
    clean = text.strip()

    # Leg 1: direct Telegram poller (desk owns the bot token).
    try:
        from modules import telegram_bot
        if await telegram_bot.send_text_to_owner(clean):
            return True
    except Exception as e:  # noqa: BLE001
        print(f"[NOTIFY] telegram leg failed: {e}", flush=True)

    # Leg 2: level-3 cloud bridge (cloud owns the token; we push an alert frame
    # up the authenticated socket and the cloud relays it to the admin chat).
    try:
        from modules import cloud_bridge
        if await cloud_bridge.send_alert_to_owner(clean):
            return True
    except Exception as e:  # noqa: BLE001
        print(f"[NOTIFY] bridge leg failed: {e}", flush=True)

    return False


async def notify_owner(message: str, *, speak: bool | None = None,
                       phone: bool | None = None,
                       hud_payload: Optional[dict] = None,
                       priority: Optional[Priority] = None) -> dict:
    """Fan one message out to desk HUD + desk TTS + phone.

    speak=False suppresses TTS (standby mode / owner known absent).
    phone=False keeps it desk-only (ambient chatter should never buzz a phone).
    Leaving either as None (the default) asks Track B presence
    (`modules/presence_probe`) where the owner actually is: AT_DESK = desk only,
    HOME-not-at-desk = desk + phone, AWAY = phone only (don't talk to an empty
    room). With presence unconfigured or not yet probed this resolves to
    speak+phone — identical to the pre-Track-B behaviour, because silence is the
    one failure mode an alert path must not have. An explicit True/False from the
    caller always wins.
    hud_payload overrides the default HUD frame (e.g. security_override).
    priority (default PROACTIVE) is the Orchestrator priority of the desk TTS
    stimulus; intruder-class callers pass Priority.SAFETY.
    Returns {"hud": bool, "tts": bool, "phone": bool} — what actually delivered.
    """
    report = {"hud": False, "tts": False, "phone": False}
    if not message or not message.strip():
        return report
    clean = message.strip()

    if speak is None or phone is None:
        try:
            from modules import presence_probe
            route = presence_probe.presence_routing()
        except Exception:      # noqa: BLE001 — routing must never block an alert
            route = {"speak": True, "phone": True}
        speak = route["speak"] if speak is None else speak
        phone = route["phone"] if phone is None else phone

    bus = None
    try:
        from modules.event_bus import get_bus
        bus = get_bus()
    except Exception:  # noqa: BLE001 -- no bus yet: fall back to the direct path
        bus = None

    # With a bus the HUD gets a toast now, and "speaking" from the Orchestrator if and when
    # he speaks. Without one the line is spoken right here, so the old frame is true.
    toast = AlertPayload(level="info", title=clean[:80], message=clean)
    try:
        if bus is not None and hud_payload is None:
            if not speak:
                bus.publish(make_event(Ev.SYS_ALERT, Source.SYSTEM, toast, priority=Priority.AMBIENT))
            report["hud"] = True
        elif _broadcast_fn is not None:
            await _broadcast_fn(hud_payload or {
                "status": "speaking" if speak else "online", "message": clean, "is_proactive": True})
            report["hud"] = True
    except Exception as e:  # noqa: BLE001
        print(f"[NOTIFY] HUD leg failed: {e}", flush=True)

    if speak:
        if bus is not None:
            alarm = priority is not None and priority < Priority.TASK
            try:
                bus.publish(make_event(
                    Ev.STIMULUS, Source.SYSTEM,
                    StimulusPayload(kind="notify", say=clean, hud=None if hud_payload else toast,
                                    private=not alarm,
                                    public_say="There is something for you on the HUD, Sir."),
                    priority=priority if priority is not None else Priority.PROACTIVE,
                    dedup_key=None))
                report["tts"] = True      # queued for the Orchestrator, not yet spoken
            except Exception:  # noqa: BLE001
                print(f"[NOTIFY] TTS stimulus failed: {traceback.format_exc()}", flush=True)
        elif _speak_fn is not None:
            try:
                await _speak_fn(clean)
                report["tts"] = True
            except Exception:  # noqa: BLE001
                print(f"[NOTIFY] TTS leg failed: {traceback.format_exc()}", flush=True)

    if phone:
        report["phone"] = await send_to_phone(clean)

    delivered = [k for k, v in report.items() if v]
    print(f"[NOTIFY] '{clean[:60]}…' → delivered via {delivered or 'NOTHING'}", flush=True)
    return report
