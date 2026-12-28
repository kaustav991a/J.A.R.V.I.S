"""
Phase 8.7 — The Overwatch Daemon
=================================
Proactive background intelligence loop that monitors system health thresholds
and pushes LLM-synthesized spoken alerts to the user via TTS + WebSocket HUD.

Loop interval : asyncio.sleep(300)  — every 5 minutes
Cooldown      : CPU and RAM share theirs with the other monitors (interruption_budget)
Speech quality: synthesize_info_gen() — same LLM pipeline as user responses, and only
                when the Orchestrator would speak the line at all
"""

import asyncio
import time

from modules import care_engine, phrasing
from modules.interruption_budget import HEALTH_COOLDOWN_S, category

try:
    import psutil
except ImportError:
    psutil = None  # Graceful degradation if psutil isn't installed

# ---------------------------------------------------------------------------
# Per-alert cooldown windows (seconds)
# ---------------------------------------------------------------------------
_COOLDOWN_SECS: dict = {
    "cpu_high":       HEALTH_COOLDOWN_S,
    "ram_high":       HEALTH_COOLDOWN_S,
    "battery_low":    900,   # 15 min — battery drains slowly
}
#: ProactiveAgent watches these two as well. One key: whoever sees it first reports it.
_SHARED_KEYS = {"cpu_high": "threshold:cpu", "ram_high": "threshold:ram"}


