"""
worker_loop.py — The Overnight Worker Loop (Roadmap §1.1: Continuous Autonomous Agency)
=======================================================================================

This is what turns J.A.R.V.I.S. from a *responder* into an *agent*. A background
daemon that continuously drains the durable task queue (modules/task_queue.py),
executes each queued goal's action plan with the engine's built-in self-correction,
and surfaces the outcome to the HUD/voice.

DESIGN GUARANTEES
-----------------
1. THE LOOP NEVER DIES. Every task runs inside nested try/except. A crash in one
   task is logged, recorded against that task, and the loop moves on — exactly the
   "traps its own tracebacks and self-corrects without crashing the event loop"
   requirement.
2. SAFE AUTONOMY. The worker pre-screens every action's governance tier (read-only,
   via governance_manager.get_tier) and ONLY auto-executes AUTO-tier actions.
   CONFIRM/BLOCK actions are never run unattended — they're recorded and surfaced so
   the user can authorise them interactively. This never touches the governance
   pending slot, so a background task can't hijack a voice/HUD confirmation.
2b. AN APPROVAL IS FOR ONE STEP, AND IT NAMES WHAT IT AUTHORISES (finding C1).
   Two halves, and both were missing. The ping used to say only the goal TITLE —
   so "/task tell mousumi I'm running late" produced "the task you queued needs
   your authorisation, Sir: <title>", one "approve task ab12cd34" sent an
   LLM-authored message from his account, and **neither the recipient nor the
   body was ever shown to him**. `main._partner_confirm_text`, the verbatim
   read-back whose docstring says "a summary of them is not consent", was wired
   only into the interactive path. And `approved` is a per-TASK flag, so that one
   approval also authorised every later CONFIRM step in the same plan. The pause
   now quotes exactly what will happen, and the authorisation covers the single
   step it paused on — the rest re-pause and re-ask.
3. NON-BLOCKING. All SQLite access is offloaded via asyncio.to_thread.
4. RESULT SURFACING. If the user is actively engaged (SYSTEM_ONLINE, and at the
   desk) when a task finishes, J.A.R.V.I.S. announces it immediately. Otherwise it
   goes to his phone; with no phone route the result is left unreported and
   delivered on the next wake via report_pending().
"""

import asyncio
import traceback

from modules import task_queue
from modules.contracts import Ev, Priority, Source, make_event
from governance_manager import governance_manager


def publish_task_done(task_id, title, ok=True, *, bus=None) -> bool:
    """Tell the bus a queued task finished (WP-4.1 task-done source).

    Publishes ONE TOOL_RESULT {kind: "task_done", title, ok, task_id} that
    `ProactiveAgent._rule_task_done` turns into a TASK stimulus (it ignores
    ok=False, so a failure is never announced as done). Thread-safe, a silent
    no-op when no bus is running, never raises. Returns True when published.
    """
    try:
        if bus is None:
            from modules.event_bus import get_bus
            bus = get_bus()
        payload = {"kind": "task_done", "tool": "worker", "title": str(title or ""),
                   "ok": bool(ok), "task_id": str(task_id)}
        # AMBIENT on purpose: TOOL_RESULT is a stimulus type, and an AMBIENT one is
        # not queued to the Orchestrator -- the rule's own TASK stimulus is the line.
        bus.publish_threadsafe(make_event(Ev.TOOL_RESULT, Source.TOOL, payload,
                                          priority=Priority.AMBIENT))
        return True
    except Exception:  # noqa: BLE001 -- no bus (legacy boot / tests) or a closed one
        return False


#: The Orchestrator's answers that mean he did not hear the line (it is on the HUD).
_NOT_HEARD = frozenset({"SHOW", "DROP"})


def _counted(batch: "list[dict]") -> str:
    """The report in one breath, when there are too many results to read out."""
    of = [it.get("status") for it in batch]
    done, waiting = of.count(task_queue.DONE), of.count(task_queue.NEEDS_CONFIRMATION)
    failed = len(of) - done - waiting
    parts = [text for n, text in (
        (done, f"{done} queued task{'' if done == 1 else 's'} completed"),
        (waiting, f"{waiting} await{'s' if waiting == 1 else ''} your authorisation"),
        (failed, f"{failed} could not be completed")) if n]
    return "While you were away, Sir, " + ", ".join(parts) + "."


