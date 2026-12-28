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
2c. A STEP ENDS (M4A). Every step has a time limit, so one that hangs costs its own task and
   not the queue. "Cancel" stops the step that is running, and a cancelled task stays
   cancelled whatever that step still returns. A step is written down before it runs and
   after it (modules/task_queue.py), so a restart repeats nothing that may have happened.
   What a thread was doing at that moment cannot be taken back; he is told so.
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
from modules.session_manager import engine_turn
from modules.task_control import LONG_TOOLS
from modules.tool_events import ToolFeed, carrying
from governance_manager import governance_manager

_MAYBE = " It may have taken effect already; I did not repeat it."
_INTERRUPTED = "A restart cut this off, and it may have happened already. "


class _Stopped(Exception):
    """The plan ends here. `how` is "cancelled" or "timed_out"."""

    def __init__(self, how: str, *, step: int = 0, atype: str = "") -> None:
        super().__init__(how)
        self.how, self.step, self.atype = how, step, atype
        self.limit, self.maybe = 0.0, False


def _forget(run: "asyncio.Future") -> None:
    """A step nobody waits for any more has no unhandled error."""
    if not run.cancelled():
        run.exception()


def publish_task_done(task_id, title, ok=True, *, bus=None) -> bool:
    """Tell the bus a queued task finished (WP-4.1 task-done source).

    Publishes ONE TOOL_RESULT {kind: "task_done", title, ok, task_id} that
    `ProactiveAgent._rule_task_done` turns into a TASK stimulus (it ignores
    ok=False, so a failure is never announced as done). Thread-safe, a silent
    no-op when no bus is running, never raises. Returns True when published.
    Every HUD client gets it, so behind a lock it does not say which task.
    """
    try:
        from modules import absence_lock
        if absence_lock.desk_locked():
            title = ""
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

    CANCEL_GRACE_S = 2.0        # for a step to clean up after itself
    BEAT_S = 2.0                # how often a card on the HUD moves by itself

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
        step_timeout_s: float = 90.0,
        long_step_timeout_s: float = 1800.0,   # LONG_TOOLS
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
        self.step_timeout_s, self.long_step_timeout_s = step_timeout_s, long_step_timeout_s
        self.is_running = True
        self._wake = asyncio.Event()             # there is work
        self._active: "str | None" = None        # the task that is running
        self._stop = asyncio.Event()             # ...and he has cancelled it

    # -----------------------------------------------------------------------
    # Main daemon loop
    # -----------------------------------------------------------------------
    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        task_queue.set_worker_hooks(
            work=lambda: loop.call_soon_threadsafe(self._wake.set),
            cancelled=lambda tid: loop.call_soon_threadsafe(self._on_cancel, tid))
        # Recover any task left mid-flight by a previous crash/restart.
        interrupted: list[dict] = []
        try:
            recovered = await asyncio.to_thread(task_queue.requeue_stuck_running)
            if recovered:
                print(f"[WORKER] Recovered {recovered} interrupted task(s).", flush=True)
            interrupted = [t for t in await asyncio.to_thread(task_queue.get_unreported_finished)
                           if t["step_state"] == task_queue.NEEDS_RECONFIRM]
        except Exception as e:
            print(f"[WORKER] Startup recovery skipped: {e}", flush=True)

        print("[WORKER] Overnight Worker Loop online. Standing by for queued goals.", flush=True)
        try:
            while self.is_running:
                try:
                    task = await asyncio.to_thread(task_queue.claim_next_pending)
                    if not task:
                        await self._idle()
                        while interrupted:               # not in the first second: his phone has to be up
                            await self._ask(interrupted.pop(0))
                        continue
                    await self._run_task(task)
                except asyncio.CancelledError:
                    break
                except Exception as e:
                    # The loop itself must NEVER die, even on an unexpected claim/IO error.
                    print(f"[WORKER] Loop-level error (continuing): {e}", flush=True)
                    traceback.print_exc()
                    await asyncio.sleep(self.poll_interval)
        finally:
            task_queue.set_worker_hooks()
        print("[WORKER] Overnight Worker Loop stopped.", flush=True)

    async def _idle(self) -> None:
        """Until there is work, or for one poll: a hook can be missed, the queue cannot."""
        try:
            await asyncio.wait_for(self._wake.wait(), self.poll_interval)
        except asyncio.TimeoutError:
            pass
        self._wake.clear()

    def _on_cancel(self, tid: str) -> None:
        if tid == self._active:
            self._stop.set()

    # -----------------------------------------------------------------------
    # One step, that can be stopped
    # -----------------------------------------------------------------------
    @classmethod
    def _tier(cls, atype: str) -> str:
        """Read-only; no pending-slot mutation. Phase 4 item 9: autopilot/GUI-driving actions
        are CONFIRM-class for the UNATTENDED worker even though they stay AUTO for
        interactive use — the worker must not drive the GUI alone."""
        tier = governance_manager.get_tier(atype)
        return "CONFIRM" if tier == "AUTO" and atype in cls._UNATTENDED_CONFIRM else tier

    async def _guarded(self, work, limit: float, feed: "ToolFeed | None" = None):
        """Await `work`: until it ends, until he cancels the task, or for `limit` seconds.

        The step is cancelled, and given a moment to clean up. If it ignores that, it is left
        behind and the queue goes on. A step in a thread cannot be cancelled at all, only
        asked (`feed.stop`), so what it was doing may still happen."""
        run, stop = asyncio.ensure_future(work), asyncio.ensure_future(self._stop.wait())
        how = ""
        try:
            await asyncio.wait_for(
                asyncio.wait({run, stop}, return_when=asyncio.FIRST_COMPLETED), limit)
            how = "cancelled" if self._stop.is_set() else ""
        except asyncio.TimeoutError:                     # ours: a step's own is in run.result()
            how = "timed_out"
        finally:
            stop.cancel()
            if how or not run.done():                    # not done and no reason: the desk shuts down
                if feed is not None:
                    feed.stop.set()
                run.cancel()
                run.add_done_callback(_forget)
        if how:
            if not run.done():
                await asyncio.wait({run}, timeout=self.CANCEL_GRACE_S)
            if not run.done():
                print("[WORKER] a step does not react to being cancelled; it is left behind.", flush=True)
            raise _Stopped(how)
        if run.cancelled():                              # not by us, and not a reason to stop the loop
            raise RuntimeError("the step was cancelled from inside")
        return run.result()

    async def _act(self, feed: ToolFeed, tid: str, index: int, action: dict, *, spend: bool = False):
        """One engine call, written down before it happens. `spend`: it uses up his approval."""
        atype = str(action.get("action_type", "")).strip() or "unknown"
        limit = self.long_step_timeout_s if atype in LONG_TOOLS else self.step_timeout_s
        began = False

        async def drive():
            nonlocal began
            with carrying(feed):
                feed.progress("waiting for the desk")
                async with engine_turn(atype):
                    if await asyncio.to_thread(task_queue.begin_step, tid, index, spend) is False:
                        raise _Stopped("cancelled")
                    began = True
                    feed.progress("working")
                    return await self.execute_fn(action, True, None, governance_bypass=spend)

        try:
            return await self._guarded(drive(), limit, feed)
        except _Stopped as s:
            s.limit, s.maybe = limit, began and atype not in task_queue.REPEAT_SAFE
            raise

    async def _step(self, tid: str, title: str, index: int, at: "tuple[int, int]", action: dict,
                    results: "list[str]", *, spend: bool) -> bool:
        """Run a step and say how it went, with a card on the HUD. Did it work?"""
        atype = str(action.get("action_type", "")).strip() or "unknown"
        feed = ToolFeed(atype, task_id=tid, step=at[0], steps=at[1]).start()
        beat = asyncio.ensure_future(self._beat(feed))
        status = "failed"
        try:
            meta = None
            try:
                meta = await self._act(feed, tid, index, action, spend=spend)
                res = meta.get("result", meta) if isinstance(meta, dict) else meta
            except _Stopped:
                raise
            except Exception as ae:
                # execute_with_retry already traps most failures, but be defensive.
                traceback.print_exc()
                res = f"action error: {type(ae).__name__}: {ae}"
            results.append(f"step {at[0]} [{atype}]: {str(res)[:500]}")

            # ── §1.1b: dynamic LLM self-correction ───────────────────
            # If the step failed and a replanner is wired, feed
            # {goal, failed_step, error} back to the brain for a NEW
            # plan and retry — bounded, governance-gated, never crashes.
            # A long tool has its own retries, and is not run a second time for this.
            worked = not self._is_step_failure(meta, res)
            if not worked and self.replan_fn is not None and atype not in LONG_TOOLS:
                feed.progress("finding another way")
                worked = await self._self_heal(title, action, res, results, feed, tid, index) is not None
            status = ("done" if worked else
                      "refused" if str(res).startswith("GOVERNANCE_") else "failed")
            return worked
        except _Stopped as s:
            status, s.step, s.atype = s.how, at[0], atype
            raise
        except asyncio.CancelledError:
            status = "cancelled"
            raise
        finally:
            beat.cancel()
            feed.result(status)

    async def _beat(self, feed: ToolFeed) -> None:
        while True:
            await asyncio.sleep(self.BEAT_S)
            feed.progress()

    # -----------------------------------------------------------------------
    # Execute one task's action plan (fully sandboxed)
    # -----------------------------------------------------------------------
    async def _run_task(self, task: dict) -> None:
        tid = task["id"]
        title = task["title"]
        actions = task.get("actions") or []
        # Where a restart, or an approval, picks the plan up again.
        start, base = int(task.get("done_steps") or 0), int(task.get("step_base") or 0)
        results: list[str] = [str(line) for line in task.get("step_log") or []]
        print(f"[WORKER] >> Task {tid}: '{title}' ({len(actions) - start} action(s))", flush=True)

        # Phase 4 item 5: the owner said "approve task <id>" → the step this task
        # PAUSED ON is authorised to run unattended (BLOCK never is).
        #
        # C1: that authorisation reaches the first step and no further. The pause
        # persists `actions[paused_at:]`, so on a resume the approved step IS
        # actions[0]; anything CONFIRM-tier after it is a step he was never
        # shown, and it pauses again on its own terms. And it is good for one run:
        # `begin_step` takes it away before the step does anything.
        approved = bool(task.get("approved"))
        completion_sent = False   # exactly one task_done event per completed task
        self._active, self._stop = tid, asyncio.Event()

        try:
            await self._notify({"status": "task_started", "task_id": tid, "title": title})

            needs_confirm = False
            blocked = False
            paused_at: int | None = None
            missed = 0

            for i in range(start, len(actions)):
                action, n = actions[i], base + i + 1
                atype = str(action.get("action_type", "")).strip() or "unknown"
                tier = self._tier(atype)

                if tier == "CONFIRM" and not (approved and i == start):
                    # Phase 4 item 5: STOP here — running later steps around a
                    # skipped one would execute the plan out of order. The
                    # remaining steps are persisted so an approval resumes
                    # exactly here without re-running finished work.
                    needs_confirm = True
                    paused_at = i
                    results.append(
                        f"step {n} [{atype}]: paused — needs your authorisation (CONFIRM tier)")
                    break

                if tier in ("AUTO", "CONFIRM"):
                    if not await self._step(tid, title, i, (n, base + len(actions)), action, results,
                                            spend=(tier == "CONFIRM")):  # only reachable when approved
                        missed += 1
                else:  # BLOCK or unknown → fail-safe skip
                    blocked = True
                    results.append(f"step {n} [{atype}]: skipped — blocked by governance policy")
                if await asyncio.to_thread(task_queue.finish_step, tid, i, results) is False:
                    raise _Stopped("cancelled", step=n, atype=atype)

            summary = "\n".join(results) if results else "No actions were attached to this task."

            if needs_confirm:
                remaining = actions[paused_at:] if paused_at is not None else []
                await asyncio.to_thread(task_queue.set_remaining_actions, tid, remaining)
                # C1: an approval authorises one step. Whatever was granted for
                # the step just executed does not carry into this one.
                await asyncio.to_thread(task_queue.clear_approval, tid)
                if await asyncio.to_thread(task_queue.mark_needs_confirmation, tid, summary) is False:
                    raise _Stopped("cancelled")
                await self._ask({"id": tid, "title": title, "actions": remaining})
            elif blocked and not any("step" in r and "blocked" not in r for r in results):
                # Every step was blocked → treat as failed-by-policy.
                if await asyncio.to_thread(task_queue.mark_failed, tid, summary) is False:
                    raise _Stopped("cancelled")
                completion_sent = True
                publish_task_done(tid, title, False)   # ok=False: the rule ignores it
                await self._announce(
                    tid,
                    f"I couldn't action the queued task '{title}', Sir — it was blocked by policy.",
                    {"status": "task_failed", "task_id": tid, "title": title},
                )
            elif missed:
                # It used to be reported as completed. "I've completed the build" about a
                # build that failed is the one thing he must not be told.
                if await asyncio.to_thread(task_queue.mark_failed, tid, summary) is False:
                    raise _Stopped("cancelled")
                completion_sent = True
                publish_task_done(tid, title, False)
                await self._announce(
                    tid,
                    f"The task you queued did not work out, Sir: {title}. "
                    + (f"{missed} of its {base + len(actions)} steps failed. " if base + len(actions) > 1 else "")
                    + "The details are on the HUD.",
                    {"status": "task_failed", "task_id": tid, "title": title},
                )
            else:
                if await asyncio.to_thread(task_queue.mark_done, tid, summary) is False:
                    raise _Stopped("cancelled")
                completion_sent = True
                # With a bus the Orchestrator owns the desk line (via the proactive
                # task_done rule), so _announce must not speak it a second time.
                on_bus = publish_task_done(tid, title, True)
                await self._announce(
                    tid,
                    f"I've completed the task you queued, Sir: {title}.",
                    {"status": "task_done", "task_id": tid, "title": title},
                    desk_via_bus=on_bus,
                )
            print(f"[WORKER] [DONE] Task {tid} finished.", flush=True)

        except _Stopped as s:
            await self._cut_off(tid, title, results, s)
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
        finally:
            self._active = None

    async def _cut_off(self, tid: str, title: str, results: "list[str]", s: _Stopped) -> None:
        """The plan ends in the middle: he cancelled it, or a step hung."""
        said = "timed out" if s.how == "timed_out" else "cancelled"
        took = f" after {s.limit:g} s" if s.how == "timed_out" else ""
        if s.step:
            results.append(f"step {s.step} [{s.atype}]: {said}{took}." + (_MAYBE if s.maybe else ""))
        summary = "\n".join(results) or said
        print(f"[WORKER] [STOP] Task {tid}: {said}{took}.", flush=True)
        if s.how == "cancelled" and await asyncio.to_thread(task_queue.note_cancelled, tid, summary) is not False:
            return                                       # the door he used has told him
        if await asyncio.to_thread(task_queue.mark_failed, tid, summary) is False:
            return                                       # cancelled in the same moment
        publish_task_done(tid, title, False)
        await self._announce(
            tid,
            f"I stopped the task you queued, Sir: {title}. Step {s.step} did not come back{took}."
            + (_MAYBE if s.maybe else ""),
            {"status": "task_failed", "task_id": tid, "title": title})

    async def _ask(self, task: dict) -> None:
        """He is asked about the step a task waits at, and told what it is."""
        tid, title, short = task["id"], task["title"], task["id"][:8]
        detail = self.waiting_step(task)
        await self._announce(
            tid,
            f"The task you queued needs your authorisation, Sir: {title}.\n\n"
            f"{detail}\n\n"
            f"Say 'approve task {short}' and I'll do exactly that, or "
            f"'deny task {short}' to drop it.",
            {"status": "task_needs_confirmation", "task_id": tid, "title": title,
             "confirm_detail": detail},
        )

    @staticmethod
    def waiting_step(task: dict) -> str:
        """What he is authorising. The voice reads this out too (modules/task_control.py)."""
        actions = task.get("actions") or [None]
        cut = task.get("step_state") == task_queue.NEEDS_RECONFIRM
        return (_INTERRUPTED if cut else "") + OvernightWorker._confirm_detail(actions[0])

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

    async def _self_heal(self, goal: str, failed_action: dict, error, results: list,
                         feed: ToolFeed, tid: str, index: int) -> str | None:
        """Ask the brain for a new plan to overcome a failed step; retry it.

        Bounded by `max_heal_attempts`. Only AUTO-tier recovery actions are run
        unattended (governance preserved). Returns the last recovered result on
        success, or None if recovery couldn't be achieved.
        """
        step_desc = failed_action
        err = error
        for attempt in range(1, self.max_heal_attempts + 1):
            try:
                new_actions = await self._guarded(self.replan_fn(goal, step_desc, err), self.step_timeout_s)
            except _Stopped as s:
                if s.how == "cancelled":
                    raise
                print("[WORKER] self-heal replan timed out", flush=True)
                break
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
                tier = self._tier(natype)
                if tier != "AUTO":
                    results.append(f"    [{natype}]: skipped during heal (tier {tier})")
                    all_ok = False
                    continue
                m = None
                try:
                    m = await self._act(feed, tid, index, na)
                    r = m.get("result", m) if isinstance(m, dict) else m
                except _Stopped:
                    raise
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
            elif it.get("step_state") == task_queue.NEEDS_RECONFIRM:
                lines.append(f"'{t}' — cut off by a restart, awaiting your authorisation")
            elif status == task_queue.NEEDS_CONFIRMATION:
                lines.append(f"'{t}' — awaiting your authorisation")
            else:
                lines.append(f"'{t}' — couldn't be completed")

        # Two results are read out; more are counted, and the HUD and the phone have the list.
        msg = "While you were away, Sir, I worked through the queue. " + "; ".join(lines) + "."
        said = msg if len(lines) <= 2 else _counted(batch)
        await self._notify({"status": "task_report", "count": len(items), "items": [
            {k: it.get(k) for k in ("id", "title", "status")} for it in batch]})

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
        """To the HUD: that something happened. What came of it is asked for (GET /api/tasks),
        and behind a lock not even the title is sent."""
        try:
            from modules import absence_lock
            if absence_lock.desk_locked():
                payload = {k: v for k, v in payload.items() if k in ("status", "task_id", "count")}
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
        if await self.tell(line, spoken=desk_via_bus):
            try:
                await asyncio.to_thread(task_queue.mark_reported, tid)
            except Exception:
                pass

    async def tell(self, line: str, *, spoken: bool = False) -> bool:
        """Aloud if he is here to hear it (through the Orchestrator: quiet hours, a call, a
        guest), on his phone if he is not. `spoken`: somebody says it already. Did he get it?"""
        delivered = shown = False
        try:
            if self.is_online() and not self.owner_absent():
                if not spoken:
                    shown = await self.speak(line) in _NOT_HEARD
                delivered = not shown
        except Exception:
            pass
        if not delivered and not shown:
            delivered = await self._phone(line)
        return delivered