class OverwatchDaemon:
    """
    J.A.R.V.I.S. Overwatch Daemon — Phase 8.7.

    Monitors hardware thresholds, fires a dynamically synthesised
    voice alert + HUD broadcast when a threshold is breached.  Each alert
    has an independent cooldown entry so only one alert fires per cycle and
    repeated identical alerts are suppressed.

    Thresholds:
        CPU  > 90%          → CPU load warning, but not during a game or a render
        RAM  > 85%          → memory pressure warning (97% during one)
        Battery < 20% (discharging) → charge immediately
    """

    def __init__(
        self,
        broadcast_callback,        # async fn(payload: dict) → None  (WebSocket HUD)
        speak_callback,            # async fn(text: str) → None       (TTS)
        is_system_online_fn=None,  # sync  fn() → bool  — skip when user is offline
        active_user_fn=None,       # sync  fn() → str   — returns "KAUSTAV" etc.
        may_speak_fn=None,         # sync  fn(kind) → bool — Orchestrator.may_speak
        budget=None,               # InterruptionBudget: the cooldown the monitors share
        attention_fn=None,         # sync  fn() → attention.Attention — is it a game or a render?
    ):
        self.broadcast_callback = broadcast_callback
        self.speak_callback = speak_callback
        self.is_system_online_fn = is_system_online_fn
        self.active_user_fn = active_user_fn
        self.may_speak_fn = may_speak_fn
        self.budget = budget
        self.attention_fn = attention_fn or (lambda: None)
        self.is_running = False
        self._cooldown_registry: dict = {}
        self._bus = None

    # ── WP-4.1: stimulus hand-off ──────────────────────────────────────────
    def attach(self, bus) -> bool:
        """Route spoken alerts through the Orchestrator. Safe with no bus."""
        self._bus = bus
        return bus is not None

    def _resolve_bus(self):
        if self._bus is None:
            try:
                from modules.event_bus import get_bus
                self._bus = get_bus()
            except Exception:  # noqa: BLE001 -- no bus: legacy speak_callback path
                return None
        return self._bus

    async def _say(self, key: str, text: str) -> bool:
        """Publish `text` as a PROACTIVE STIMULUS. False when no bus exists, in
        which case the caller speaks through speak_callback as before."""
        bus = self._resolve_bus()
        if bus is None:
            return False
        from modules.contracts import (AlertPayload, Ev, Priority, Source,
                                       StimulusPayload, make_event)
        stim = StimulusPayload(
            kind="threshold", say=text,
            cooldown_s=float(_COOLDOWN_SECS.get(key, 600)),
            hud=AlertPayload(level="warn", title=text[:80], message=text))
        bus.publish(make_event(Ev.STIMULUS, Source.SYSTEM, stim, priority=Priority.PROACTIVE,
                               ttl_s=30.0, dedup_key=_SHARED_KEYS.get(key, f"overwatch:{key}")))
        return True

    # ── Public entrypoint ──────────────────────────────────────────────────
    async def start(self):
        self.is_running = True
        print(
            "[OVERWATCH] Daemon activated. First check in 90 seconds.",
            flush=True,
        )
        # Stagger startup so the system fully boots before the first poll.
        await asyncio.sleep(90)

        while self.is_running:
            try:
                await self._check_cycle()
            except Exception as exc:
                print(f"[OVERWATCH] Check cycle error (non-fatal): {exc}", flush=True)
            await asyncio.sleep(300)  # 5-minute intervals

    # ── Cooldown helpers ───────────────────────────────────────────────────
    def _is_on_cooldown(self, key: str) -> bool:
        last = self._cooldown_registry.get(key, 0.0)
        return (time.time() - last) < _COOLDOWN_SECS.get(key, 600)

    def _mark_fired(self, key: str):
        self._cooldown_registry[key] = time.time()

    def _active_user(self) -> str:
        if callable(self.active_user_fn):
            try:
                return self.active_user_fn()
            except Exception:
                pass
        return "KAUSTAV"

    # ── Core alert dispatcher ──────────────────────────────────────────────
    async def _fire_alert(self, key: str, situation_brief: str, log_label: str):
        """
        Say it, in this order: is it news, may it be spoken, and only then how.

        A model used to compose every alert first, also the ones that a lock, a call or a
        cooldown then threw away. Now a line that would not be spoken is `log_label`, as a
        toast.
        """
        shared = _SHARED_KEYS.get(key)
        if shared and self.budget is not None and not self.budget.claim(shared, _COOLDOWN_SECS[key]):
            self._mark_fired(key)            # another monitor reported it within the hour
            return
        print(f"\n[OVERWATCH] ⚡ Alert: {log_label}", flush=True)

        line = f"Sir, {log_label}."
        waved_away = self.budget is not None and self.budget.backed_off(category("threshold", shared))
        if not waved_away and (self.may_speak_fn is None or self.may_speak_fn("threshold")):
            line = await self._compose(situation_brief) or line
        if not await self._say(key, line):
            await self._speak_without_a_bus(line)
        self._mark_fired(key)

    async def _compose(self, situation_brief: str) -> str:
        """The model's wording. sass_index 0: a health alert is strictly professional.
        "" when it fails, or when it names a figure that nobody measured; the plain line is
        just as true."""
        def words() -> str:
            from brain import synthesize_info_gen      # late: circular import
            return " ".join(synthesize_info_gen(
                original_query="proactive system health alert", raw_data=situation_brief,
                active_user=self._active_user(), sass_index=0)).strip()
        try:
            line = await asyncio.to_thread(words)
            return "" if phrasing.invents_numbers(line, situation_brief) else line
        except Exception as exc:
            print(f"[OVERWATCH] Synthesis failed — using the plain line: {exc}", flush=True)
            return ""

    async def _speak_without_a_bus(self, line: str) -> None:
        import speaker as _speaker
        if getattr(_speaker, "is_system_speaking", False):
            print("[OVERWATCH] Suppressed — system already speaking.", flush=True)
            return
        await self.broadcast_callback({"status": "speaking", "message": line,
                                       "is_proactive": True, "source": "overwatch"})
        await self.speak_callback(line)
        await self.broadcast_callback({"status": "online", "message": "SYSTEM ONLINE // STANDBY",
                                       "is_proactive": True})

    # ── Check cycle ────────────────────────────────────────────────────────
    async def _check_cycle(self):
        """
        Run all threshold checks in priority order.
        Returns immediately after the first alert fires to prevent
        audio overlap and to preserve the 5-minute cadence cleanly.
        """
        # Only alert when the system is awake and a user is active.
        if callable(self.is_system_online_fn) and not self.is_system_online_fn():
            return

        if psutil is None:
            print("[OVERWATCH] psutil unavailable — hardware checks skipped.", flush=True)
            return

        # ── Priority 1: CPU load ──────────────────────────────────────────
        if not self._is_on_cooldown("cpu_high"):
            try:
                # interval=1 gives a 1-second blocking average — far more
                # accurate than a snapshot (cpu_percent(interval=0)).
                cpu = await asyncio.to_thread(psutil.cpu_percent, 1)
                if cpu > 90 and not care_engine.heavy_work(self.attention_fn()):
                    brief = (
                        f"SYSTEM HEALTH ALERT: CPU utilisation is at {cpu:.0f}%, averaged over "
                        f"one second. The cause is not known. The user may want to look at "
                        f"what is running."
                    )
                    await self._fire_alert(
                        "cpu_high",
                        brief,
                        f"the CPU is at {cpu:.0f}%",
                    )
                    return
            except Exception as exc:
                print(f"[OVERWATCH] CPU check failed: {exc}", flush=True)

        # ── Priority 2: RAM pressure alert ────────────────────────────────
        if not self._is_on_cooldown("ram_high"):
            try:
                vm = psutil.virtual_memory()
                if vm.percent > care_engine.ram_limit(self.attention_fn(), 85):
                    used_gb = vm.used / (1024 ** 3)
                    total_gb = vm.total / (1024 ** 3)
                    brief = (
                        f"SYSTEM HEALTH ALERT: RAM usage is at {vm.percent:.0f}% "
                        f"({used_gb:.1f} GB of {total_gb:.1f} GB consumed). "
                        f"The user may want to close applications that are not needed."
                    )
                    await self._fire_alert(
                        "ram_high",
                        brief,
                        f"memory is at {vm.percent:.0f}%",
                    )
                    return
            except Exception as exc:
                print(f"[OVERWATCH] RAM check failed: {exc}", flush=True)

        # ── Priority 3: Battery critical alert ────────────────────────────
        if not self._is_on_cooldown("battery_low"):
            try:
                battery = psutil.sensors_battery()
                # Only alert if: battery present + discharging + below threshold
                if (
                    battery is not None
                    and not battery.power_plugged
                    and battery.percent < 20
                ):
                    brief = (
                        f"POWER ALERT: Battery is at {battery.percent:.0f}% and the "
                        f"system is running on reserve power with no charger connected. "
                        f"The user should plug in the charger immediately to avoid "
                        f"unexpected data loss or system shutdown."
                    )
                    await self._fire_alert(
                        "battery_low",
                        brief,
                        f"the battery is at {battery.percent:.0f}% and no charger is connected",
                    )
                    return
            except Exception as exc:
                print(f"[OVERWATCH] Battery check failed: {exc}", flush=True)

        # The late-night line is ProactiveAgent's, once a night.