class OvernightWorker:
    # Phase 4 item 9: AUTO-tier actions that must NOT run unattended — they
    # drive the live GUI/autopilot with nobody watching. The worker treats
    # them as CONFIRM-class; interactive (voice/HUD) use is unaffected.
    _UNATTENDED_CONFIRM = frozenset({"run_autopilot", "agentic_gui_task"})

    def __init__(
        self,
        execute_fn,                 # ActionEngine.execute_with_retry (async)
        broadcast_fn,               # async: send a dict payload to the HUD
        speak_fn,                   # async: speak a line of text; may answer with a verdict
        is_system_online_fn,        # () -> bool
        active_user_fn,             # () -> str
        poll_interval: float = 8.0,
        replan_fn=None,             # async (goal, failed_step, error) -> list[action]
        max_heal_attempts: int = 3, # §1.1b: bounded LLM self-correction retries
        owner_absent_fn=None,       # () -> bool: away from the desk, or it is locked
    ) -> None:
        self.execute_fn = execute_fn
        self.broadcast = broadcast_fn
        self.speak = speak_fn
        self.is_online = is_system_online_fn
        self.active_user = active_user_fn
        self.poll_interval = poll_interval
        self.replan_fn = replan_fn
        self.max_heal_attempts = max_heal_attempts
        # The absence gate (Orchestrator.owner_absent). SYSTEM_ONLINE stays true
        # while he is away from the desk, so `is_online` cannot answer this.
        self.owner_absent = owner_absent_fn or (lambda: False)
        self.is_running = True

    # -----------------------------------------------------------------------
    # Main daemon loop
    # -----------------------------------------------------------------------
    async def start(self) -> None:
        # Recover any task left mid-flight by a previous crash/restart.
        try:
            recovered = await asyncio.to_thread(task_queue.requeue_stuck_running)
            if recovered:
                print(f"[WORKER] Recovered {recovered} interrupted task(s) → re-queued.", flush=True)
        except Exception as e:
            print(f"[WORKER] Startup recovery skipped: {e}", flush=True)

        print("[WORKER] Overnight Worker Loop online. Standing by for queued goals.", flush=True)
        while self.is_running:
            try:
                task = await asyncio.to_thread(task_queue.claim_next_pending)
                if not task:
                    await asyncio.sleep(self.poll_interval)
                    continue
                await self._run_task(task)
            except asyncio.CancelledError:
                break
            except Exception as e:
                # The loop itself must NEVER die, even on an unexpected claim/IO error.
                print(f"[WORKER] Loop-level error (continuing): {e}", flush=True)
                traceback.print_exc()
                await asyncio.sleep(self.poll_interval)
        print("[WORKER] Overnight Worker Loop stopped.", flush=True)

    # -----------------------------------------------------------------------
    # Execute one task's action plan (fully sandboxed)
    # -----------------------------------------------------------------------
    async def _run_task(self, task: dict) -> None:
        tid = task["id"]
        title = task["title"]
        actions = task.get("actions") or []
        print(f"[WORKER] >> Task {tid}: '{title}' ({len(actions)} action(s))", flush=True)

        # Phase 4 item 5: the owner said "approve task <id>" → the step this task
        # PAUSED ON is authorised to run unattended (BLOCK never is).
        #
        # C1: that authorisation reaches step 0 and no further. The pause
        # persists `actions[paused_at:]`, so on a resume the approved step IS
        # actions[0]; anything CONFIRM-tier after it is a step he was never
        # shown, and it pauses again on its own terms.
        approved = bool(task.get("approved"))
        completion_sent = False   # exactly one task_done event per completed task

        try:
            await self._notify({"status": "task_started", "task_id": tid, "title": title})

            results: list[str] = []
            needs_confirm = False
            blocked = False
            paused_at: int | None = None

            for i, action in enumerate(actions):
                atype = str(action.get("action_type", "")).strip() or "unknown"
                tier = governance_manager.get_tier(atype)  # read-only; no pending-slot mutation
                # Phase 4 item 9: autopilot/GUI-driving actions are CONFIRM-class
                # for the UNATTENDED worker even though they stay AUTO for
                # interactive use — the worker must not drive the GUI alone.
                if tier == "AUTO" and atype in self._UNATTENDED_CONFIRM:
                    tier = "CONFIRM"

                if tier == "CONFIRM" and not (approved and i == 0):
                    # Phase 4 item 5: STOP here — running later steps around a
                    # skipped one would execute the plan out of order. The
                    # remaining steps are persisted so an approval resumes
                    # exactly here without re-running finished work.
                    needs_confirm = True
                    paused_at = i
                    results.append(
                        f"step {i + 1} [{atype}]: paused — needs your authorisation (CONFIRM tier)")
                    break

                if tier in ("AUTO", "CONFIRM"):
                    meta = None
                    try:
                        meta = await self.execute_fn(
                            action, True, None,
                            governance_bypass=(tier == "CONFIRM"),  # only reachable when approved
                        )
                        res = meta.get("result", meta) if isinstance(meta, dict) else meta
                    except Exception as ae:
                        # execute_with_retry already traps most failures, but be defensive.
                        traceback.print_exc()
                        res = f"action error: {type(ae).__name__}: {ae}"
                    results.append(f"step {i + 1} [{atype}]: {str(res)[:500]}")

                    # ── §1.1b: dynamic LLM self-correction ───────────────────
                    # If the step failed and a replanner is wired, feed
                    # {goal, failed_step, error} back to the brain for a NEW
                    # plan and retry — bounded, governance-gated, never crashes.
                    if self._is_step_failure(meta, res) and self.replan_fn is not None:
                        healed = await self._self_heal(title, action, res, results)
                        if healed is not None:
                            res = healed  # latest (recovered) result feeds the summary
                else:  # BLOCK or unknown → fail-safe skip
                    blocked = True
                    results.append(f"step {i + 1} [{atype}]: skipped — blocked by governance policy")

            summary = "\n".join(results) if results else "No actions were attached to this task."

            if needs_confirm:
                remaining = actions[paused_at:] if paused_at is not None else []
                await asyncio.to_thread(task_queue.set_remaining_actions, tid, remaining)
                # C1: an approval authorises one step. Whatever was granted for
                # the step just executed does not carry into this one.
                await asyncio.to_thread(task_queue.clear_approval, tid)
                await asyncio.to_thread(task_queue.mark_needs_confirmation, tid, summary)
                short = tid[:8]
                detail = self._confirm_detail(remaining[0] if remaining else None)
                await self._announce(
                    tid,
                    f"The task you queued needs your authorisation, Sir: {title}.\n\n"
                    f"{detail}\n\n"
                    f"Say 'approve task {short}' and I'll do exactly that, or "
                    f"'deny task {short}' to drop it.",
                    {"status": "task_needs_confirmation", "task_id": tid, "title": title,
                     "result": summary, "confirm_detail": detail},
                )
            elif blocked and not any("step" in r and "blocked" not in r for r in results):
                # Every step was blocked → treat as failed-by-policy.
                await asyncio.to_thread(task_queue.mark_failed, tid, summary)
                completion_sent = True
                publish_task_done(tid, title, False)   # ok=False: the rule ignores it
                await self._announce(
                    tid,
                    f"I couldn't action the queued task '{title}', Sir — it was blocked by policy.",
                    {"status": "task_failed", "task_id": tid, "title": title, "result": summary},
                )
            else:
                await asyncio.to_thread(task_queue.mark_done, tid, summary)
                completion_sent = True
                # With a bus the Orchestrator owns the desk line (via the proactive
                # task_done rule), so _announce must not speak it a second time.
                on_bus = publish_task_done(tid, title, True)
                await self._announce(
                    tid,
                    f"I've completed the task you queued, Sir: {title}.",
                    {"status": "task_done", "task_id": tid, "title": title, "result": summary},
                    desk_via_bus=on_bus,
                )
            print(f"[WORKER] [DONE] Task {tid} finished.", flush=True)

        except Exception as e:
            # Absolute backstop — a task crash is recorded, never propagated.
            tb = traceback.format_exc()
            print(f"[WORKER] [FAIL] Task {tid} crashed: {e}\n{tb}", flush=True)
            try:
                await asyncio.to_thread(task_queue.mark_failed, tid, f"{type(e).__name__}: {e}")
                await self._notify({"status": "task_failed", "task_id": tid, "title": title})
            except Exception:
                pass
            if not completion_sent:
                publish_task_done(tid, title, False)

    # -----------------------------------------------------------------------
    # What is actually being authorised (finding C1)
    # -----------------------------------------------------------------------
    #: Non-partner targets are elided at this length, with a count of what is
    #: hidden — the same shape finding 15 gave the desk's CONFIRM frame. A
    #: partner send is NEVER elided: those exact words are the thing he is
    #: approving.
    _DETAIL_CAP = 600

    @staticmethod
    def _confirm_detail(action) -> str:
        """One line the owner can act on, naming the step and its argument.

        The old ping named only the goal title, which for a partner send meant
        approving a recipient and a body he had never seen. Governance approves
        an action by TYPE and never inspects the ARGUMENT — so if the human
        approval is the control, the human has to be shown the argument.
        """
        if not isinstance(action, dict):
            return "I could not read the step that is waiting — check the task before approving it."
        atype = str(action.get("action_type", "")).strip() or "unknown"
        target = action.get("target")
        target = "" if target is None else str(target)

        if atype == "message_partner":
            # The verbatim read-back, from the module that owns it — the same
            # text the interactive path shows. A failure here must NOT quietly
            # degrade to "[message_partner]": fall through to the raw target,
            # which still carries the recipient and the exact words.
            try:
                from modules import partner_messaging, partner_registry
                name, body = partner_messaging.parse_target(target)
                res = partner_registry.resolve(name)
                display = res.display_name or name or "them"
                return partner_messaging.read_back(display, body, "Sir")
            except Exception as e:  # noqa: BLE001
                print(f"[WORKER] partner read-back failed, quoting raw: {e}", flush=True)

        if not target:
            return f"The step waiting on you is [{atype}], with no argument."
        shown = target
        if len(shown) > OvernightWorker._DETAIL_CAP:
            hidden = len(shown) - OvernightWorker._DETAIL_CAP
            shown = shown[:OvernightWorker._DETAIL_CAP] + f"… (+{hidden} more characters)"
        return f"The step waiting on you is [{atype}]:\n\n“{shown}”"

    # -----------------------------------------------------------------------
    # §1.1b — LLM self-correction
    # -----------------------------------------------------------------------
    @staticmethod
    def _is_step_failure(meta, res) -> bool:
        """A step counts as failed on a FAILED engine state or a failure string."""
        rs = str(res)
        if rs.startswith(("GOVERNANCE_BLOCKED:", "GOVERNANCE_CONFIRM:")):
            return True
        if isinstance(meta, dict) and meta.get("state") == "FAILED":
            return True
        low = rs.lower()
        return low.startswith(("action error", "action failed", "error:", "failed:"))

    async def _self_heal(self, goal: str, failed_action: dict, error, results: list) -> str | None:
        """Ask the brain for a new plan to overcome a failed step; retry it.

        Bounded by `max_heal_attempts`. Only AUTO-tier recovery actions are run
        unattended (governance preserved). Returns the last recovered result on
        success, or None if recovery couldn't be achieved.
        """
        step_desc = failed_action
        err = error
        for attempt in range(1, self.max_heal_attempts + 1):
            try:
                new_actions = await self.replan_fn(goal, step_desc, err)
            except Exception as e:
                print(f"[WORKER] self-heal replan error: {e}", flush=True)
                break
            if not new_actions:
                break
            results.append(f"  ↻ self-heal attempt {attempt}: replanned {len(new_actions)} action(s)")

            all_ok = True
            last_res = None
            for na in new_actions:
                natype = str(na.get("action_type", "")).strip() or "unknown"
                tier = governance_manager.get_tier(natype)
                if tier != "AUTO":
                    results.append(f"    [{natype}]: skipped during heal (tier {tier})")
                    all_ok = False
                    continue
                m = None
                try:
                    m = await self.execute_fn(na, True, None)
                    r = m.get("result", m) if isinstance(m, dict) else m
                except Exception as e:
                    r = f"action error: {type(e).__name__}: {e}"
                results.append(f"    [{natype}]: {str(r)[:300]}")
                if self._is_step_failure(m, r):
                    all_ok = False
                    step_desc, err = na, r   # carry the new failure forward for the next attempt
                else:
                    last_res = r

            if all_ok and last_res is not None:
                results.append(f"  ✅ self-heal succeeded on attempt {attempt}")
                return last_res

        results.append(f"  ✗ self-heal exhausted — step could not be recovered")
        return None

    # -----------------------------------------------------------------------
    # Report results queued while the user was away (called on wake)
    # -----------------------------------------------------------------------
    async def report_pending(self, user: str | None = None) -> None:
        """Surface any finished-but-unreported tasks. Safe to call on every wake.

        Phase 4 item 6: items are marked reported only AFTER a delivery leg
        actually succeeded (desk voice, or the owner's phone as fallback). A
        failed delivery leaves them queued for the next wake instead of
        silently swallowing the report forever.
        """
        try:
            items = await asyncio.to_thread(task_queue.get_unreported_finished, user)
        except Exception as e:
            print(f"[WORKER] report_pending lookup failed: {e}", flush=True)
            return
        if not items:
            return

        batch = items[:5]
        lines: list[str] = []
        for it in batch:
            status = it.get("status")
            t = it.get("title", "a task")
            if status == task_queue.DONE:
                lines.append(f"'{t}' — done")
            elif status == task_queue.NEEDS_CONFIRMATION:
                lines.append(f"'{t}' — awaiting your authorisation")
            else:
                lines.append(f"'{t}' — couldn't be completed")

        # Two results are read out; more are counted, and the HUD and the phone have the list.
        msg = "While you were away, Sir, I worked through the queue. " + "; ".join(lines) + "."
        said = msg if len(lines) <= 2 else _counted(batch)
        await self._notify({"status": "task_report", "count": len(items), "items": batch})

        delivered = shown = False
        try:
            if not self.owner_absent():
                shown = await self.speak(said) in _NOT_HEARD
                delivered = not shown
        except Exception as e:
            print(f"[WORKER] report_pending voice leg failed: {e}", flush=True)
        if shown:
            print("[WORKER] report_pending: not a moment to speak — on the HUD, and again on the next wake.",
                  flush=True)
            return
        if not delivered:
            delivered = await self._phone(msg)
        if not delivered:
            print("[WORKER] report_pending: no delivery leg succeeded — items stay queued for next wake.", flush=True)
            return
        for it in batch:
            try:
                await asyncio.to_thread(task_queue.mark_reported, it["id"])
            except Exception:
                pass

    # -----------------------------------------------------------------------
    # Internal helpers
    # -----------------------------------------------------------------------
    async def _notify(self, payload: dict) -> None:
        try:
            await self.broadcast(payload)
        except Exception:
            pass

    async def _phone(self, text: str) -> bool:
        """Phase 4 item 6: deliver a worker report to the owner's phone via the
        owner-notify fan-out. Returns delivery success; never raises."""
        try:
            from modules.owner_notify import send_to_phone
            return await send_to_phone(text)
        except Exception as e:
            print(f"[WORKER] phone leg failed: {e}", flush=True)
            return False

    async def _announce(self, tid: str, line: str, payload: dict, *,
                        desk_via_bus: bool = False) -> None:
        """HUD always; voice when the user is engaged, PHONE when they're away.
        The task is marked reported only after a leg actually delivered
        (Phase 4 item 6) — otherwise report_pending() re-surfaces it on wake.
        `desk_via_bus`: the completion went out on the bus, so the Orchestrator
        speaks it; the desk leg here is then counted delivered, not repeated.
        A line the Orchestrator only showed (a call, quiet hours) stays unreported:
        he is here, so his phone does not ring, and he hears it on the next wake."""
        await self._notify(payload)
        delivered = shown = False
        try:
            if self.is_online() and not self.owner_absent():
                if not desk_via_bus:
                    shown = await self.speak(line) in _NOT_HEARD
                delivered = not shown
        except Exception:
            pass
        if not delivered and not shown:
            delivered = await self._phone(line)
        if delivered:
            try:
                await asyncio.to_thread(task_queue.mark_reported, tid)
            except Exception:
                pass
