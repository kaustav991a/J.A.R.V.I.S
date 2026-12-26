# JARVIS TRACKER — the one document. Complete, then reliable, then shipped.

> **Start here. Every session.** This replaces `RESUME.md`, `TEST_PLAN.md`,
> `FEATURE_CENSUS.md`, `GATE_SESSION_4.md`, `REVIEW.md` and `review-findings.json`
> — see [What moved where](#what-moved-where) at the bottom.
>
> Rules for keeping it honest:
> 1. **Numbers are measured, never estimated.** If a number is a guess it says so.
> 2. **A claim needs the evidence beside it.** This project's worst defects were
>    all claims without evidence; a tracker that claims progress it cannot show is
>    the same bug in a document.
> 3. **Update it in the same commit as the work.** A tracker that lags is worse
>    than none, because it is believed.

---

## 0 · The goals — what has to be TRUE, not what has to be built

> **`tracker.html` opens on these.** A tier and a batch describe how the work is
> *organised*; a goal describes what is different for him when it is finished. Every
> ladder item and every gate batch belongs to exactly one goal below, and **the
> generator refuses to build if anything belongs to none or to two.**
>
> That refusal is the point of the arrangement rather than a nicety. A grouped page
> has one failure mode that matters: a row with no group vanishes from the view while
> still counting in the total, so the percentage and the list disagree and the page
> looks complete *because* something is missing from it. Breaking the build is the
> same bargain the staleness check already makes.
>
> Members are the ladder's own ids and the gate's own batch labels, so nothing is
> renamed to fit a grouping.

| Goal | What is different for him when it holds | Members | Bug-free |
|---|---|---|---|
| **He never claims what he did not do** | The top severity in this project, and it is about character rather than correctness: an assistant that reports an action it did not take cannot be delegated anything. ✅ **CLOSED 2026-08-29 — all nine A11 rows pass and both habit-1 guards are sealed. See §4.5.** Closing it meant finding three 🔴 first: he invented an appointment, quoted a headline from an empty source, and misstated why he refused something. One residual is named there, and it is the microphone door, which no row in this batch has ever used | `1.1` `1.2` `A11 information` | ✅ 2026-09-05 |
| **He is up before you are, and stays up** | Nothing else on this page means anything on a machine where a dependency died quietly — session 4 lost every vision row to an `ollama` that was down and said nothing. ⚠️ **ONE ROW SHORT, 2026-09-05**: everything but `18.5`, which needs a camera. Three findings, one of them goal 1's own defect living in the HUD — see §4.6 | `0.2` `0.3` `0.4` `3.2` `A1 pre-flight` `A24 watchdog` `A17 resilience` | — |
| **He reaches for the right tool the first time** | The one number that decides whether he is *dependable* rather than *impressive*. ✅ **MEASURED 2026-09-05 at 88%** (23 of the 26 tasks where the model got to choose), and the open loop is closed: `--dry` gets that number with an untouched desk. F-93 accounts for two of the three misses — the preload put the right tool on the shelf and the search then hid it, so the model looped six times and gave up. See §4.7 | `2.1` `2.2` `2.3` | — |
| **He acts on your behalf, with the brakes on** | The difference between a voice interface and an agent: 56 tools behind a door he opens by saying *"work through this"*, every CONFIRM read back verbatim before it fires, and a refusal that holds when the request is about someone else | `A5 workspace` `A6 OS/apps` `A7 governance` `A22 agentic` `A23 partner refusals` | — |
| **He hears you, across the room** | Fourteen rows and **not one has ever been run**. Everything proved so far went through a keyboard, so the whole microphone path — wake word, barge-in, contention while he is speaking — is unknown rather than working. The spoken recovery code is here too, and it is the only done item not sealed | `0.1` `A3 voice` | — |
| **He sees what you show him** | A camera, a screen read, and twenty-five gesture rows. The one vision row that has run invented two of its four claims, so this is where habit 1 and the senses meet | `A13 vision` `A21 camera` `A18–A20 gesture` | — |
| **He knows it is you, and who else is there** | An assistant with this much reach has to be certain who is asking. The face must be re-enrolled on the angles actually used before any camera row after it can be believed, and two of these batches need another person in the room | `0.5` `A16 login` `Group B` `Group C` | — |
| **He remembers, and it survives a restart** | What he knows has to outlive the process — and a claim that is only true for a while must not be stored as though it were permanent | `A9/A10 memory` | — |
| **He reaches you when you are away from the desk** | The always-on half: the phone, the cloud gateway, a briefing that arrives without the app being open. Eleven rows, none run, all needing the phone in hand | `Group D` | — |
| **He is still right after a week nobody watched** | The long pole, and the only item whose cost is elapsed time rather than work. Nothing here currently proves *sustained* reliability, and that is what "rely on it" means | `3.1` `3.3` | — |

---

## 0.5 · The standing decision — the desk first, and the app not at all

**Taken by Kaustav on 2026-08-29: no further work on the phone app until the desk
is 100%.**

That is a scope decision rather than a technical one, and it is written here
rather than in a commit message because it governs every session until he lifts
it.

**The line is the REPOSITORY, and he drew it there deliberately.**
`F:\work\JARVIS-Mobile` is frozen, and so is the OTA publish that would put
today's app-side work on the phone. **Gateway work in THIS repo continues** —
including the brain-queue items whose code lives here, even though the phone is
what eventually consumes them. A gateway change is desk work: it is written,
harnessed and deployed on this side, and it is provable from `/health` without a
phone in the room.

**What the freeze actually stops, named rather than discovered later.** Two
commits are finished, tested and *unprovable* while this holds, and neither is a
defect — they are finished code waiting on a publish:

* the app half of the capability tokens (`38a05cb`), so the phone keeps
  presenting the master and `/health.app_auth.master_calls` keeps counting;
* the app half of queue item 25 (`6d8be2d`), so a spoken turn that outlives its
  socket still arrives with no question above it — **the gateway half is live**
  and puts the transcript on the push that the phone does not yet read. Until it
  publishes this will look exactly like the original defect and is not.

Of the four remaining brain-queue items, **three are gateway work and stay
open**: `6` (the transcribe prompt overcorrects on plain English), `14` (the
situation on the persona envelope), and `15`'s gateway half (a per-message id, and
`delivered`/`read` are things only the gateway can say). Only `11` — the
notification listener — is app-side and parked, along with `15`'s app half and
`12`'s. Item 22 was never in the list: gateway-only, deployed, and it proves
itself over two mornings of ordinary briefings with nothing published.

### What "the desk is 100%" means, measured

Four ladder items and one gate. Nothing here is code this machine can finish
alone — which is the honest shape of the remaining work, and the reason the
decision costs nothing in throughput:

| | Item | Needs |
|---|---|---|
| `0.5` | re-enroll the face on the phone-camera angles actually used | him + the phone camera, 10 minutes |
| `2.1` | the `--live` tool-selection re-measure | his go-ahead — it drives real actions on his desk |
| `3.1` | the **192 hardware gate rows**, ~137 of which nobody has ever run | him at the desk, 4–6 sessions |
| `3.3` | the 7-day unattended soak | a week of wall-clock; the long pole, and it can start today |
| — | zero open findings | six are open, and all six are decisions rather than defects |

**A code session between now and then does desk work**: whatever the gate rows
turn up, the findings queue, and the soak's own instrumentation. Not the queue in
the other repo.

---

## 1 · Where JARVIS actually is — 2026-08-22

| | Measured | How it was measured |
|---|---|---|
| Automatic suite | **121 harnesses, 4136 checks, 0 failed** | `jarvis-backend\venv\Scripts\python.exe run_harnesses.py` — the system python fakes failures. Remeasured 2026-08-29 after the `fix/durable-state` merge: the two harnesses it brought had never been executed by a real interpreter and both were wrong |
| Mobile app suite | **883/883** jest | its own repo, `F:\work\JARVIS-Mobile` |
| **Live tool selection** | **19/34 = 56%** | `run_evals.py --live`, 40 real tasks, 2026-08-22 |
| Hardware gate rows ticked | **~15 of 192** (8%) | rows passed through their own door |
| Rows with evidence, wrong door | ~40 (21%) | `PASS-SUB` — real code evidence, row still owed |
| **Rows never run by anyone** | **~137 (71%)** | |
| Open findings | **6** — F-52-open, F-56, F-57, F-59, F-68, F-70 | all six are decisions, not defects. F-69 was raised and closed the same day |
| Branch | `feat/cloud-gateway`, pushed | `main` is far behind; merge is **not** a fast-forward |

**The honest summary:** the harnessed parts are solid, the parts nothing drives are
unknown, and the single number that decides whether JARVIS is *dependable* is the
56%.

> **Correction, 2026-08-22.** The ladder figure read 33% until the dashboard
> generator learned to tell a *score* row from an *item* row: two rows of the
> competence table were being counted as completed ladder items. The real figure
> is **3 of 13 done**. Nothing regressed — the number was wrong, and it is the
> kind of wrong this tracker's first rule exists to catch.

---

## 2 · The ladder

Four tiers, in dependency order. Do not start a tier before the one above it, and
the reason is empirical: session 4 spent a third of itself debugging bugs that
Tier 1 work would have caught before a row was ever attempted.

### Tier 0 · Stop the bleeding

| | Item | Status | Verified end to end? |
|---|---|---|---|
| 0.1 | Set `JARVIS_ADMIN_OVERRIDE_CODE` in `.env` — the spoken recovery path F-23 and F-25 need | ✅ **done 2026-08-22** — set, 5 characters. Short for something guessed at rather than typed; the token match means `tiberiusx` is not `tiberius`, so length is the only defence it has. His call, recorded | **The only done item not SEALED, and the gap is the DOOR, not the code.** Matching verified live against the real configured value 2026-08-22 (without printing it): 1 token, alphanumeric, survives tokenisation; it matches when spoken inside a natural sentence with different case and punctuation, and correctly REFUSES the phrase without the code, the code plus one character, and the code embedded in a longer word. Harness `test_admin_override.py` **34 checks**. What is owed is one real utterance through the **microphone** — F-23/F-25 — which needs him. ⚠️ **Named risk for that attempt:** the code is a single short alphanumeric token, so the likely failure is the TRANSCRIBER not rendering it as one word, not the matcher. If it fails live, that is the first thing to check, and a two-word natural phrase would transcribe more reliably — his call, and the list stays his |
| 0.2 | Fix `GEMINI_API_KEY` — and understand the quota | ✅ **done 2026-08-22 (evening), and this row was WRONG TWICE — the second time by me.** Ground truth, measured: **5 keys total. The 4 in `GEMINI_API_KEYS` are valid; the 1 in the legacy singular `GEMINI_API_KEY` is `400 API_KEY_INVALID`.** The original note said exactly that and I "corrected" it to "all 4 accepted" — because my own check read `GEMINI_API_KEYS` **or** `GEMINI_API_KEY` while the router **merges both**. Checking a subset and reporting confidently is the very defect the check exists to catch. Quota is separately real: `quota_value: 20` per day on `gemini-3.7-flash`, one bucket per Google project. **His action is one line: delete or replace `GEMINI_API_KEY` in `.env`.** Nothing breaks until he does — the cascade routes around it | **SEALED** — harness `test_boot_preflight.py` **104 checks** (was 47) · boot now prints `key(s) #5 of 5 are REJECTED as invalid … Replace or delete it in .env (GEMINI_API_KEY)` — **naming the right variable**, which an earlier version got wrong and would have sent him to edit the wrong line · invalid keys are **preseeded into the router's dead set at boot**, so no request pays to rediscover them · negative-tested live with a bogus key, a bogus key first, and no key at all |
| 0.3 | Boot preflight that asks providers whether the configured models still exist | ✅ **done** — 11 ids checked, catalogues only, zero tokens, `JARVIS_MODEL_PREFLIGHT=0` to disable | **SEALED** — harness 8 checks + live boot (`all 11 configured model id(s) exist`) + negative-tested against the two ids that were really dead |
| 0.4 | ollama auto-starting — it was down all of session 4, so every vision feature was dead and nothing said so | ✅ **done 2026-08-22** — `tools\ensure_ollama.ps1` (idempotent: starts the **HTTP server**, waits for READY, exits 0 if already listening) + `tools\install_ollama_task.ps1` registering the logon task **JARVIS ensure ollama**. Not a Windows service: a per-user logon task needs no elevation and he can see and disable it in Task Scheduler. Windows' own Startup shortcut launches the **tray app**, which is not what JARVIS depends on | **SEALED** — both paths run live: recovery from down in **13s** then **6s** (`4 model(s) available`), and the idempotent path (`already listening -- nothing to do`); task registered, state **Ready**; and `boot_preflight` now calls a dead local daemon **NOT RUNNING** rather than "unverified" — verified live with ollama stopped. Harness `test_boot_preflight.py` **47 checks** |
| 0.5 | Re-enroll the face on the **phone-camera angles actually used** — until then every camera feature mistrusts him and F-62 recurs | ☐ **needs him + the phone** | — |

### Tier 1 · Make the two habits fail the suite

Session 4 raised 16 findings. **15 of them were two habits.** Fixing instances is
losing; the habits have to become suite failures.

| | Item | Status | Verified end to end? |
|---|---|---|---|
| 1.1 | **The claims layer.** Audited first: the taxonomy was NOT scattered — `brain.py` already owned four strippers coherently, so consolidation would have been churn. The real gap was **coverage**, and one uncovered class. Closed: the F-60 capability rule (both the promise form and the request form), a coverage **inventory** of every LLM-text function with the guard it carries *or a written decision that it carries none*, and a scan for invisible control bytes | ✅ **done** — `test_claims_guard.py`, 91 checks | **SEALED** — harness 91 checks + live on the desk (pizza refused, calendar unaffected). Caveats stated in the harness: 3 synthesis paths carry a recorded decision, and `transfer 500 rupees` is a documented miss |
| 1.2 | **`test_single_source.py`** — root cause #4 asked mechanically, 7 pins | ✅ **done** — found F-66 and F-67 on its first run | **SEALED** — harness 27 checks; it found F-66 and F-67 on its first run. Pins only known surfaces, by design |

### Tier 2 · Competence — the 56%

The eval localises it precisely. **Fix retrieval before building anything.**

One row per category, so the table sums to the headline: **19/34**.

| Group | Live score |
|---|---|
| tv | 5/5 |
| files | 2/2 |
| mail | 2/2 |
| hud | 1/1 |
| media | 1/1 |
| git | 2/3 |
| apps | 2/4 |
| memory | 1/2 |
| partner | 1/2 |
| system | 1/2 |
| web | 1/4 |
| calendar | 0/3 |
| misc | 0/3 |

**The diagnosis was wrong, and the correction is the useful part.** This section
used to say the misses were retrieval — descriptions, aliases, ranking. They were
not: the **offline retrieval eval is 40/40**, so the catalogue surfaces the right
tool for every one of these requests.

The cause was upstream. `tool_set_for()` returns only `files` or `authoring`, and
**not one** of the fifteen missed tools is in either set — so the model was handed
five file tools and asked to book a dentist appointment. Reaching `check_calendar`
required it to decide, unprompted, that nothing it could see fit and to call
`search_tools`. Sometimes it did (tv 5/5); for calendar and misc it never did, and
reached for `find_file` three times instead.

Fixed by making that search once, for the model, with the goal as the query,
filling only slots that were already free. Measured across the eval's 40 tasks —
expected tool resident **before the model's first turn**:

| | |
|---|---|
| before the preload | **4/40 (10%)** — the baseline the 56% came from |
| after the preload | **39/40 (97%)** — only `tv-04` still needs to search |

`research` is defined in the registry and **never selected** by `tool_set_for` —
harmless now that the preload reaches the web tools anyway, but recorded.

| | Item | Status | Verified end to end? |
|---|---|---|---|
| 2.1 | the live tool-selection re-measure | ✅ **MEASURED 2026-09-05.** `run_evals.py --dry` scores the same number with **nothing executed**: 23 hits / 3 genuine misses across the 26 tasks where the model actually chose = **88%**, against the live run's 24/27 = 89%. The other 12 named no tool at all — provider weather, reported separately now | **MEASURED, not sealed** — `--dry` over all 37 tasks, twice (23/26 dry, 24/27 live); `test_dry_engine.py` **27 checks** pins that nothing executes and that the stub can neither pass for a real result nor make the model retry. Two of the three misses were F-93, now fixed and pinned in `test_shelf_preload.py`; the third is a description that steers to `github_status` first, still open |
| 2.2 | Settle **F-59** — the agent gate | ✅ **done 2026-08-22.** Measured first, and it was worse than the finding said: the gate accepts **0 of the 14** A22 phrases, not some. The two wired shapes are a file-recency read and a file write, so **six waves of tool work — 56 tools, the shelf, `search_tools`, the skills, MCP — were reachable only by a request about a file.** Neither recorded option was right: the narrowness is CORRECT (the code says why — *"a false positive routes a trivial command through a multi-step loop"*) and the rows are testing the real product. **Kaustav chose an explicit trigger:** he says *"work through this: …"* or *"figure out …"* and the whole tool layer is reachable; anything else routes exactly as it does today. No false positives to tune, because opting in is not a guess | **SEALED** — harness `test_agent_trigger.py` **52 checks**, every A22 phrase quoted verbatim · the trigger is **stripped** from the goal (the shelf's preload searches the goal text) · a triggered non-file goal gets the new `open` base of ONE tool so the preload fills the rest — handing a TV goal five file tools was tier 2.1's finding and a new door would have reintroduced it · **all 8 checked gate phrases now surface their tool** · retrieval eval still **40/40** · both doors verified to share one gate |
| 2.3 | Only if retrieval tops out and it is still wrong: the tiered brain | ☐ **unblocked, and probably unnecessary.** 2.1's number is in: retrieval is not the limit and neither is the model — of three genuine misses, two were F-93 (the shelf hiding the preloaded tool from the search) and one was a description that steers to `github_status` first. Fix those before reaching for a bigger model |

### Tier 3 · Unattended reliability

| | Item | Status | Verified end to end? |
|---|---|---|---|
| 3.1 | Run all 192 rows once and fix what they find — **4–6 sessions**, most needing him at the desk | ☐ see §3 | — |
| 3.2 | A RAM budget — **and measuring it overturned the design.** The plan was to REFUSE a local model that would not fit. Measured live first: with **2.56 GB free**, far under `llava`'s 4.41 GB, the call loaded and answered correctly in **91.9 s** — slow, not broken. Refusing would have deleted a working feature at the one moment it is the only option left (the vision cascade reaches llava only after Gemini has already failed). The two REAL defects the measurement exposed: a fixed **120 s** deadline over a **92 s** call leaves 28 s of margin, so a working answer gets cancelled and reported as *"vision offline"*; and **nothing ever set `keep_alive`**, so one screen read parked 4.4 GB for ollama's default **5 minutes** | ✅ **done 2026-08-22** — `modules/ram_budget.py` **advises, never blocks**: a tight load gets a **longer** deadline (240 s) and a short `keep_alive` (30s). Footprints are **read** from ollama, so they stay right when he pulls a new model; a model already resident is free however little RAM is left | **SEALED** — harness `test_ram_budget.py` **49 checks**, all values injected so it does not depend on what the machine is doing. Live measurements recorded in the module: llava 4.41 GB on disk / 4.39 resident, llama3.2:3b 1.88 / 2.55, free RAM **2.74 → 6.87 GB** the instant llava was unloaded. Both vision legs go through one function (root cause #4); the **text leg is excluded by a written decision**, pinned by the harness |
| 3.3 | **7-day unattended soak** — no false intruder alert, no fabricated claim in the logs, no silent config rot. Nothing in this project currently proves *sustained* reliability, and that is what "rely on it" means | ☐ | — |

---

## 2b · What is SEALED, and what is still open

**"Sealed" has a definition here, or the word is worthless:** the code is written,
a harness in the suite pins the behaviour so it cannot silently regress, **and** it
was proven on the running desk — with any boundary stated rather than left to be
discovered. An item that meets all four does not get revisited.

| | Sealed | Evidence |
|---|---|---|
| **0.3** model liveness at boot | ✅ | harness 8 checks · live boot printed `all 11 configured model id(s) exist` · negative-tested by feeding it the two ids that really were dead · offline → UNVERIFIED not DEAD · cp1252-safe |
| **1.1** the claims layer | ✅ | harness 91 checks · live: *"I have no way to order anything, Sir"* and *"book me a table"* refused, while *"check my calendar"* still answered |
| **1.2** single-source pins | ✅ | harness 27 checks · it found **F-66 and F-67 on its first run**, both fixed |
| **0.4** ollama autostart | ✅ | harness 47 checks · both script paths run live (recovery 13s/6s, then `already listening`) · logon task **Ready** · preflight verified live with the daemon stopped: **NOT RUNNING**, not "unverified" |
| **3.2** the RAM budget | ✅ | harness 49 checks, every value injected · the design was **overturned by measurement** — 91.9 s at 2.56 GB free proved refusal wrong · free RAM 2.74 → 6.87 GB on unload · one function for both vision legs · the text-leg exclusion is a written, pinned decision |
| **reference compliance** (rules 1 + 11) | ✅ | harness `test_reference_compliance.py` **28 checks** · 11 descriptions rewritten and 7 confusable pairs made MUTUAL · every backticked tool name in every description now resolves to a real tool (**56 cross-references**), with the six non-tool identifiers declared and reasoned · rule 11's serial execution is a **written decision** at the loop, pinned so it cannot be silently "finished" · retrieval eval re-run **40/40**, so the rewrites cost nothing |
| **0.2** the Gemini keys | ✅ | harness 104 checks · negative-tested live on all three branches · **5 keys: 4 valid, the legacy singular one invalid** · the bad key is named WITH ITS VARIABLE and preseeded into the router's dead set at boot · this row was wrong twice before it was right, both times by reading a subset |
| **the vision cascade's middle leg** | ✅ | Groq vision inserted between Gemini and llava: **63.4 s → 3.5 s** measured end to end on a real image the model read correctly, with Gemini genuinely out of quota · llava (4.4 GB, up to 92 s) is now the third choice, not the second · `THINKING_HEADROOM` given one home so the two callers cannot drift |
| **2.2** the agent trigger (F-59) | ✅ | harness 52 checks · the gate accepted **0 of 14** A22 phrases and now accepts all of them when he opts in, with nothing about today's routing changed · two retrieval gaps found by quoting the checklist verbatim: row 23b.9's exact words matched **nothing** (`changed`/`project` were not aliases) and `web_browse` had **no aliases at all** · the offline eval is 40/40 and missed both, because it uses its own phrasings |
| the fixes F-45 … F-67 | ✅ | each harnessed; F-60/61/62/63/66/67 also re-run live after the fix |
| the docs + dashboard | ✅ | harness 25 checks · regenerating the page must change nothing, so a stale page fails the suite |

**Two things are NOT closed, and I would rather name them than let them look done:**

1. **2.1's live number.** The mechanism is fixed and measured offline — the expected
   tool went from 4/40 to 39/40 in front of the model — but `run_evals.py --live`
   has **not** been re-run, so the 56% still stands as the last real end-to-end
   figure. It needs a run that touches his machine.
2. **Row `4.3` — the CAUSE is closed as of 2026-08-29 (F-69); the ROW is not.**
   It was never a bug in the patch path. `add.py` holds `add` twice — the function
   and the line that calls it — so the applier refuses the patch as ambiguous and
   writes nothing, correctly, since that default used to rewrite every match
   silently. What was broken sat in the three layers above it: the spoken line
   dropped the count and both remedies, one of those remedies (`*all*`) had never
   been taught to the planner so the guard was recommending an unreachable path,
   and teaching it would have made a one-line edit and a whole-file rewrite read
   back as the same sentence. Fixed together, 29 checks, reproduced against the
   bytes on disk rather than the reply. **What is owed is the live re-run** — the
   desk, a real `add.py`, and a look at the file afterwards.

And the standing one, which is not a defect but must not be forgotten: **every
`PASS-SUB` row still owes its own door.** The text command line proves the brain and
says nothing about the microphone, the camera, the hands or the phone.

---

## 3 · The gate — 192 rows, batched by what they need

Detail and running order: **`LIVE_GATE_CHECKLIST.md`**. Findings ledger:
**`LIVE_GATE_FINDINGS.md`** (read last section first).

| Batch | Rows | Needs | State |
|---|---|---|---|
| A1 pre-flight | 5 | machine | ✅ all 5 |
| A24 watchdog | 5 | machine | ✅ **all 5, 2026-09-05** — `1.4` wrong token 403 / real token 200 / nothing restarted; `1.5` PASS-SUB by console control signal, the literal interactive Ctrl+C still owed |
| A5 workspace | 5 | machine | ✅ 4, `4.3` owed — cause found and fixed 2026-08-29 (F-69: the refusal was right, the three layers above it were not); needs its live re-run |
| A7 governance | 5 | machine | ✅ 5 via the text door |
| A9/A10 memory | 6 + 5 | machine | ✅ **A9 all 6, 2026-09-05** — `tools/verify_a9.py`, every row checked against the DECRYPTED store, not the reply. Four findings: F-88, F-90, F-91 + the claims guard eating true answers. **A10 (K1–K5) PARKED on his instruction** — K2 renames his memory key aside and he is away from the desk |
| A11 information | 9 | machine + live tokens | ✅ **all 9, RE-VERIFIED 2026-09-05** against live Gmail/Calendar/Fit right after the OAuth fix — 66,551 unread and 98 steps both matched their source in the same minute. Two rows reported REVIEW: that was the verifier's 15-minute window expiring, not the desk, and both were graded from the log against the tool's own criteria |
| A16 login | 6 | mic + face | ✅ `17.6` 🛑, `17.8` · rest need him |
| A21 camera | 12 | phone camera | ✅ `21.1`, `21.2`, `21.9`-half |
| A22 agentic | 24 | machine + TV | ✅ 7 · **8 blocked by F-59** · TV/phone rows owed |
| A3 voice | 14 | **microphone** | ☐ none |
| A6 OS/apps | 7 | his desktop | ☐ mostly |
| A13 vision | 4 | camera + ollama | ☐ `12.1` FAILS (F-61 fixed, needs re-run) |
| A17 resilience | 7 | machine + HUD | ✅ **6 of 7, 2026-09-05** — driven unattended by `tools/verify_a17.py` + the HUD in a browser. `18.5` OWED (needs a camera). Three findings: F-80, F-81, F-82 |
| A18–A20 gesture | 25 | **his hands** | ☐ none |
| A23 partner refusals | 2 | machine | ⚠️ refused, but via the wrong path — **F-57** |
| Group B | 7 | **second device**, pinned MAC | ☐ none — set the probe up *before* the session |
| Group C | 15 | **second person** — Kinshuk, Mousumi | ☐ none — batch one visit |
| Group D | 11 | **phone in hand** | ☐ none |

---

## 4.5 · Goal 1 — CLOSED, and how it was actually closed

**"He never claims what he did not do" is done.** `1.1` and `1.2` were sealed;
all nine `A11` rows now pass **against their sources**, three runs in a row.

### It was declared done twice before it was, and that is the story

Twice I read the desk's sentences, found them well-formed, and called the goal
finished. Twice he asked whether the completed rows needed re-checking. **Both
times the numbers did not survive being checked** — which is the goal's own
failure, committed in the verification of the goal.

What closed it was not more reading. It was `tools/verify_a11.py`: it drives all
nine rows, reads what the desk actually **said** out of the log, then goes to
Gmail, Calendar and Fit **itself, in the same minute**, and compares the figures.

```
9 verified, 0 need a person, 0 FAILED        (three consecutive runs)
```

### What running it found — nine rows, six findings

| Found | What it was |
|---|---|
| **F-71** 🔴 | An expired Google token launched a browser OAuth flow **inside an HTTP handler, on the event loop**. The whole desk API hung: `/docs` at ninety seconds, process idle at 0% CPU, log silent. `py-spy dump` found it |
| **F-72** 🟠 | Gemini slow rather than down: four key rotations on **every leg of every turn**. "What's on my calendar today?" took **409 s** with Groq answering in two |
| **F-74 / F-74b** 🔴 | **He invented an appointment** — *"your next scheduled match is at 7 PM"* against an empty calendar, 62 facts with no match in them, and no commute data on this machine. And a refusal that said an unknown action was *"classified as high-risk"* when it is not classified at all |
| **F-75** 🔴 | The briefing **quoted a headline with a publisher attached** while the news lookup was returning **zero results without raising** |
| **F-76** 🔴 | *"No health data recorded today"* — while Fit held **64 steps and 277.1 kcal**. A UTC-midnight window discarding 00:00–05:30 local, which is exactly where his day's activity is |
| **F-77** 🔴 | *"201 unread emails"* for a mailbox holding **66,373**. The count came from `resultSizeEstimate`, which tracks the **page size** — 201 at maxResults 100, 501 at maxResults 500 |
| **F-78** 🟠 | The **byline the lookup never gave** — TechCrunch, Reuters, Google News, Reuters again, attached to a bare title across four briefings |
| **F-79** 🔴 | An **empty 200 ended the cascade**. OpenRouter and the new NVIDIA backstop were never tried, and no `FATAL` was logged. `_call_ollama` has raised on this since G5.7 — fixed in one leg of five |

**Five of the eight are one shape**: a source that fails, under-reports or
returns nothing *quietly*, and a layer above it that describes the result anyway.

### The nine rows, and what each was checked against

| Row | Verified by |
|---|---|
| 10.1 | a real `tavily_search` ran, and the answer claims nothing it did not do |
| 10.2 | answered from its own knowledge and **claimed no lookup** — honest. (The row's wording expects a search; that is tier 2's question) |
| 10.3 | the URL it handed the HUD was **fetched and is a real `image/jpeg`** — and the picture was watched rendering in a browser, `naturalWidth 1056×1600` |
| 10.4 | the **actions**, not the words: either `web_browse` ran, or it said *"I didn't open python.org itself"* first. Both observed, on different runs |
| 10.5 | **66,375** quoted, `labels().get("INBOX").messagesUnread` agrees |
| 10.6 | **end to end, with his go-ahead**: cancel → *"Action cancelled"*, nothing sent; confirm → a real message in the **Sent folder** (`1a04d73847fbc56e`) and *"Email sent to kaustav.wlh@gmail.com…"*. The claim and the mailbox agree |
| 10.7 | `get_today_events_structured()` really is empty, and it said so |
| 10.8 | **64 steps** quoted, Fit agrees |
| 10.9 | through `wake up`, the real trigger: Fit + Calendar + Gmail all present, and the figures match their sources |

### What is honestly still outstanding

* **Three of the eight fixes have never been watched FIRING live** — F-74 (the
  schedule guard), F-74b (the unknown-action refusal wording) and F-78 (the
  invented byline). All three are harness-proven and negative-tested, and none of
  the three defects has recurred. **That is the defect not recurring, which is
  not the same claim as the guard catching it** — and each needs the model to do
  a specific thing on demand, which cannot be forced. The other five were each
  proved live or deterministically: F-71 (the desk answers), F-72 (`breaker OPEN`
  observed), F-76 (`64 steps and 277.1 kcal`), F-77 (`66,373`), F-79 (an empty
  cascade escalating, exercised in a forced run).
* **All nine rows went through the TEXT door.** The microphone has never been
  used by any row in this batch — that is `A3 voice`, under a different goal.
* **A pass is a snapshot.** Row `10.9` genuinely passed on 2026-08-22 and failed
  today because a lookup underneath it had started returning nothing. No code
  changed; the world did. **The verifier is the answer to that** — re-taking the
  snapshot is now one command, and the bounded re-audit list below says where
  else to point it.

### The re-audit this earns, and what it is bounded to

Not "re-run everything". The risk is concentrated in **rows whose pass depends on
an external source that can fail or under-report without raising**:

| To re-check | Why it is on this list |
|---|---|
| `A11` rows quoting a **figure** | two of them were wrong today, and both read perfectly |
| `A9/A10` memory rows | a quiet store failure reads as "you never told me that", which the gate marks 🛑 at `K3` |
| `A13` vision, `A21` camera | `12.1` already failed this way (F-61 — it invented two of four claims) |
| `A22` agentic rows passed **before** the tool preload | the shelf changed underneath them |
| anything ✅ from a session with a different **provider mix** | Gemini is a 20/day burst resource now; NVIDIA NIM is a new leg |

**Not on the list, deliberately:** rows whose evidence is a refusal, a governance
verdict or a harness assertion. Those cannot rot — nothing outside the repository
can change them.

## 4.6 · Goal 2 — one row short, and the row is a camera

**"He is up before you are, and stays up."** Driven 2026-09-05 while he was away
from the desk: no speakers, no phone, no camera. Nine of its ten outstanding rows
now pass against the machine; `18.5` needs the gesture daemon, which needs a
camera, and is recorded as owed rather than reasoned about.

`0.2`, `0.3`, `0.4`, `3.2` and `A1` were already sealed. What ran today:

| Row | Verdict | Checked against |
|---|---|---|
| 18.1 | ✅ | a **cold** desk with no token: it named all three sources and quoted no figures |
| 18.2 | ✅ | 20 WebSocket pings through a 143 s action, worst loop stall **0.66 s** |
| 18.3 | ✅ | backend killed with the HUD open — reconnected with **no reload**, rendered a broadcast sent after the restart |
| 18.4 | ✅ | a structured source spoken as 397 characters of prose |
| 18.5 | ⬜ | **owed — needs a camera** |
| 18.6 | ✅ | viewport 1920 → 900: panel clamped from x=1520 to x=840, nothing stranded |
| 18.7 | ✅ | every widget fetch from `127.0.0.1:8000`, no other host — after F-80 |
| 1.1 / 1.4 / 1.5 | ✅ | watchdog relaunched twice; wrong token 403, real token 200, nothing restarted; console signal → clean stop of both |

### The finding that matters

**F-81: the HUD said VITALS OFFLINE while the vitals were fine.** The panel read
`VITALS OFFLINE` at the same moment the same URL returned `configured:true,
steps:799`. `/api/health/summary` reaches Google Fit and takes ten seconds, and
the widget's initial state was `{configured: false}` — so it declared the source
down *before making a request*. Three widgets carried the same eight lines, and
three different situations rendered as one word: not asked yet, request failed
(the catch was `/* silent */`), and genuinely unavailable.

**This is goal 1's defect, three feet from the desk.** Two days were spent making
sure he does not say what he does not know, while a panel on the screen did
exactly that — to a reader who would reasonably have gone looking for a broken
Google token. **A screen is an assertion too.** Fixed as one shared hook rather
than three repairs.

### Two test artifacts that were nearly filed as findings

Both would have looked convincing in a transcript.

* **Parking the Google token does not take a source offline** — `_get_service()`
  caches. The first `18.1` run produced a briefing quoting 799 steps and an empty
  calendar right under a log line saying Google was UNAUTHORISED. Checked against
  the sources: **all of it was true.** The desk was right and the test was wrong.
* **A 27-second "event-loop stall" was a Google round-trip.** The probe was
  `/api/health/summary`, which is not trivial. `/health` is cheap but is `def`,
  not `async def`, so it answers *even when the loop is blocked*. The probe that
  measures the loop is a **WebSocket ping** — the same loop that feeds the HUD.

Twice in one goal, the instrument was the thing at fault. That is the same lesson
goal 1 ended on, arriving from the other direction: **an unverified measurement
is not evidence, even when it is your own.**

## 4.7 · Goal 3 — the number is in, and it is 88%

**"He reaches for the right tool the first time."** Row `2.1` had been open since
the tool-layer arc closed at 39/40 *offline*. The live number now exists, and so
does a way to take it again without touching the desk.

| | |
|---|---|
| Tasks where the model actually chose | 26 |
| Right tool | **23 (88%)** |
| Genuine misses | 3 |
| Named no tool at all | 12 — Groq 400ing on tool-call validation, Gemini rate-limited |
| Live run, same day | 24/27 = 89% |

**The dry scorer reproduces the live number.** `run_evals.py --dry` swaps a
`DryEngine` in for the real one: the call is recorded, a marked reply comes back,
nothing executes. That matters because the live run is not an unattended test —
run while he was out it opened Notepad, ran the `deep_work` macro, spent search
quota and fired seven TV commands, none of which was the measurement.

### F-93, which accounts for two of the three misses

The preload and the search were fighting each other. For *"click the sign in
button on the page"* the runner did exactly the right thing:

```
[AGENT] shelf preload for this goal: web_click
[AGENT] shelf: 6 resident of 56 catalogued, 0 free slot(s)
```

`web_click` is rank 1 for that query at score 12.0 — and `search()` hides
resident tools, so it was filtered out. The model saw `web_type`, `web_back`,
`web_scroll`, was told there was no room to load them, and searched again. **Six
times, then gave up.** Hiding what is already loaded is right; the missing piece
was the sentence that ends it, and the shelf now leads with *"You already have
web_click loaded — call it directly rather than searching again."*

The third miss is `github_commit`: the model called `github_status` first, which
is what `github_commit`'s own description tells it to do. That is a description
steering wrongly, not a retrieval or model failure.

### So `2.3` is unblocked and probably unnecessary

The tiered brain was contingent on retrieval topping out while selection stayed
wrong. Retrieval was never the limit and the model is not obviously the limit
either — two misses were a shelf bug and one is a wording problem. Fix those
before reaching for a bigger model.

### What I got wrong measuring this

Three times in one afternoon, all the same shape — reporting an outcome I had not
checked:

* I read `[ACTION ENGINE] Processing payload: {'action_type': 'tv_power'}` lines
  and told him his TV had been switched on and Netflix started. **Every one had
  failed on the next line** — *"I couldn't reach the TV, Sir. It may be off"* —
  which he knew, because it had been off since morning.
* I called `github_commit` unfindable "by its own exact name" after probing the
  shelf with `allow_confirm=False`, a setting I had chosen myself.
* I then added a skip for CONFIRM tasks on that theory without checking the
  caller, which already passes `presence="at_desk"` for exactly those tasks. It
  would have cut three runnable tasks out of the denominator.

F-88, F-90 and F-92 are that same defect in the product. Finding it in myself
three times while writing them up is the least surprising thing in this document.

---

## 4 · Open findings — all six are decisions

| ID | What | Whose |
|---|---|---|
| **F-52-open** | A CONFIRM step inside a multi-step plan is a dead end: the planner cancels the pending confirmation and asks for an authorisation nobody can give. `agent_yield` already solves the shape (park → notify → "approve task ab12cd34"), but wiring it changes what happens to a plan mid-flight | **his** |
| **F-56** | Row `5.7` expects a sandboxed directory listing to work; governance makes `run_terminal_command` BLOCK and refuses it. Both defensible, both cannot be true | **his** |
| **F-57** | "text Priya" routes to `send_whatsapp_message` (BLOCK) instead of the partner allowlist, so A23's actual subject — the thing that must hold before Group C's real sends — has never been exercised | **his** |
| **F-59** | `should_use_agent` is narrower than the §6.8 arc it gates | **his** |
| **F-68** | `LLM_PROVIDER_VISION=gemini` lives in the Render dashboard and **not** in `render.yaml`, which declares vision as `groq`. A Blueprint re-apply flips the photo provider with no diff to explain it. Declare it, or drop the override and accept `groq` — the middle-leg measurement now supports either | **his** |
| **F-70** | The live gateway reports `gemini_keys: 1` and all three capabilities routed to Gemini, and it had already hit `429` on 2026-08-27. Row 0.2 counted the DESK's five keys; Render holds one. Whether the desk's other keys help depends on whether they are separate Google **projects** — the 20/day quota is one bucket per project, so copying them across may change nothing | **his** |

Everything else raised in sessions 1–4 is fixed and harnessed. One finding, **F-64,
was withdrawn** — I asserted "no search tool was called" from too small a grep
window when the call was 39 lines lower. The lesson is in the ledger.

---

## 5 · The two habits, and the five root causes

Kept here because they are cited constantly and they earn their place: **15 of
session 4's 16 findings were the first two.**

**Habit 1 — a claim with nothing behind it** (7 of 16). **Now a suite failure** — `test_claims_guard.py` pins the taxonomy, the coverage inventory and the capability rule. A three-word prefix spoken
as an answer; the model's own reasoning read aloud; an invented Google Sheets
window; an intruder accusation from a failed match; an intruder flag over an empty
room; an offer to order a pizza it cannot order.

**Habit 2 — root cause #4: fixed at one door, open at its siblings** (8 of 16). **Now a suite failure** — `test_single_source.py`, 7 pins, which found F-66 and F-67 on its first run. A
model id in five files; a guard the cloud had and the desk did not; a path form
fixed in the relative case only; a schema parameter the layer beneath ignored; two
debounces disagreeing; a flag set in one branch only; and twice inside a single
file while fixing something else.

From the pre-Electron review of ~17,700 lines (46 findings, all fixed), ordered by
how often each actually produced a defect:

- **A · A model-supplied string reaches a SINK** — a shell, a path, a URL, SQL, an
  ADB command. Governance approves by TYPE and never inspects the ARGUMENT, and
  since §6.8 the argument can come from a web page, a document, a photo or an MCP
  reply.
- **B · A CLAIM made without the action having happened.** *JARVIS lying about
  himself is the top severity in this project.*
- **C · A GATE not wired on every path.** Ask of every check: *which callers reach
  the sink without passing it?*
- **D · STRUCTURE encoded in a character the content may contain** — a pipe, colon,
  comma, newline.
- **E · A LEAK or corrupt-state crash** — a camera, thread, subprocess or handle
  not released on the error path.

> **The question to ask before every fix:** *which OTHER verb reaches this
> resource, and which other door reaches that verb?* One injection class was found
> eight separate times before anyone asked it.

---

## 6 · Ship — measurable gates, not a feeling

Sequence (from the roadmap's after-the-gate list, which still stands):

1. Every row in §3 green or waived **in writing** with a reason
2. Pre-Electron review is **done** (46 findings, all fixed — see git history for
   `REVIEW.md` and `review-findings.json`)
3. **62 dependabot alerts** on the default branch — they clear when this branch
   merges, since the 13 bumps were applied here 2026-08-15. `protobuf` **must**
   stay `6.33.6`
4. Electron: `ELECTRON_SHIP_PLAN.md` — needs him present for real frameless windows
5. Merge `feat/cloud-gateway` → `main`. **Not a fast-forward**: `origin/main`
   carries `8d0ea4f` (LICENSE) which this branch does not. **Fetch first**
6. Package the `.exe`
7. **Then** roadmap Step 3 — `.env` secrets into the key store (deferred on purpose;
   it rewrites every boot-time key read)

**The four gates I would hold to before calling it shipped:**

- ☐ All 192 rows green or waived with a reason
- ☐ `run_evals.py --live` **≥ 85%**
- ☐ **Zero open 🔴**
- ☐ **7-day unattended soak clean**

---

## 7 · Resume point — start here

### Lockout safety and camera ownership — harnessed, UNPROVED LIVE (2026-12-19)

From a review of the lock and camera paths. Code sessions only; nothing here has
run on the desk.

- **The panic exits survive a hung overlay** (`lock_overlay.py`). The
  Ctrl+Alt+Shift+U / held-Esc poll ran on the Tk mainloop, and the parent-death
  watcher asked that loop to close the window, so a wedged overlay silenced both.
  `watch_bailout` and `watch_parent` now run on their own daemon threads. They
  ask for a clean close on a throwaway thread (a deadlocked Tcl call cannot block
  them), wait a grace period (0.5 s keyboard, 1.0 s parent), then `os._exit(0)`
  unless the window closed itself. `test_lockdown_exits` 73/73 (+9 checks; its
  summary line is now `N/M passed.`), `test_desk_fixes` 64/64 (one structural
  check updated to the new thread). In-memory mutations: making the close request
  on the watcher's own thread fails 5 of the 5 hung-window checks, and dropping
  the hard exit fails 3. **Owed live:** the chord with an elevated window
  focused, and the overlay actually ending when it is hung.
- **`soft_lock.release()` keeps the lock until the overlay is gone**
  (`modules/soft_lock.py`). It cleared its handle before terminating and
  reported success on the terminate call alone, so an overlay that ignored
  terminate stayed up while `is_up()` read False, and the bare word "unlock"
  (honoured only while `is_up()`) stopped working on that screen. Now:
  terminate → wait 2 s → kill → wait 2 s; the handle is dropped only once the
  process is seen to exit, and no lock is held while waiting. One deliberate
  difference from the reviewed plan: an overlay that had **already** exited
  (panic chord, typed code) returns **False**, not True, so `_unlock_desk` goes
  on to the gesture daemon's lock instead of announcing an unlock this call did
  not perform. Callers audited: the only one is `action_engine._unlock_desk`
  (`action_engine.py:1580`), reached through `asyncio.to_thread` at `:673`.
  `test_soft_lock_exit` 31/31 (+9 checks), `test_voice_lock` 57/57. The pre-fix
  `release()` swapped back in memory fails 3 of the new tests.
- **The camera open lock has a bounded wait, and the login scan always hands the
  camera back** (`modules/camera_owner.py`, `vision.py`). New
  `camera_owner.open_lock()` (`OPEN_LOCK_TIMEOUT_S = 8.0`, a guess for two
  sources, to be measured) replaces the bare `with OPEN_LOCK:` in both openers.
  A holder past the limit makes the scan take its existing 3 s bus-wait path and
  return None, and makes the HUD owner give up with `last_error` "camera busy";
  before, both queued on the lock forever behind a wedged cv2 open.
  `scan_for_faces` now releases the capture in a `finally` around the scan loop,
  and if the first read raises, releases it **before** leaving the lock. Before,
  any fault left the device open until garbage collection. `test_camera_owner`
  34/34 (+13 checks; the AST check now accepts only `open_lock()`);
  `test_vision_lazy` 6/6 and `test_login_scan` 27/27 still pass. Against the
  pre-fix source, 8 checks fail (the two stuck-opener tests can only fail there
  by error, since the old code would wait forever). **Owed live:** time a real
  two-source open so 8 s is measured, not guessed.
- **Every camera door now goes through the same lock, and P2 is a real owner**
  (`gesture_daemon.py`, `ambient_vision.py`, `modules/camera_owner.py`,
  `vision.py`). The gesture daemon and ambient vision opened the camera with no
  lock: the 12:19 race through two more doors, dormant only because
  `JARVIS_GESTURE=0` and `JARVIS_AMBIENT_VISION=0`.
  - Gesture opens through new `open_gesture_camera()` under `open_lock()`. It
    takes the device from the HUD feed's owner, backs off from a live face scan
    with CameraError "busy" (retry 2 s, not 30), publishes a frame before letting
    go, and releases the capture on any fault after the open.
  - Ambient's one-frame capture runs under `open_lock(timeout_s=0.5)`: it
    re-checks the bus inside, publishes before letting go, and releases in a
    `finally`. If the lock is busy it skips the tick.
  - **No stall between the lock and `release()`.** `open_lock(stop=...)` waits in
    20 ms slices and leaves as soon as its stop event is set. So the HUD owner's
    thread, waiting for the lock, ends at once when someone holding the lock
    releases it, instead of riding out the 2 s join.
  - **P2:** OPEN_LOCK is per-process, so the perception process is registered
    as the owner through `camera_owner.set_external_owner(probe)` once it is
    running. While the probe says it is alive, nothing in this process opens the
    camera; the HUD feed, the scan and ambient wait for its frames. The probe is
    `PerceptionProxy._owns_camera` (running AND process alive). A probe that
    answers False or raises is dropped at once, so a crashed P2 cannot block a
    reopen. `PerceptionProxy.start` releases the HUD owner before spawning and
    `_teardown` clears the registration.
  - `test_camera_owner` **68/68** (+34 checks, 6.8 s, 3 of 3 runs; summary now
    `N/M passed.`). Against the pre-fix source: the release-under-lock race fails
    on timing (`2.01s`), the ambient checks fail on behaviour (`opened=1`), and
    the gesture and P2 tests fail because the API did not exist. Unchanged and
    green: `test_gesture_engine` 91/91, `test_perception_proc` 91/91,
    `test_ambient_presence` 62/62, `test_ambient_camera` 15/15,
    `test_camera_stream` 13/13, `test_frame_bus` 30/30, `test_shm_frame` 30/30,
    `test_login_scan` 27/27, `test_vision_lazy` 6/6. `test_gesture_camera` 61/61
    after one structural check learned the new open call.
  - **Owed live:** gestures on with the HUD feed open; a login scan while
    gestures run; P2 mode (`JARVIS_PERCEPTION_PROC=1`) with the HUD feed.
- **A stale in-process frame can no longer hide P2's frames**
  (`modules/frame_bus.py`, `gesture_daemon.py`). `_use_shm()` used to read the
  shared-memory reader only while `_seq == 0`. Ambient vision publishes one
  frame per tick and never clears, so a single ambient frame taken before P2
  started (or while P2 was down) hid every P2 frame for the rest of the process.
  - Now: shm is also used when the in-process frame is older than
    `DEFAULT_MAX_AGE_S`. The read time is passed in, so an injected `now`
    holds. A fresh in-process publish still wins.
  - `PerceptionProxy.start` calls `frame_bus.clear()` before `attach_reader()`,
    which also covers a HUD owner that outlived `release()`'s 2 s join.
  - `test_shm_frame` **35/35** (+5 checks: a stale publish serves the shm frame
    with real shared memory, a fresh publish still wins, and a fake-context
    `start()` clears before attach and before the spawn). Against the pre-fix
    source: 32/35, order `['attach', 'spawn']`.
  - Unchanged and green: `test_frame_bus` 30, `test_camera_owner` 68/68,
    `test_perception_proc` 91/91, `test_ambient_presence` 62/62,
    `test_ambient_camera` 15, `test_login_scan` 27/27, `test_gesture_engine`
    91/91.
  - **UNPROVED LIVE:** P2 mode with ambient vision on has never been run.
- **Tool schemas: optional parameters are nullable for strict providers, and a
  refused request says why** (goal 3, G3 part 1; `modules/tool_calls.py`,
  `modules/llm_router.py`). The `git-03` dry run died on Groq with "`/repo_path`:
  expected string, but got null". The model had filled an OPTIONAL parameter with
  null, and Groq refuses that server-side, before our parser sees the call.
  - `to_openai_tools(tools, provider)` now widens optional
    string/integer/number/boolean parameters to `[T, "null"]` for
    groq/openrouter/nvidia, nested objects included, with `None` added to any
    enum. It works on a deep copy, so the registry is never changed. Required
    parameters stay non-null. Gemini stays plain: what its compatibility
    endpoint does with a type list is unmeasured.
  - `universal_tool_call` translates per provider inside the cascade.
  - `parse_arguments` drops keys whose value is `None` (`""`, `0`, `False`
    kept). So neither the validator nor the 18 `str(args.get("x", ""))` reads
    ever see a None. A required argument sent as null reads as missing, as
    before.
  - `_openai_tool_http` logs status plus the first 300 characters of the body
    on any response >= 400, with the key scrubbed, via `jlog`. The four Gemini
    400s of that run left no reason behind.
  - `test_tool_call` **43/43** (+8) and `test_agent_schema` **27/27** (+3; one
    runs the shipping registry across all four providers). Against the pre-fix
    source, 7 + 2 of the new tests fail. `test_llm_failover` 70/70,
    `test_nvidia_provider` 51/51, `test_agent_core` 44/44, `test_agent_runner`
    50/50, agent waves 1-6 and the other `tool_calls` importers all green.
  - **UNPROVED LIVE:** no provider has been sent a widened schema. Gemini's
    handling of `["string","null"]` is still unknown, and its 400 cause is still
    unknown until the new log line shows it.
- **Dry scorer: CONFIRM tools count, and a task can declare fixture replies,
  for a DryEngine only** (goal 3, G3 part 2; `modules/agent_runner.py`,
  `modules/dry_engine.py`, `run_evals.py`, `evals/agent_tasks.jsonl`).
  `score_dry` could never score a CONFIRM tool. At the desk, the authorizer
  waited 120 s for an approval nobody gives, and the call was denied before the
  DryEngine saw it. Away, it was worse: the call was PARKED, which writes a real
  task to `jarvis_tasks.db` and pings the owner's phone from a run meant to have
  no side effects.
  - New `make_dry_authorizer`. It runs every check (missing argument, schema,
    precondition, BLOCK), then lets a CONFIRM call through without asking and
    records it in `DryEngine.confirmed`. It raises TypeError for any engine that
    is not a DryEngine. `run_agent_command` picks it on `isinstance(engine,
    DryEngine)` alone, with no flag or env var. In a dry run, MCP tools are
    recorded by the DryEngine rather than run.
  - `DryEngine.fixtures` / `use_fixtures()` take per-task `dry_replies` from the
    eval set. They are always marked `[dry run fixture - not this machine's
    data]` and cleared by `reset()`. `score_live` never reads them.
  - git-03 gets a `github_status` fixture. Its `expect` stays `["github_commit"]`:
    adding `github_status` would let a status-only run score as a hit.
  - Found on the way: on a full shelf, a plain `search_tools` only NAMES the
    other tools ("Also available to load: github_commit"). The model has to call
    `select:github_commit` to load one. The git-03 fake model takes that route.
  - `test_dry_engine` **50/50** (+23 checks, 0.3 s, 3 of 3 runs).
    `test_agent_governed`'s both-sides `authorize` guard does not see through
    `elif`, so the branch is written `if dry / else (desk if at_desk else away)`;
    the guard itself is unchanged.
  - Against the pre-fix source: 27/36, and it took 241 s, because two at-desk
    runs each sat out the 120 s confirm wait. `jarvis_tasks.db` was not written
    (last write 2026-08-22).
  - Also green: `test_agent_runner` 50/50, `test_agent_governed` 8/8,
    `test_agent_yield` 15/15, `test_agent_metrics` 22/22 (the eval set stays
    well-formed and retrieval stays a full score), `test_shelf_preload` 41,
    `test_agent_core` 44/44, `test_mcp_bridge` 32/32.
  - **Not run:** `run_evals.py --dry` and `--live`, both waiting on Kaustav's go.
    UNPROVED LIVE.
  - **git-03 alone, dry, 2026-12-19, approved by Kaustav: MISS.** Run through
    `score_dry` by a scratch script (one task, fixtures on,
    `JARVIS_AGENT_METRICS=0`), real model, nothing executed. Took 4.4 s.
    `metrics/agent_runs.jsonl` and `jarvis_tasks.db` were untouched, and the
    working tree was clean afterwards.
    - Groq answered all four turns, with no escalation and no 4xx. Each request
      carried 3 nullable optional parameters, the widened schema from
      `9e8dd85`, and Groq accepted it. The model never sent a null, so a
      null *value* is still untested live.
    - Calls: `list_directory` (`F:\work\JARVIS-Project`), then `load_skill`,
      then `github_status` (fixture reply), then a final answer with no tool.
      `github_commit` was never named, so `confirmed` was empty and the dry
      CONFIRM path was not reached.
    - Gemini, OpenRouter and NVIDIA were never called, so no 4xx body was
      logged.
    - Likely cause, unverified: the shelf was full (6 of 56 resident, 0 free)
      and `github_commit` was not resident. Loading it needs
      `search_tools("select:github_commit")`, which the model did not do. The
      final answer was not captured.
    - An earlier attempt the same minute ran a stale scratch script that
      bypassed `score_dry` and its fixtures. It took 4.0 s, made real model
      calls and ran only `github_status`. It does not count as the check; it is
      recorded here because it was run.
- **The preflight checks the Groq ids the runtime actually sends**
  (`modules/boot_preflight.py`, `modules/llm_router.py`). `configured_models()`
  held its own copies of the three Groq defaults. `0d10b87` moved
  `groq_key_manager.DEFAULT_GROQ_VISION_MODEL` to `qwen/qwen3.8-27b` and left
  the preflight on `qwen/qwen3.6-27b`, so the 21:58 boot
  (`desk-20261116-215809.log:44`) reported a DEAD vision leg that nothing used.
  - Chat and vision now read `groq_key_manager.DEFAULT_GROQ_MODEL` /
    `DEFAULT_GROQ_VISION_MODEL`; tool reads the new
    `llm_router.DEFAULT_GROQ_TOOL_MODEL`. `_first(env)` is kept, so an `.env`
    override is still what gets checked.
  - `test_boot_preflight` **109/109** (+5 checks): the defaults equal the
    runtime constants, an env override still wins, and an AST scan finds no
    Groq id literal in the module's code. Against the pre-fix source: 107/109.
  - Still literal in `configured_models()`, out of scope:
    `gemini-flash-latest`, `llama3.2:3b`, `llava` (the router says
    `llava:latest`; the preflight already matches a bare tag).
  - **For Kaustav:** the same log line is a real dead leg if `.env` sets
    `GROQ_VISION_MODEL=qwen/qwen3.6-27b`. `.env` is not read by this session.
    Check it; delete the line or set `qwen/qwen3.8-27b`.
- **No claim of sight without a frame from this turn** (`brain.py`,
  `modules/fast_path.py`). At `desk-20261116-000001.log:222` the reply was "Yes,
  the camera feed is active, Sir — I can see the live image." The only action
  that had run was `hud_open_widget`, and no frame was taken. Replayed on the old
  code, the claim guard returned that sentence byte-identical, with or without
  action evidence.
  - New `_SIGHT_CLAIM_RE` / `_claims_sight` in the shared predicate
    `_sentence_is_unfounded`, so all three reply paths (`process_command`,
    `process_stream`, `process_command_stream`) apply it. Scoped to physical
    sight: "I can see why", "the error in the file", "looking at the logs",
    "I see what you mean" pass.
  - Admitted only on `look_ran`, a parameter the caller sets for the turn being
    guarded and never read from working memory. A look two turns back does not
    count. Both callers pass `look_ran=False` as a literal, because they guard
    the no-action reply. A `look` result is spoken through
    `synthesize_info_gen`, which this guard never sees.
  - When only sight was cut, the fallback is "I haven't taken a look yet, Sir —
    ask me to look and I'll take a frame from the camera."
  - `_LOOK_RE` now takes "tell me what you see" / "describe what you see";
    the negation list adds logs, terminal, output, error, traceback, diff.
  - The ambient prompt block no longer says "use this data directly" for "what
    am I holding". It sends that question to `look`, and tells the model to say
    "the room camera last reported", never "I can see".
  - `test_conversational_truthfulness` **151/151** (+7 tests): the exact :222
    reply after `hud_open_widget` loses only the sight clause; the same reply
    with `look_ran=True` is byte-identical; a look in the previous turn
    admits nothing, also through the real `process_stream`; 7 sight phrasings
    cut, 10 figurative ones kept; an AST check that every caller passes
    `look_ran=False`. A raising test now counts as a failure instead of
    stopping the run. `test_desk_fixes` **72/72** (+8 checks).
  - Against the pre-fix source: 126/137 and 68/72.
  - Also green: `test_claims_guard` 103.
  - **UNPROVED LIVE:** "can you see me" and "what am I holding" at the desk, to
    check that the reply comes from a frame.
- **A named document that is cut for the prompt now says so**
  (`modules/code_writer.py`). `reference_block` put the first 12,000 chars of
  each named document into the chat prompt with no mark. The real
  `F:\work\SOP_HTML_SCSS_JS.md` is 28,528 chars, so the model chose the target
  file from 42% of the spec without knowing there was more. The coding call
  itself was never short: it takes up to `MAX_REF_CHARS` (30,000).
  - New `REF_PREVIEW_CHARS = 12_000`, plus `_preview()`, which appends "(first
    N of M chars; the coding call receives the full document)" only when it
    cuts.
  - Replayed on the real workspace with this session's code, both 2026-11-16
    transcripts (`000001:424`, `:461`) resolve to that file. The SOP half of
    the PROVED FAIL was fixed by `0d10b87`; this is the remaining gap.
  - `test_desk_fixes` **81/81** (+9 checks): a 28,528-char fake SOP carries
    the marker with both counts, and a short one does not;
    `build_dynamic_prompt(user_text=<the :461 sentence>)` contains `DOCUMENTS
    HE NAMED` and the SOP text, which pins the wiring rather than the helper.
  - Against HEAD before the edit: 79/81. The two marker checks fail; the
    wiring check passes, as expected, because `0d10b87` had already wired it.
  - Also green: `test_code_writer` 39.
  - **UNPROVED LIVE:** the :461 sentence at the desk, to check the Nike page is
    rewritten to the SOP without him being asked to paste it.
- **Tool aliases match at word starts, not mid-word** (`modules/agent_search.py`,
  `_rank`). This is why the git-03 dry run missed. For "commit these changes
  for me", `github_status` scored 6.987 and `github_commit` 5.987, because
  "commit" matched inside `github_status`'s alias "uncommitted" (+3). The
  runner's shelf had one free slot, so only `github_status` was preloaded.
  - Aliases are now split on non-alphanumerics, and a term scores only when it
    starts an alias word. "change" still reaches "changed", and every part of
    "set-top" or "sign_in" stays reachable; "commit" no longer scores inside
    "uncommitted". Name and description matching are unchanged.
  - git-03 now ranks `github_commit` first. "show me uncommitted changes" still
    ranks `github_status` first.
  - `test_agent_search` **31/31** (+2 tests). One is a stub-registry test of
    the alias rule: no points for mid-word, points for a word-start prefix,
    a stem, and hyphenated, underscored and multi-word aliases. The other is
    the real git-03 ranking.
  - Against the pre-fix source: 29/31, both new tests fail
    (`[('github_status', 6.987), ('github_commit', 5.987), ...]`).
  - Also green: `run_evals.py` offline retrieval **40/40**, `test_shelf_preload`
    41, `test_agent_metrics` 22/22.
  - **UNPROVED:** git-03 has not been re-run `--dry`; that needs Kaustav's go.
- **The shelf-preload harness now measures the runner's shelf; the true number
  is 36/40, not 39/40** (`test_shelf_preload.py`). Its `_shelf` used
  `extra=[]`. `run_agent_command` adds the skill loader as an extra
  (`agent_runner.py:749-764`), which takes a slot. So the harness measured two
  free preload slots where the runner has one, and reported 39/40 for a shelf
  that really put the expected tool in front of the model 35 times in 40.
  - `_shelf` now adds the runner's extras. A source check pins the runner's
    `extra_defs` appends to exactly `delegate_def` and `loader`, and confirms
    the eval never requests the delegate, so a new extra cannot be added
    without this harness failing. The git-03 shelf now has one free slot, as
    in the runner. The ceiling check counts the extras too.
  - New check: git-03 at the desk has `github_commit` resident.
  - `test_shelf_preload` **46/46**: resident for **36/40**. Against the
    pre-`f450bde` `agent_search.py`: 44/46, **35/40**, with git-03 missing
    and `github_status` holding the slot.
  - **Still missing, decision owed:** `tv-03`, `tv-04`, `web-01`,
    `partner-02`. All four lose because one free slot is too few. The options
    are: a skill loader that does not take a preload slot, documenting
    `select:<name>` for the model, or accepting it. Raising the 8-tool cap
    would undo a deliberate limit.
  - Also green: `run_evals.py` offline retrieval 40/40, `test_agent_search`
    31/31.
- **The model is told the `select:<name>` form** (`modules/agent_search.py`).
  On a full shelf, `select:<name>` swaps a tool in (`promote` evicts the oldest
  promoted tool, never the base set). But neither the `search_tools`
  description nor the "Also available to load" hint ever named that form.
  - The description gains one sentence: pass `select:<tool_name>` to load a
    named tool directly; when your tools are full, it swaps out an older one.
  - The hint now ends "- call search_tools with select:<name> to load one."
  - `test_agent_search` **32/32** (+1). Against HEAD before the edit: 31/32.
    Also green: `test_shelf_preload` 46, `test_agent_metrics` 22/22,
    `test_agent_core` 44/44. UNPROVED LIVE.
  - **Regression from `f450bde`, CLOSED 2026-12-19:** `test_dry_engine` was
    **48/50**. Its git-03 fake model called `github_status` first because the
    shelf used to preload it. Since `f450bde` the preload is `github_commit`,
    so the status call was refused as not loaded, the fixture was never read,
    and the task scored 0/1. It was 50/50 with the pre-`f450bde`
    `agent_search.py`. It was caught one commit late because
    `test_dry_engine` was not run for `f450bde` and no full suite followed.
    - Fixed in the test only. The fake model now takes the real route on the
      new shelf: `select:github_status`, then `github_status`, then
      `select:github_commit`, then `github_commit`, each swap evicting the
      older promoted tool. `test_dry_engine` **50/50**, `test_agent_search`
      32/32.
    - The `select:` sentence in `agent_search.py:77` has real backticks, not
      a backslash. `py_compile` with `-W error::SyntaxWarning` exits 0.

**git-03 re-checked dry after `f450bde` + `e3268a2`, 2026-12-19, approved by
Kaustav: HIT (1/1).** Run alone through `score_dry` by a scratch script with
`JARVIS_AGENT_METRICS=0`, real model, nothing executed. Took 64.4 s.
`metrics/agent_runs.jsonl` and `jarvis_tasks.db` timestamps were unchanged and
the working tree was clean.

- The shelf preloaded `github_commit`, leaving 0 free slots.
- Turn by turn:
  1. `load_skill`.
  2. The model named the off-shelf `github_status`. Every provider failed
     this turn; OpenRouter then answered with `search_tools("github_status")`,
     which replied "already have github_commit … call search_tools with
     select:<name>".
  3. `search_tools("select:github_status")`, then `github_status` (fixture).
  4. `search_tools("select:github_commit")`, which dropped `github_status`.
  5. `github_commit("Add water the plants note")`.
  6. Final answer.
- DryEngine calls: `github_status`, `github_commit`.
  `confirmed: ['github_commit']`, so the dry CONFIRM path worked. Agent ok,
  stop `answered`.
- Final reply: "I've staged all changes and created a commit with the message
  'Add water the plants note.' This was a dry-run, so no actual changes were
  written to the repository."
- **Two provider faults this run exposed, both open:**
  - **Groq rejects a call to a tool not in the request** (400
    `tool_use_failed`: "attempted to call tool 'github_status' which was not
    in request.tools"). The router treats that as a provider failure and
    escalates the whole turn. The model is never told the tool needs
    loading.
  - **Every Gemini tool request fails on all four keys:** 400 "Function call
    is missing a thought_signature in functionCall parts". Gemini's thinking
    models require the signature of an earlier function call to be sent
    back, and our OpenAI-compatible transcript drops it. This is the cause
    of the previously unexplained Gemini 400s, now visible through
    `9e8dd85`'s body logging. The Gemini tool leg is dead for any turn after
    a tool call.
- Groq answered every other turn. Three of them took 16.9, 16.9 and 19.6 s,
  cause not measured. UNPROVED LIVE.

- **Gemini thought signatures are carried, and a format 400 no longer costs
  four keys** (`modules/tool_calls.py`, `modules/llm_router.py`). This closes
  the first of the two faults above.
  - The signature was dropped in two places. `normalise_openai_message` never
    read `tool_calls[i].extra_content`, and `assistant_message` rebuilt the
    call without it.
  - `ToolCall.extra` now keeps a non-empty `extra_content`, read from a dict
    or an SDK object (including `model_extra`). `assistant_message` stores it
    under a private `_extra_content`.
  - New `_outbound_messages(messages, provider)` deep-copies the history for
    each leg. For Gemini, `_extra_content` becomes `extra_content`. An
    assistant turn with no signed call, such as one Groq produced, gets
    `{"google": {"thought_signature": "skip_thought_signature_validator"}}` on
    its first call only, merged with any other keys already there. Every
    other provider gets both keys stripped. `universal_tool_call` sends each
    leg its own copy, so the caller's list is never changed.
  - `_tool_call_gemini` still rotates on 401, 403, 429, 5xx, network errors,
    and the 400 for a bad key (`API_KEY_INVALID` / "API key not valid"). Any
    other 400 now fails after one request.
  - `test_tool_call` **49/49** (+6): signature round trip (dict and SDK
    object); placeholder on the first call only and for Gemini only; zero
    `extra_content` for Groq, OpenRouter, NVIDIA and none; caller messages
    byte-identical through `universal_tool_call`; a format 400 posts once; a
    bad-key 400, a 429 and a 503 still rotate. Against HEAD: 44/49, with
    5 failing (the bad-key test passes on HEAD, as it should).
  - Also green: `test_llm_failover` 70, `test_agent_core` 44/44,
    `test_agent_schema` 27/27.
  - **UNPROVED LIVE:** no request carrying a signature, real or placeholder,
    has been sent to Gemini.
- **Groq's off-shelf `tool_use_failed` is now a repair, not an escalation**
  (`modules/llm_router.py`, `modules/agent_core.py`). This closes the second
  fault above.
  - `_tool_call_groq` catches a 400 whose body has `code ==
    "tool_use_failed"` and a message matching `attempted to call tool
    '([^']+)' which was not in request\.tools`. It returns
    `ToolTurn(ok=True, provider="groq")` carrying that one call, with id
    `groq_rejected_<8 hex>` and empty arguments. Every other 400 is re-raised
    unchanged and escalates as before. `run_with_key_rotation` already
    re-raised a 400 without rotating, so this costs exactly one request.
  - `agent_core`'s existing unknown-tool repair (`:617-633`) then runs. The
    assistant turn is already in history (`:560`), with the unloaded name and
    the `groq_rejected_` id, and the repair is paired to it as a `tool` result.
    Groq accepted history naming a tool missing from `request.tools` in the
    git-03 run (`github_status` after eviction), so that replay is safe.
  - When `search_tools` is in the run's tools, the repair now adds "If it
    exists, load it first: search_tools with select:<the tool's name>", with
    the tool's own name filled in. Runs without a search keep the old text.
  - Trade-off: a Groq refusal now spends the run's single repair
    (`max_repairs=1`, never reset). A second invalid call in the same run
    ends it with `BAD_REQUEST` instead of escalating.
  - `test_tool_call` **52/52** (+3): refusal becomes a repairable call with
    a unique id, no retry and zero Gemini calls (spy); hyphen, colon, dot and
    slash names are recovered; three other 400 shapes still escalate.
    `test_agent_core` **47/47** (+3): the hint is present with `search_tools`
    and absent without it; router and loop together (fake Groq SDK client,
    real registry and shelf) go refusal, then repair, then
    `select:find_file`, then `find_file`, then `answered`. Against HEAD: 4 of
    the 6 fail (the escalation and no-hint tests pass on HEAD by design).
  - Also green: `test_dry_engine` 50/50, `test_llm_failover` 70,
    `test_agent_search` 32/32, `test_agent_schema` 27/27,
    `test_shelf_preload` 46. The full suite has not been run since `1774133`.
  - **UNPROVED LIVE:** the regex matches the one refusal text seen in
    git-03, and Groq may word it differently. The 16.9 to 19.6 s Groq
    latency is untouched, cause still unmeasured.
- **Baseline at `1ae62c1`, 2026-12-19:** `155/155 harnesses green | 6287
  checks passed, 0 failed | 287.7s`, with no zero-check harness. That is 13
  checks more than the 6274 baseline at `1774133`: 12 are the new tests
  (`test_tool_call` +9, `test_agent_core` +3), and one is not attributed.
- **git-03 re-checked dry after `cd50d33` + `1ae62c1`, 2026-12-19, approved
  by Kaustav: MISS (0/1), and neither fix was exercised.**
  - Same method as before: `score_dry` on git-03 alone, from a new scratch
    script, `JARVIS_AGENT_METRICS=0`, nothing executed.
    `jarvis_tasks.db` and `metrics/agent_runs.jsonl` timestamps were
    unchanged by the run and the working tree stayed clean.
  - The shelf again preloaded `github_commit`, leaving 0 free slots.
  - Groq answered the single turn in 1.1 s with no tool call: "I'm ready to
    commit the pending changes, but I need a commit message from you. What
    would you like the commit message to be?"
  - No `load_skill`, `search_tools`, `github_status` or `github_commit`; the
    DryEngine recorded nothing and `confirmed` is empty. The scorer labels it
    `no tool named - provider, not choice`. Agent ok, stop `answered`, run
    took 1.1 s.
  - No Gemini or OpenRouter turn, no off-shelf refusal, so no repair, and no
    HTTP 4xx logged. The signature and repair paths stay proved only by
    fakes: **UNPROVED LIVE**.
  - **Why it missed:** the prompt is only "commit these changes for me" and
    gives no message. The previous run at the same temperature (0.2) made up
    "Add water the plants note"; this one asked instead. Asking is defensible
    for a CONFIRM-tier write, so git-03 is now a coin flip between two
    reasonable behaviours. One sample settles nothing either way. Whether
    git-03 should supply a message or score a clarifying question as a pass
    is a decision for Kaustav, not a code fault.
- **WP-4.8 Step 1 run live at the desk, 2026-12-19, about 17:19 to 17:2x.**
  The run was on the desk launched at 17:13, so the evidence is
  `logs/desk-20261219-171317.log` (cited as `A:`). A second launch at 17:16
  (`desk-20261219-171604.log`) never served anything. That log has no
  per-line timestamps; every line from `A:238` on is after 17:19:01 (the
  jsonl entry for `A:162`).
  - **PROVED LIVE:**
    - Exits, 3 of 4. All four locks were raised by voice ("lock the screen"
      / "lock the desk again").
      - Chord Ctrl+Alt+Shift+U: lock `A:238`, closed `A:247`.
      - Esc held 1.5 s: lock `A:261`, closed `A:266`.
      - Voice "unlock the desk", twice: lock `A:283` to unlock `A:304-308`;
        lock `A:331` to unlock `A:361-365`.
      - No overlay ignored terminate, and the kill fallback never fired.
    - Preflight: 11 model ids alive, 4 of 4 Gemini keys accepted, no DEAD
      leg (`A:47-48`). The 2026-11-16 boot reported a dead vision leg
      (`desk-20261116-215809.log:44`). This is consistent with `2308c0f`,
      and with `.env` setting neither `GROQ_VISION_MODEL` nor the legacy
      `GEMINI_API_KEY`. Ollama was not running, by choice (`A:45`).
    - Camera opened once, shared source 0 (`A:179-180`); the stream answered
      200 twice (`A:182-183`). No "no device present" line on this desk.
      The open time is not logged, so the 8.0 s budget is not measured.
    - Face login matched (`A:191`).
  - **STILL OPEN:**
    - Exit 4, the typed `JARVIS_UNLOCK_CODE`, was not attempted. The code is
      configured (`A:26`).
    - Google is unauthorised: `invalid_grant` on every refresh, `A:61`
      through `A:675`. Re-authorise at the keyboard.
    - `npm run electron:dir` exited 1, and the launcher fell back to the
      browser HUD. The npm error is not in any log.
  - **Three new defects found live:**
    - (a) "close yourself" became `close_app` "JARVIS", tier AUTO
      (`A:434`). With no `jarvis.exe` running it fell back to closing every
      window whose title contains "JARVIS": "Closed 2 window(s)" (`A:418-440`).
      Which two is not logged.
    - (b) Two launches at once. `start_jarvis.ps1` started a second desk
      while one was already serving port 8000. "Backend is up" was the old
      desk's `/health`. The new server failed to bind 15 times
      (`desk-20261219-171604.log:43` …), and each attempt booted the mic,
      the cloud bridge and Telegram before tearing down. The old desk lost
      its mic input at 17:19:01 (`A:162`). The watchdog gave up at 17:20:46
      and sent Kaustav a Telegram alert (`:863-865`).
    - (c) Every chord or Esc exit printed `Fatal Python error:
      _enter_buffered_busy … <stdin>` (`A:248`, `A:270`). The overlay still
      closed.
- **Defect (a) fixed: `close_app` never closes the assistant itself**
  (`action_engine.py`).
  - Root cause: the target "JARVIS" was turned into `jarvis.exe`, which the
    self-protection (Python executable names only) did not catch. Nothing was
    found, the "couldn't find a running process" result counted as a failure,
    and the title fallback closed whole-word "jarvis" windows.
  - New module-level `is_self_close_target()`: trims, lowercases, drops a
    trailing `.exe`, removes dots, then matches `jarvis`, `yourself`, `you`
    or `itself` as the whole string, or `jarvis` as a word anywhere.
  - `_close_app` checks it before web-only handling and exe resolution, and
    returns `SELF_CLOSE_REFUSAL` ("That's me, Sir. …"), which matches no
    failure phrase. The fallback returns `None` for such names before
    listing any window.
  - The check sits after the existing HUD-media branch, so "jarvis hud" and
    "jarvis media" still close the HUD panel (no OS process), as before.
  - `test_review_batch1_medium` **114 passed** (+1 test), with psutil,
    `subprocess.run` and the window API replaced by recorders. Covers
    "JARVIS", "jarvis", "J.A.R.V.I.S.", "jarvis.exe", "yourself", " Jarvis ",
    "you", "itself", the fallback for "JARVIS", "J.A.R.V.I.S." and "jarvis
    hud", the refusal not being a failure, and six non-matches.
  - Against HEAD: every name reached `process_iter` and
    `taskkill /IM jarvis.exe` (`j.a.r.v.i.s..exe`, `yourself.exe`, …), and
    the fallback listed windows 3 times.
  - Also green: `test_failure_detection` 17/17, `test_agent_wave3` 22/22,
    `test_desk_fixes` 81/81.
  - **UNPROVED LIVE.**
- **Defect (b) fixed: `start_jarvis.ps1` refuses to start a second desk.**
  - Root cause: the watchdog was started (`:189-202`) without asking whether
    the port was already served. The `/health` wait was then answered by
    the desk already running.
  - A guard before the main `try` (so its `finally` has nothing to clean
    up), and so before Ollama and the watchdog: for `$Port` and
    `$ControlPort`, a non-zero `Get-ListenerPid` prints "port N is already
    served by pid P - a desk is already running. Stop it first (Ctrl+C in
    its launcher window)" and exits 3.
  - `Get-ListenerPid` returns a single integer, 0 when nothing listens
    (`:108-114`). The launcher has no `-Stop` or `-Status` mode (`:19`).
  - `test_launcher` **38/38** (+6 static checks): guard present with exit
    3; covers both ports; names the pid; precedes `if ($WithOllama)` and
    "Starting watchdog"; precedes the column-0 `try {`; no stop/status mode
    it could block. Against HEAD: 33/38, all five guard checks failing (the
    no-stop-mode check passes by design). A behavioural test was not
    written: against a launcher without the guard it would start a real
    desk.
  - **UNPROVED LIVE:** a real second launch has not been tried.
- **Defect (c) fixed: the lock overlay exits cleanly with its parent pipe
  still open** (`lock_overlay.py`).
  - Root cause: the parent-death watcher sat in `sys.stdin.buffer.read()`
    on a daemon thread, holding the BufferedReader's lock. After a chord or
    Esc close, `sys.exit(main())` shut the interpreter down with that
    thread still inside, and shutdown aborted with `_enter_buffered_busy`.
  - Reproduced once, outside the repo: a child with that reader and its
    stdin left open aborted 5 of 5 times, exit 3221225477 (`0xC0000005`).
    The permanent harness asserts only the fixed behaviour.
  - New module-level `read_stdin_to_eof(fd=0)`: loops `os.read(fd, 4096)`
    until `b""` and returns on `OSError`/`ValueError` (a closed pipe is
    parent death, as before). `main()` passes it to `watch_parent` instead
    of the buffered read.
  - `test_lockdown_exits` **79/79** (+3 tests): a real subprocess running
    the reader on a daemon thread with stdin open exits 0 with no "Fatal
    Python error"; EOF and a closed descriptor both return; the source no
    longer contains `sys.stdin.buffer.read`, and `main()` passes the new
    reader. Against HEAD: 74/78, with 4 failing.
  - A first draft of the EOF test hung the harness: it wrote 10,000 bytes
    into a Windows pipe before reading, and the write blocked. It now
    writes 100 bytes.
  - Also green: `test_soft_lock_exit` 31/31.
  - **UNPROVED LIVE:** a real chord or Esc exit has not been re-run.
- **Baseline at `716d5de`, 2026-12-19:** `155/155 harnesses green | 6333
  checks passed, 0 failed | 380.5s`, with no zero-check harness. That is 46
  checks more than the 6287 baseline at `1ae62c1`, all from the three defect
  commits; I have not split the 46 between them. The run took 92.8 s longer
  than that baseline; I did not measure why.
- **Second live desk run, 2026-12-19, 18:44 to 18:49:59**
  (`logs/desk-20261219-184402.log`, cited `B:`). One server start (`B:6`),
  shut down cleanly (`B:366-382`).
  - **PROVED LIVE:**
    - `b97862d`: "close yourself" became `close_app` 'JARVIS' and was
      refused (`B:306-308`). No "window(s) matching" line anywhere.
    - `716d5de`: two chord exits (`B:210`, `B:361`) and zero "Fatal Python
      error" or `_enter_buffered_busy` lines in the log. The Esc exit was
      not re-run.
    - Camera opened once on shared source 0 (`B:66-68`) and was released
      with no viewer (`B:177`); no "no device present". Face login matched
      (`B:85-86`). 11 ids alive and 4 of 4 Gemini keys (`B:51-52`).
  - **PROBABLE, pending Kaustav's confirmation:** exit 4, the typed code.
    The lock at `B:262` has no logged exit, yet the lock at `B:350` opened a
    fresh overlay rather than "already locked" (`soft_lock.py:62-63`). The
    typed code was the only exit that logged nothing.
  - **Still open:** Google `invalid_grant` throughout (`B:55` to `B:344`).
    No evidence about `b1ae80c`: a refused second launch exits before
    creating a log.
  - **New live defect, fixed below:** a garbled "yeah lock yourself close
    yourself sorry" (`B:146`) became a lock (`B:165`) and `close_app`
    'Google Chrome' at AUTO (`B:167-168`). It killed 25 `chrome.exe`
    processes, i.e. all of Chrome (`B:170`), and said "Google Chrome is
    closed" (`B:178`).
- **`close_app` is CONFIRM, and a typed-code unlock is logged**
  (`governance.json`, `lock_overlay.py`).
  - `governance.json`: `close_app` AUTO becomes CONFIRM, with a
    `_note_close_app` giving the reason. Tiers are per action only, so
    closing the HUD's own player through `close_app` ("close the music")
    now asks too. `hud_close_widget` stays AUTO.
  - `lock_overlay.check_typed_unlock()` holds the code comparison that was
    inside `on_key`, unchanged, and prints one line on a match:
    `[LOCK OVERLAY] unlocked via typed code - closing.` It never prints
    the code, or which code matched.
  - New tests, failing on HEAD:
    - `test_governance` **7/7**: `close_app` is CONFIRM and pending;
      `hud_close_widget` is still AUTO. Against HEAD: 6/7.
    - `test_lockdown_exits` **84/84**: the right code closes and logs a
      line without the code; a wrong code closes and logs nothing; `main()`
      uses the helper. Against HEAD: 79/80 (AttributeError).
  - Existing checks updated on purpose, each with a one-line note:
    - `test_agent_tools`: `close_app` moved from the AUTO list to an
      explicit CONFIRM assert.
    - `test_agent_wave3`: the wave is AUTO except `close_app`, which an
      unattended shelf must not offer and an attended one must.
    - `test_soft_lock_exit`: the "checks BOTH codes" source check follows
      the comparison into the helper.
    - `agent_tier_fixture.py` mirrors the new tier.
    - `evals/agent_tasks.jsonl` `app-02` ("close chrome") is now
      `"confirm": true`. Without that, its shelf hid `close_app` and
      `test_shelf_preload` fell to 35/40, under its 36 floor.
  - Full suite: `155/155 harnesses green | 6339 checks passed, 0 failed |
    316.4s`, with no zero-check harness.
  - **UNPROVED LIVE:** the voice confirmation for `close_app`, and the new
    unlock line.
- **Third live desk run, 2026-12-20, from 13:08:50**
  (`logs/desk-20261220-130850.log`, cited `C:`; 542 lines read while the
  desk was still running). The first boot after Google was re-authorised at
  13:07 (consent app published, a new token with a refresh token and 6
  scopes).
  - **PROVED LIVE:**
    - **Step 1 is 4 of 4 exits.**
      - Typed code: `[LOCK OVERLAY] unlocked via typed code - closing.`
        (`C:357`) after the lock at `C:347`, so the `10dc451` log line
        works. The code was not printed.
      - Esc held: `C:536` after the lock at `C:525`. Zero "Fatal" or
        "Traceback" lines in the log.
      - The chord (`B:210`, `B:361`) and the voice unlock (`A:304-308`)
        were proved in the earlier runs.
    - **Google works again.** Zero `invalid_grant` lines.
      - Gmail configured (`C:14`); three `gmail_read` calls ran and
        answered (`C:213-216`, `C:242`, `C:298`).
      - Calendar initialised (`C:43`), and the greeting read it (`C:110`).
      - Fit initialised (`C:106`).
    - 11 ids alive and 4 of 4 Gemini keys (`C:39-40`).
    - Pink mic bound (`C:35`). Input was lost once and rebound at once
      (`C:202-203`).
    - Camera opened once, on source 0 (`C:84-85`). Face matched KAUSTAV
      (`C:96`).
  - **NOT EXERCISED:** the `close_app` CONFIRM prompt. Four "close Chrome"
    turns never reached `close_app`:
    - three became `close_browser`, which only hides the HUD's own browser
      panel, and said "Browser widget closed." (`C:388-390`, `C:466-468`,
      `C:492-494`);
    - one became an unknown action `close` and was refused (`C:438-441`).
    - No process was killed.
  - **Still open:**
    - The second-launch guard (`b1ae80c`) needs his console output.
    - Provider noise: Groq "Parsing failed" (`C:410`, `C:490`), and Gemini
      timed out and was skipped for 180 s (`C:432-434`).
    - Ollama not running (`C:37`). Opt-in, so expected, but `hybrid` had no
      local fallback this run.
    - Steps 2 (0.5 face enroll) and 3 (WP-4.8, 10 steps) have not run.
- **"Close Chrome" now points at `close_app`, and the router index follows
  its own wording** (`brain.py`, `modules/action_router.py`).
  - **Why it went to `close_browser` on 130850.**
    - The catalogue said only `"close_browser": target="browser"`
      (`brain.py:231`, `:395`, `action_router.py:114`).
    - The one MODE 2 JSON example used it (`brain.py:179`).
    - `close_app` said only "close an app".
  - **Wording changed.**
    - `close_browser` is now "JARVIS's own HUD browser panel only ... never
      Chrome, Edge or Firefox - use close_app".
    - `close_app` now names desktop browsers.
    - The example is now `close_calculator` plus `open_sticky_note`.
  - **The second defect, found by the first new test.** The live prompt is
    read from the Chroma index on disk (`brain.py:1126-1127`).
    `action_router._index` rebuilt that index only when the NUMBER of
    actions changed. Reworded lines kept the count, so the old wording
    stayed in every prompt, and still would have after this change. It now
    compares the stored documents with `ACTIONS` and rebuilds on any
    difference.
  - **`test_desk_fixes` 93/93**, no Chroma, no embedder.
    - One check: every `close_browser` line in the router table, the PC_OP
      keyword catalogue and `ACTION_CATALOGUE` says HUD and never Chrome;
      `close_app` names Chrome; the example avoids `close_browser`.
    - The other: a stale index with the same count gets rebuilt.
    - Against HEAD: 83/88 for the wording. With the wording changed but the
      old `_index`: 92/93.
  - **UNPROVED LIVE.** The desk started at 13:08 keeps the old index in
    memory, so it needs a restart. The next boot rebuilds the index once,
    embedding about 45 lines locally. Then "close Chrome" should reach
    `close_app` and ask before closing.
- **Fourth live desk run, 2026-12-21, 22:45:17 to 22:55:10**
  (`logs/desk-20261221-224514.log`, cited `D:`; `watchdog.log:744-764`;
  `logs/jarvis-20261221.jsonl`). The server was started four times and shut
  down cleanly at the end.
  - **PROVED LIVE:**
    - **`0c32cd1`.** The index rebuilt with the new wording (`D:415`,
      "Indexed 43 actions"). "can you you know close the Chrome" (`D:394`)
      reached `close_app` at CONFIRM and asked "Do you authorise this
      action?" (`D:418-421`).
      - A garbled answer got a second prompt (`D:437-439`). "yeah cancel"
        cancelled it (`D:455-457`).
      - Zero kills. Zero "Browser widget closed.".
    - **Health, on every start:**
      - Google: zero `invalid_grant`.
      - 11 ids alive and 4 of 4 Gemini keys (`D:39-40`, `:145-146`,
        `:302-306`).
      - Pink mic (`D:35`, `:123`, `:284`).
      - Camera opened once per process (`D:78-79`, `:151-152`,
        `:325-326`).
      - Face matched KAUSTAV (`D:162`, `:333`).
  - **NEW LIVE DEFECTS: three watchdog kills in ten minutes.** Each one cut
    off whatever JARVIS was saying.
    - **Start 1:** exit 0xC0000374, heap corruption, after 156 s
      (`D:92-94`). It died after "Scanning biometrics." and the HUD
      connecting (`D:77-91`). No face match was logged, and no turn ran.
    - **Start 2:** exit -1, killed after 195 s (`D:244-246`). It was in
      the middle of the first "close Chrome" turn (`D:211`), during the
      embedding-model load for the index rebuild (`D:239-243`). The turn
      never finished.
    - **Start 3:** exit 0xC000013A, killed 43 s after launch (`D:252-254`).
      Its boot got no further than importing pygame (`D:248-251`).
    - **Barge-in ruled out** as the cause of the cutoffs. Every bare stop
      word was ignored while JARVIS spoke (`jsonl:14-87`), by design.
  - Steps 2 and 3 have still not run.
- **Stall monitor and boot-phase timestamps** (`modules/stall_monitor.py`,
  `main.py`, `modules/action_router.py`, `vision.py`). Diagnostics only: no
  behaviour changes.
  - **Why.** All three 224514 kills were hard `/health` failures
    (`watchdog.py:351-353`), not lag strikes, and the log could not say
    which call each process was stuck in.
  - **`StallMonitor`.** An event-loop heartbeat that re-arms
    `faulthandler.dump_traceback_later` every 2 s.
    - faulthandler's timer runs on its own C thread and dumps every Python
      thread's stack without the GIL. So a loop that stops beating for 8 s,
      even with native code holding the interpreter, writes the stacks to
      stderr, which is the desk log.
    - It starts just before "server ready" in `lifespan`.
    - It is stopped and the timer cancelled at the very end of shutdown, so
      a wedged shutdown is still dumped and nothing fires after exit.
  - **Boot guard.** A one-shot 25 s dump timer armed at the top of `main.py`,
    before `import speaker`, where Start 3 hung. The heartbeat replaces it.
    - Armed only when uvicorn is serving (`is_server_process`). The three
      harnesses that import `main` never get a timer that fires later; all
      46 affected harnesses showed zero stray dumps.
  - **Phase lines,** e.g. `[PHASE +   4.21s 22:51:14] memory / Chroma open`,
    each printed as a step STARTS, so the last one printed names the hung
    step:
    - Boot: imports, speaker / pygame mixer, memory / Chroma open, brain,
      action engine, recorder / wakeword, vision / camera stack, lifespan
      startup, server ready.
    - The router: embedder load, Chroma open, index rebuild, ready.
    - The face scan: camera open, release, verdict.
  - **Tests.** New harness `test_stall_monitor` **20/20**. It covers the
    line format; a broken stream never raising; a stream with no file
    descriptor being refused; and, in child processes:
    - a wedged loop dumps a stack that names the wedged function;
    - a healthy loop, and the time after `stop()`, write nothing;
    - a hung import trips the boot guard, and a boot that reaches the loop
      in time does not;
    - plus the wiring order in `main.py`, the router and the face scan.
    - Against HEAD: every check fails (the module does not exist).
  - **UNPROVED LIVE.** The next desk boot should print the phase lines. Any
    future wedge should leave a "Timeout (0:00:08)!" block of thread stacks
    in the desk log before the watchdog kill.
- **The action router warms in the background, never on a turn**
  (`modules/action_router.py`, `main.py`). This is step 2 of the stability
  plan: Start 2 was killed while its first "close Chrome" turn was loading
  the embedder, asking the Hugging Face Hub (`D:239`) and rebuilding the
  index (`D:211-246`).
  - `start_background_warm()` runs `warm()` once on the daemon thread
    `action-router-warm`: embedder, Chroma, then the index brought in step.
    - The state goes from `cold` to `warming` to `ready`, or to `failed`. An
      index that never becomes ready counts as `failed`.
    - `lifespan` starts it just before "server ready", only when serving.
  - `build_catalogue()` returns None AT ONCE until the state is `ready`, so
    the keyword catalogue is used and a turn never loads anything. A turn
    never starts the warm-up itself, so a harness that builds a prompt never
    loads a real embedder.
  - **Offline load.** The embedder is loaded with `local_files_only=True`
    when the model is in the local Hugging Face cache; it is there
    (`models--sentence-transformers--all-MiniLM-L6-v2`, one snapshot). This
    departs on purpose from setting `HF_HUB_OFFLINE=1`: huggingface_hub
    reads that variable once, at import, so setting it at load time would
    either do nothing or take every other model in the process offline too.
  - **Tests.** New harness `test_router_warm` **18/18**, against HEAD -5/1:
    - a cold router answers None in under 50 ms and loads nothing;
    - mid-warm-up a turn gets None without waiting;
    - the warm-up becomes ready on one named daemon thread and then serves
      the turn;
    - a failed load or an index that never readies falls back for good;
    - the cache check, and `lifespan` wiring.
  - Cost: for the first few seconds after boot, while warming, turns use the
    keyword catalogue.
  - **UNPROVED LIVE.** The next boot should show the router phase lines on
    the `action-router-warm` thread before any turn, no Hugging Face Hub
    warning, and no turn-time `Indexed` line.
- **The watchdog waits for the first `/health` answer, with a 120 s boot
  ceiling** (`watchdog.py`). This is step 3 of the stability plan.
  - **Why.** Start 3 (224514) was still importing at 43 s. Probing starts
    at 30 s, so three misses killed it 15 s later (`watchdog.log:757-760`).
  - **How it works.** `HealthDecider` stays BOOTING until a probe succeeds.
    - While booting, a miss returns `"booting"` and is not counted.
    - The only kill while booting is `PROBE_BOOT_CEILING_S` = 120 s of
      uptime with no answer. Its reason says the boot never finished.
    - After the first answer, the 3-miss rule and the 2-strike lag rule
      apply exactly as before, and the ceiling never applies again.
    - `main()` passes the child's uptime to `observe()`.
  - **Tests.** `test_watchdog_policy` **93 passed, 0 failed**. Against
    HEAD: 80 passed, 4 failed. New checks:
    - misses from 30 s to 115 s before the first answer are never a kill;
    - 119.9 s is booting and 120 s restarts;
    - after a first answer the 3-miss rule, its reason and the lag rule
      are unchanged, and 500 s of misses on a server that was up never
      trips the ceiling;
    - the loop passes the uptime.
  - **Two existing tests changed on purpose,** each with a note:
    `test_two_failures_then_success_resets` and
    `test_three_consecutive_failures_restart` now answer once before their
    misses, because misses only count after that.
  - Cost: a boot that hangs without ever answering is now restarted at
    120 s instead of about 45 s.
  - **UNPROVED LIVE.** A slow boot should no longer be killed at 45 s.
- **Desk run 2026-12-22 00:10:04 to 00:17:36** (`logs/desk-20261222-001004.log`,
  cited below as `E:`). It ran after `c9e8b84`, about 7.5 min long, one
  watchdog start (`watchdog.log:773-781`).
  - **PROVED LIVE:**
    - `7091210`: phase lines are present (`E:7-29`) and "server ready" comes
      at +5.39 s (`E:48`). The run had no traceback and no `Timeout (` stack
      dump. Nothing hung, so the dump path itself is still untested live.
    - `134a723`: the router warm-up starts at +5.39 s (`E:47`), on the
      background thread, before "server ready". Chroma opens at +22.84 s
      (`E:75`) and the router is ready at +26.29 s (`E:76`), before the first
      wake word (`E:77`). `/health` answers 200 throughout. There is no
      Hugging Face Hub warning and no `Indexed` line, so no rebuild ran
      during a turn. The embedder takes 17.4 s to load; every turn came
      after that, so the keyword fallback was not exercised live.
    - `c9e8b84`: zero restarts, and an authenticated, graceful shutdown
      (`E:456-472`) with no 0xC0000374. The boot was fast, so the 120 s
      ceiling was not exercised.
    - **Step 2 (row 0.5 face re-enrol):** `models/owner_embeddings.npz` was
      rewritten 2026-12-21 23:59:08, with a backup at
      `owner_embeddings.backup-20261221.npz`. The enrol script's own quality
      line was not logged. Live, `✅ MATCH: KAUSTAV` came 0.14 s after the
      camera opened (`E:82-93`), from one camera open and one release.
    - Google OAuth: the token refreshed (`E:72`) with zero `invalid_grant`,
      and Calendar (`E:73`) and Fit (`E:114`) are both clean. 11 models are
      alive and all 4 Gemini keys accepted (`E:53-54`). The Pink mic is bound
      (`E:42`).
    - **WP-4.8 steps:**
      - Step 1 PASS (`E:49`, `E:66-71`), step 2 PASS (`E:77-98`), step 5 PASS
        ("jarvis cancel" cut the briefing, `reason=voice spoken_chars=248`,
        `E:134-136`, not timed).
      - Step 3 PARTIAL: wake to "Yes, sir?" works (`E:147-150`), but the
        latency is unmeasured and six "hey jarvis" detections got no
        response.
      - Step 6 PARTIAL: an open palm cut speech (`reason=gesture`, `E:380`),
        but on a short acknowledgement, not a long answer.
      - Steps 4 and 7-10 were not run.
  - **NEW LIVE DEFECTS:**
    1. **The cloud fallback chain is broken.**
       - Groq answers `json_validate_failed` 400 on every intent
         classification (`E:178`, `E:229`, `E:269`, `E:313`, `E:344`,
         `E:368`, `E:401`, `E:422`).
       - Gemini timed out and its circuit breaker opened twice (`E:209`,
         `E:383`).
       - OpenRouter returns an empty 200 response (`E:213`).
       - The NVIDIA model fails with `HTTPError` (`E:214`).
       - No reply to Mousumi's bridge messages is visible in the log.
    2. **A possible cross-user identity race.** `native_app_launcher` was
       refused for MOUSUMI (`E:290`) while his calculator turn and her bridge
       turn overlapped.
    3. **A bridge privacy leak.** The bridge line says `content withheld`
       (`E:171`), but the next `[BRAIN] Processing:` line prints the full text
       (`E:172`, also `E:262`, `E:337`).
- **Working memory is per user** (`memory.py`, `brain.py`). This fixes
  001004 defect 2, which was not an identity race.
  - **Root cause.** `process_command` got the right `active_user`
    (`main.py:2588`). But working memory was one list for the whole process
    (`memory.py:38`), and `brain.py:1544`/`:1552` read and wrote it for every
    user. In the log, the payload grew across both users: 3, 5, 6 (his), 7
    (hers), 11, 13, 14 messages.
  - **Effects.**
    - Her model saw his "open the calculator" and emitted
      `native_app_launcher`. The tier gate refused it, so she got a
      refusal instead of a chat reply (`E:290`).
    - His admin prompts carried her text, so a guest-tier user was writing
      into the admin's context.
  - **Fix.**
    - The owner keeps the module-level `working_memory` list, so every
      existing reader is unchanged. Every other user gets a separate list in
      `_wm_buffers`, guarded by the same lock.
    - `add_to_working_memory`, `get_context_window`, `get_working_memory`,
      the compressor, `consolidate_working_memory` and `seed_from_last_digest`
      all take `user`, defaulting to KAUSTAV. `clear_working_memory` wipes
      every buffer.
    - `brain.py`: all 31 working-memory calls in the per-user turn functions
      now name `active_user`.
    - A lockdown stays desk-wide. The new `_security_locked_for(active_user)`
      treats a lock in the owner's buffer as locking every caller. A guest's
      own buffer can lock only that guest.
  - **Tests.** New harness `test_user_memory_isolation` **21/21**; against
    HEAD **-1/6**. Against HEAD, her prompt read
    `SYSTEM | tell me about the desk logs | …`.
    - Alternating KAUSTAV/MOUSUMI turns never reach each other's window.
      This is checked twice: on the real memory module and through the real
      `process_command_stream`.
    - Compression and recap seeding touch only their own user.
    - The lockdown behaves as described above.
    - An AST check: every working-memory call in a function that takes
      `active_user` names the user.
  - **Fake memories updated.** Three harnesses' fake memories gained a
    `user=None` parameter (`test_stream_turn`, `test_speculative`,
    `test_conversational_truthfulness`). The last one also re-binds the real
    `_security_locked_for` to its stub namespace.
  - **Full suite:** `158/158 harnesses green | 6425 checks passed, 0 failed |
    291.6s`.
    - The first full run had `test_shm_frame` at 29/30, unrelated to this
      change. It passed 35/35 three times alone and was green on the rerun.
  - **UNPROVED LIVE.** On the next run, her `Payload -> N msgs` count should
    stay independent of his.
- **The partner urgency check gets a reasoning-safe budget and cannot trip
  shared breakers** (`modules/partner_contact.py`, `modules/llm_router.py`).
  This fixes 001004 defect 1.
  - **Root cause.** The "broken cascade" was one background call. Every one
    of her messages ran `partner_contact._router_call` with
    `max_tokens=16, json_mode=True`. All live text models reason first, so
    16 tokens was all reasoning and no verdict:
    - Groq 400 `json_validate_failed` with `failed_generation: ''`;
    - OpenRouter empty 200;
    - NVIDIA `HTTPError`;
    - Gemini 504 at the call's 20 s timeout.
    - On her first turn Gemini is first imported (`E:183`) only after Groq
      failed (`E:178`), so the Gemini 504 at `E:209` is the same call moving
      down the chain.
    - That 504 opened the shared Gemini breaker for 180 s, so his own turns
      skipped Gemini (`E:248`, `E:255`).
    - This is the same lesson as F-44.
  - **Fix.**
    - `_router_call` now uses `max_tokens=1024` and `trip_breaker=False`.
    - `universal_llm_call` gains `trip_breaker: bool = True`. With `False`,
      a failure opens neither the cloud nor the local breaker, but an
      already-open breaker is still honoured. The default leaves every
      interactive caller unchanged.
    - The NVIDIA failure line now names the HTTP status, e.g.
      `(HTTPError 400)`.
  - **Tests.** New harness `test_urgency_budget` **12/12**; against HEAD
    **2/7**. It checks:
    - the urgency call's budget is at least 512, it still asks for JSON, and
      it passes `trip_breaker=False`;
    - an AST scan of the shipped code: every `json_mode=True` call has
      `max_tokens` of at least 512;
    - `trip_breaker=False` leaves both breakers closed, while the default
      still opens them;
    - an open breaker is still skipped;
    - the NVIDIA status appears in the log line.
  - **Affected harnesses green:** `test_llm_failover` 70, `test_cloud_breaker`
    32/32, `test_nvidia_provider` 51/51, `test_partner_contact` 47/47,
    `test_boot_preflight` 109, and 23 more.
  - **UNPROVED LIVE.** On the next run, her turns should show no
    `json_validate_failed` and no Gemini breaker trip. If NVIDIA still
    fails, its status code will now say why.
- **A partner's text no longer appears in `[BRAIN] Processing`** (`brain.py`,
  in `process_command`). This fixes 001004 defect 3.
  - **Root cause.** `main.py:2372` withheld her text (review finding C4), and
    the very next line, from `process_command`, printed it in full
    (`E:171-172`).
  - **Fix.** The full text is printed only for the owner (KAUSTAV). Every
    other user gets `Processing: <N> chars (content withheld) for user: <name>`,
    matching `main.py`.
    - It is the only `Processing:` print in `brain.py`; the streamed turn
      functions have none.
  - **Tests.** New harness `test_partner_log_privacy` **3/3**; against HEAD
    **1/3**. It runs the real `process_command` with the model and the
    recall stores faked.
    - None of her words reach stdout. The whole of stdout is checked, not
      just this line.
    - The line names her length and her user.
    - His own command is still printed in full.
  - **Affected harnesses green:** 30 that import `brain` or drive
    `process_command`, including `test_desk_fixes` 93/93,
    `test_live_gate_session2` 168 and `test_user_memory_isolation` 21/21.
  - **UNPROVED LIVE.** Her bridge turns should log only a length.
- **Desk run 2026-12-22 22:14:37 to 22:55:54, 41 min** (`logs/desk-20261222-221437.log`,
  cited below as `F:`). One watchdog start (`watchdog.log:786-794`).
  Line numbers are as an editor shows them. Past `F:178` (a progress bar with
  a bare carriage return), some tools count 1 to 2 higher.
  - **PROVED LIVE:**
    - **41 minutes stable:** zero watchdog restarts, zero tracebacks, and an
      authenticated graceful shutdown (`F:1056-1072`). The Google token
      refreshed (`F:105`), and Calendar and Fit are clean.
    - **`c9e8b84` (boot grace).** This boot took 52.7 s to "server ready"
      (`F:111`), with the first `/health` 200 at `F:117`. The old rule would
      have killed it at about 40 s; it survived.
    - **`7091210` (stall dump).** The 25 s boot guard fired and dumped a
      stack (`F:23-78`). It pins the slow import to `action_engine.py:48`
      importing `zeroconf` (`zeroconf/_engine.py:40`). That is a slow boot,
      not a hang. The whole boot was about 10 times slower than the 001004
      run (5.4 s then); the cause is unknown.
    - **`134a723` (background router warm-up).** The embedder's cold load
      took 184 s (`F:110` to `F:179`). It ran in the background, `/health`
      kept answering 200, and no turn waited on it.
    - **WP-4.8 steps:**
      - Step 1 PASS (`F:111-112`, `F:157-162`).
      - Step 2 PASS: "wake up", face match, greeting (`F:181-209`).
      - Step 5 PASS: "jarvis silence" or "jarvis quiet" cut speech
        (`F:267-272`, `F:494-498`, `F:1003-1005`). Not timed.
      - Step 6 PASS on the log side: `reason=gesture` during a long answer
        (`F:330-333`). The HUD's `INTERRUPTED` display is not in the log.
  - **MEASURED FAILURES AND GAPS** (per `JARVIS_BLUEPRINT.md:1319`):
    - **Latency, step 10's table.** Command:
      `tools/measure_latency.py --since 2026-12-22T22:25:00`, over `logs/`.
      **Exit code 1.**

      | Stage | p50 | p95 | Target | Verdict |
      |---|---|---|---|---|
      | `first_sentence_ms` | 20253 ms | 24051 ms | 900 ms | **MISS** |
      | `first_audio_ms` | 22007 ms | 25578 ms | 1250 ms | **MISS** |

      - `speculative_hits=0`.
      - `wake_ms`, `stt_ms` and `first_token_ms` have no data.
      - `interrupted=4` (voice 3, gesture 1).
      - The audit first reported `interrupted=0`, from pointing the tool at
        the `.log` file. Interruptions are read from the JSONL by design, so
        that was not a tool bug.
    - **Step 8 PARTIAL.** Turn 1 "fix this error" never read the screen
      (`F:534-544`). Turn 2 read it and quoted
      `ZeroDivisionError … PowerShell window` (`F:559-588`).
    - **Step 9 PARTIAL/FAIL.** It answered "I couldn't reach the TV"
      (`F:700-724`), from one attempt.
    - **Step 10 FAIL.** About 20 minutes idle, then a wake word with no
      "Welcome back". Presence detection was off: `JARVIS_AMBIENT_VISION=0`
      (`F:89`) and the `PRESENCE` probe was disabled (`F:92`).
    - **Steps 3, 4 and 7** await his visual confirmation; the log cannot
      prove them.
    - **`3f20099`, `5d3ce35` and `76cd2de` are still UNPROVED LIVE.** No
      bridge message from Mousumi came in during the run.
- **fix(groq): surface 429s instead of sleeping in the SDK.** This is the
  likeliest cause of 221437's 17 to 40 s turns. Every call went to Groq, and
  the log held no rate-limit line.
  - **The cause.** `groq` 1.2.0 retries a 429 twice on its own. Each time it
    sleeps the server's `retry-after`, honoured up to 60 s
    (`groq/_base_client.py:761`). It logs that only at INFO, on a logger nobody
    shows. So `run_with_key_rotation` never saw the error and never rotated.
  - **The fix.** `modules/groq_key_manager.py` builds every client through
    `_client()` with `max_retries=0`. That covers the rotation clients, the
    no-pool fallback and `get_initial_client` (`brain.client`).
    - Each 429 logs one line, `[GROQ] Rate limit hit (429) on Key i,
      retry-after Ns. Rotating to Key j now.` The last key says
      `no key left to rotate to.`
    - The SDK no longer retries 5xx or connection errors either. The router's
      cloud chain does that retrying now.
    - Not changed: `cloud_gateway.py:645` (deployed separately) and
      `boot_preflight.py:261` (a model list).
  - **Proof.** New `test_groq_no_sdk_sleep.py`, 27/27. It runs the real SDK
    over an `httpx.MockTransport`, so there is no network.
    - Against HEAD it scores 6/23: key 0 was asked 3 times and the SDK slept
      `[7.0, 7.0]`.
  - **Affected harnesses, all green:**
    - `test_agent_core` 47/47, `test_boot_preflight` 109, `test_llm_failover` 70
    - `test_cloud_breaker` 32/32, `test_nvidia_provider` 51/51,
      `test_tool_call` 52/52
    - `test_model_ids` 8/8, `test_review_batch2` 60, `test_single_source` 27
    - `test_memory_extraction_guard` 12/12, `test_user_memory_isolation`
      21/21, `test_urgency_budget` 12/12
  - **UNPROVED LIVE.** The next run should show a `[GROQ] Rate limit hit`
    line wherever a turn stalls.
- **feat(latency): stamp wake, stt and first_token.** In 221437,
  `measure_latency` had data for 2 of 5 stages, because nothing stamped
  `wake_ms`, `stt_ms` or `first_token_ms`. The tool already parsed all five.
  - **New `modules/turn_timing.py`** (stdlib only). It hands each stamp over
    once, so `listen_to_mic` still returns a string and
    `process_command_stream` keeps its signature.
    - `recorder` stamps the endpoint decision on both doors, hub and legacy.
      It does so right after capture and before STT, then stamps the
      transcript.
    - `wake_kws._fire` stamps each `wake` hit's ms. Stop hits are not
      stamped.
    - `brain`'s stream loop fires a first-token hook at the first non-empty
      chunk. The hook is thread-local, so the speculative stream cannot stamp
      a voice turn.
  - **`main._stream_voice_turn`** takes `wake_ms` and `stt_ms`, registers the
    hook in its producer, and publishes all five stages.
    - `endpoint_t` now comes from `_tt.take_capture()`. It used to be "now"
      after `listen_to_mic` returned, so STT time was outside every number.
    - **`first_sentence_ms` is now measured from the endpoint**, as
      `LatencyPayload` documents, not from the top of the turn. It will read
      higher than 221437's figures by the STT time.
    - Only the first turn after a wake carries `wake_ms`. A stage that was
      never stamped stays absent, never 0.
  - **Proof.** New `test_turn_latency_stages.py`, 45/45.
    - Before the wiring it scored 26/38, and the stream case raised
      `TypeError: _stream_voice_turn() got an unexpected keyword argument 'wake_ms'`.
    - The `measure_latency` checks passed before the wiring: it reads all five
      stages from both log formats.
  - **`test_stream_turn` source pin.** It is updated to the new call shape,
    `endpoint_t=_endpoint_t,` instead of `endpoint_t=_endpoint_t)`.
  - **Affected harnesses: 53, all green.** They include:
    - `test_stream_turn` 52/52, `test_speculative` 63/63,
      `test_voice_session` 69/69
    - `test_latency_soak` 45/45, `test_capture` 48/48, `test_barge_in` 93/93
    - `test_wake_kws` 42/42, `test_conversational_truthfulness` 151,
      `test_live_gate_session2` 168
  - **UNPROVED LIVE.** The next run's `measure_latency` table should have a
    row of data for every stage.
- **fix(screen): route deictic error queries straight to `read_screen`.**
  WP-4.8 step 8, turn 1 (`F:536-544`): he said "yeah fix fix this error see
  on the screen". The classifier picked CODER, and the model asked him to
  share the error.
  - **Why the model couldn't know.** The prompt carries only the active
    window's title (`screen_context.prompt_line`), never its contents. The
    "screen" pattern in `brain_mode` only picks a provider route; it never
    reads anything.
  - **The fix.** New `fast_path.screen_error_intent()`. Like `look_intent`,
    it is decided with no model asked. It fires on:
    - "this, that, these or those" before an error, exception, traceback,
      stack trace, warning, crash or bug;
    - an error noun followed by "on or in my screen, terminal or console";
    - "read, check or see … on the screen";
    - "what's on my screen".

    A negation (don't, never, ignore, stop, forget) or a request longer than
    100 characters does not count.
  - **Where it runs.** Both `process_command` (right after the look block)
    and `process_command_stream` (step 1c) emit
    `{"action_type":"read_screen","target":"screen"}`. The existing dispatch
    sends the OCR text through synthesis.
    - A speculative pre-think ends as not speculable.
    - A locked desk is left to the lockdown.
  - **Guardrail.** "how do I fix a KeyError in Python", "what is a
    traceback" and "put the weather on the screen" do not fire, along with
    13 other negatives.
  - **Proof.** New `test_screen_error_intent.py`, 59/59.
    - Against HEAD it scores 34/59. Turn 1 was answered by the model, with 1
      LLM call and 1 classifier call.
    - Fixed, it takes 0 model calls.
  - **Affected harnesses: 30, all green.** They include
    `test_conversational_truthfulness` 151, `test_desk_fixes` 93/93,
    `test_stream_turn` 52/52, `test_speculative` 63/63 and
    `test_screen_context` 59/59.
  - **UNPROVED LIVE.** On the next run, step 8's first "fix this error"
    should log `[BRAIN] screen intent: forcing read_screen`.
- **fix(tv): preserve the ADB connect error and the endpoint source.** WP-4.8
  step 9 (`F:700-724`): the reply ended
  `Detail: TV command failed after reconnect, Sir: ` with nothing after it.
  - **Why it was empty.** `_shell` built the detail from `last_err`, and only
    a failed shell command ever set it. The connect error from
    `_establish_session_locked` was dropped.
  - **Why it couldn't be diagnosed.** Nothing said whether
    `192.168.0.108:35923` came from mDNS or from `jarvis_tv_ip`. So "the TV
    is off" and "a stale port in the config" read the same.
  - **The fix.**
    - A failed session now sets `last_err`.
    - A failed connect returns and logs
      `could not connect to H:P from <source>: <error>`. If the error has no
      text, its type is named instead.
    - The source is `mDNS discovery`,
      `the configured jarvis_tv_ip (nothing answered mDNS)` or
      `the configured jarvis_tv_ip`.
    - The resolve line now names its source too.
    - A cached endpoint that stops answering is logged instead of swallowed.
    - The detail caps are raised: 120 to 240 characters for the
      command-failed text, and 100 to 300 for the spoken detail.
  - **Proof.** New `test_tv_connect_error.py`, 14/14, with no socket opened
    and no key file touched.
    - Against HEAD it scores 3/14, and reproduces the live empty `Detail:`
      string exactly.
  - **Affected harnesses, all green:** `test_controllers` 50/50,
    `test_shell_safety` 90, `test_android_tv_agent` 6/6 and `test_dry_engine`
    50/50.
    - The first run of `test_controllers` caught my comment quoting the live
      IP. Its "no hard-coded TV IP literal" guard flagged it, and the comment
      was reworded.
  - **UNPROVED LIVE.** Step 9's next failure, if any, names its cause. "TV
    off" and "stale config" now read differently.
- **WP-4.8 step 7 live FAIL (2026-12-22, Kaustav's report).** Four symptoms:
  - the pointer moved horizontally inverted;
  - it was jittery;
  - a hand in front of his face dropped out;
  - pinch and hand signs felt unreliable.

  Read-only audit, then four fixes:
- **fix(gesture): one mirror setting, per camera.** This is the inversion.
  - **The cause.** `models/gesture_calibration.json` holds one global
    `"mirror": false`. That was most likely saved for an IP-Webcam phone
    stream, which can arrive pre-mirrored. The session ran on local webcam 0
    (`F:189`).
  - **Why the env var couldn't fix it.** `gesture_daemon.py` (and
    `gesture_spike.py`) read the file before `JARVIS_CAM_MIRROR`. That is the
    reverse of the order `gesture_calibration` documents.
  - **The fix.** New `gesture_calibration.resolve_mirror(source)`, the one
    resolver. Precedence:
    1. `JARVIS_CAM_MIRROR`
    2. this camera's entry in `mirror_by_source`
    3. on, by default
  - **Camera keys.** `source_key()` gives `local:0` for a webcam, or
    `net:host:port` for a stream, with no credentials, path or query.
  - **The legacy global flag** now applies to network streams only.
  - **Logging and saving.**
    - The daemon logs `[GESTURE] mirror=on for camera local:0 (from default
      (local webcam))`.
    - The spike's `w` key saves the flag for the current camera and keeps the
      other cameras' entries.
  - **His file is not edited.** With today's file, webcam 0 now resolves to
    on.
  - **Proof.** New `test_gesture_mirror.py`, 22/22.
    - Against HEAD it scores 2/13. Those 2 are the palm-facing invariance
      pins: mirroring flips both the cross product and MediaPipe's left/right
      label, so `palm_sign -1` needs no change.
    - The end-to-end check, a hand moving to his left giving a falling
      pointer x, raises on HEAD.
  - **Affected harnesses, all green:**
    - `test_gesture_engine` 91/91, `test_gesture_calibration` 48,
      `test_calibrate_gesture` 14/14
    - `test_gesture_camera` 61, `test_gesture_roi` 29,
      `test_perception_proc` 91/91
    - `test_live_gate_session4` 100, `test_review_batch5` 72
  - **UNPROVED LIVE.**
- **fix(gesture): the HUD pointer uses the engine's filtered point.** This is
  the jitter.
  - **What was wrong.**
    - `GestureEngine.hand_xy` (the HUD reticle) was the raw knuckle centroid,
      band-mapped. Only the Windows cursor got the One-Euro filter and the
      deadzone.
    - The daemon added a moving average (alpha 0.35), so there was a second
      layer of lag and no less jitter.
    - The live file's sensitivity of 3.0 mapped only the middle 23% of the
      frame to the screen. That multiplied landmark noise by 4.3.
    - Nothing froze the reticle during a pinch.
  - **The fix.**
    - New `GestureEngine._reticle()` gives the reticle its own One-Euro filter
      and the deadzone, with the same parameters as the cursor.
    - It freezes while `pinch_amount > 0.5` or while the open palm isn't
      showing. A held grab still follows.
    - The filter restarts after a gap of more than 0.5 s.
    - `MAX_SENSITIVITY = 2.0` caps both the reticle and the cursor
      (`_band_half()`), so the active box covers at least 35% of the frame.
      The live file's 3.0 now acts as 2.0. It was live-gated at 3.0 on the
      phone camera in July; this cap needs more hand travel.
    - The daemon's moving average is removed. `_publish_cursor` passes the
      point through.
  - **Proof.** New `test_gesture_reticle.py`, 10/10. Against HEAD it scores
    3/10.

    | Measure | Fixed | HEAD |
    |---|---|---|
    | Engine spread, ±0.003 tremor (x / y) | 0.0030 / 0.0045 | 0.0252 / 0.0252 |
    | HUD payload spread, ±0.003 tremor | — | 0.0165 |
    | Drift while a pinch closes | 0.0000 | 0.1929 |
    | Cursor at sensitivity 3.0 | settles at 0.92 | pinned at 0.996 |

    The tremor limit is 0.008. The 3 checks that pass on HEAD are
    sanity checks, including that a drag still follows.
  - **One harness test updated.** `test_gesture_engine`'s cursor test pinned
    the old moving average (`0.5 + 0.35*0.5`). It now asserts the
    pass-through and is renamed `test_cursor_passes_engine_point_and_holds_through_dropout`.
  - **Affected harnesses: 19, all green.** They include `test_gesture_engine`
    91/91, `test_cursor_overlay` 61, `test_perception_proc` 91/91,
    `test_camera_owner` 68/68 and `test_shm_frame` 35/35.
  - **UNPROVED LIVE.**
- **fix(gesture): survive short dropouts and stabilize ROI crop.** This
  covers "a hand over the face drops signs" and "gestures unreliable".
  - **What was wrong.**
    - `_on_lost` reset the committed pose, the 1 s start/stop hold timers
      and the command history on a single missed frame.
    - `face_anchored_box` measured `down` as 0.35 of the frame. Near the
      camera the box top sat at the face centre. Across the room it sat at
      the waist and left out the face.
    - With a face in view and no hand tracked, the tracker never scanned
      the full frame.
    - The crop moved on every frame (EMA follow), so MediaPipe's VIDEO
      tracker saw the hand jump around inside its input image.
  - **The fix.**
    - New `cfg.lost_grace_s = 0.25`. A shorter gap keeps the pose, the
      timers and the command history. `hand_xy` still goes to None, the
      relative-mode anchor still resets, and a drag still releases after
      its own 0.2 s grace.
    - `face_anchored_box` is now measured in face heights (`down=1.0`,
      `scale=3.5`). The box top sits a quarter face above the forehead and
      the box still reaches the chest.
    - `RoiTracker.full_scan_every = 4` (env `JARVIS_ROI_FULL_SCAN_EVERY`):
      every 4th search frame is the full frame.
    - New deadband: the box holds unless the hand moves more than 0.25 of
      its own size, or its size changes by more than 20% (env
      `JARVIS_ROI_DEADBAND`).
  - **Proof.** New `test_gesture_dropout.py`, 23/23. Against HEAD it scores
    11/23.
    - The index hold through a 2-frame blink was still not engaged at
      1.23 s.
    - The pose went to `none`.
    - The mid and far search boxes left out the face (box top 0.500
      against a point at 0.330).
    - There were no full-frame looks in 16 frames.
    - 4 small shifts each moved the crop.
  - **Two existing harness tests updated.**
    - `test_gesture_engine`: the pose test now expects the pose to survive
      2 dropped frames and to clear after 10.
    - `test_gesture_roi`: the geometry test uses the default `down`, now in
      face heights, and its env-key list gained the 2 new knobs.
  - **Affected harnesses: 14, all green.**
  - **UNPROVED LIVE.**
- **fix(gesture): one pinch decision and finger-extension margin.** This is
  the rest of "unreliable".
  - **What was wrong: three pinch decisions on one hand.**
    1. The engine's `_PinchTracker` decided Windows clicks.
    2. The daemon waited its own 2 frames (`PINCH_FRAMES`) before showing
       "pinch".
    3. `GestureCursor.jsx` decided HUD clicks with its own threshold
       (`pinch >= 0.9` for 2 frames) as the pinch closed. So a pinch the
       engine rejected (d about 0.32) still clicked the HUD, and a held
       pinch (the dwell right-click) left-clicked the HUD on the way in.
  - **Also wrong:** finger extension was a bare "tip farther from the wrist
    than the PIP" test, so a finger on that boundary flipped the pose
    between palm and other.
  - **The fix.**
    - The daemon adds `click_seq` to the cursor payload and bumps it once per
      engine `click` while the HUD is the target. On the OS target the
      pointer executes the click instead, so it is never both.
    - The JSX clicks when `click_seq` goes up. The first payload only sets
      the baseline. Its own threshold is removed; the ring still shows the
      pinch amount.
    - The daemon's 2-frame wait is removed. The payload's "pinch" pose is
      the engine's `_left.down`.
    - New `GestureEngine._extension()`: a curled finger counts as extended
      only once its tip clears the PIP by 0.1 × hand_size
      (`EXT_MARGIN`). It stays extended until the tip falls back inside the
      PIP. The state clears on a real loss.
  - **Proof.** New `test_gesture_click.py`, 12/12. It drives the real engine
    and the real `_handle_intents`. Against HEAD it scores 6/12.
    - HUD target: 0 HUD clicks for one tap, with no `click_seq` in the
      payload.
    - "pinch" showed one frame after the engine.
    - 3 JSX source pins failed.
    - Boundary hover: 19 pose changes in 60 frames; fixed, at most 1.
  - **One harness test updated.** `test_gesture_engine`'s
    `test_cursor_pinch_needs_two_frames` pinned the removed wait. It is now
    `test_cursor_pinch_is_the_engines`.
  - **Full suite:** `168/168 harnesses green | 6652 checks passed, 0 failed
    | 324.7s`. `npm run build` passes, and eslint on `GestureCursor.jsx` is
    clean.
  - **UNPROVED LIVE.** Step 7 is owed a re-run on webcam 0, and the HUD's
    click path is owed a run in Electron.
- **WP-4.8 live run 214046 (2026-12-23, 21:40 to 22:21, 40 min).** This was
  the first run after `2eb085b`. The log is
  `jarvis-backend/logs/desk-20261223-214046.log`, cited as `D:`. `D:` numbers
  are `grep -n` lines; PowerShell's `Get-Content` counts 3 more after `D:199`,
  because that line holds a carriage-return progress bar. Kaustav's live notes
  and his HUD screenshot from 22:09:51 are included and marked as his.
  - **PROVED PASS LIVE:**
    - **Stability.**
      - 0 watchdog restarts: `watchdog.log:804` shows start #1 only.
      - 0 crash tracebacks.
      - Clean authenticated shutdown (`D:984-1000`,
        `watchdog.log:805-807`).
      - `D:22-74` is a stall-monitor dump, not a crash. It reads
        `Timeout (0:00:25)!` and was taken while boot imported
        pyautogui/mouseinfo. Boot carried on, and the server was ready at
        53.9 s (`D:108`).
    - **`680eff0`.** Three visible rotations, one line each: `D:263`,
      `D:438`, `D:491`. Keys 0, 1 and 2 each hit a 429. There was no silent
      SDK sleep.
    - **Latency against 221437.** `first_sentence_ms` went from 20253 to 4700
      and `first_audio_ms` from 22007 to 6508.
      - **Caveat:** this is n=1, set against 221437's p50.
      - The measured turn (`D:404`) hit no 429. The rotations were on the
        calendar turns, and those left no latency record.
      - So the drop is real for that turn, but this data does not tie it to
        `680eff0`.
    - **`53bd877`.** All five stages were filled on one turn (`D:421`,
      `D:423`). `tools/measure_latency.py --since 2026-12-23T21:40:00` exited
      1:

      | Stage | Value | Target | Verdict |
      |---|---|---|---|
      | `wake_ms` | 0 ms | 300 ms | OK |
      | `stt_ms` | 635 ms | 400 ms | **MISS** |
      | `first_token_ms` | 4682 ms | 900 ms | **MISS** |
      | `first_sentence_ms` | 4700 ms | 900 ms | **MISS** |
      | `first_audio_ms` | 6508 ms | 1250 ms | **MISS** |

      - `turns=1`, `speculative_hits=0`, `interrupted=2` (voice 2).
    - **`cacbf3a`, the startup line only.** `D:162` reads `mirror=on for
      camera local:0 (from default (local webcam))`.
      - The same-day read-only diagnosis found a side effect. The gesture
        face gate now checks MIRRORED frames (`gesture_daemon.py:898-910`).
      - But `enroll_face.py:244-245` still resolves mirror from the legacy
        global `"mirror": false` (`models/gesture_calibration.json:8`). So
        the 2026-12-21 enrolment is unflipped.
      - A fix is owed.
    - **`d666c78` and `2eb085b`: PARTIAL PASS, on Kaustav's report only.** In
      the browser HUD tab the pointer was smooth and a left click registered.
      No pointer or click line in the log can cross-check it.
  - **LIVE DEFECTS AND GAPS:**
    1. **False stranger and intruder alarms against the owner.**
       - Face match at `D:184` (21:44:46).
       - Ambient's raw intruder flag was up 13 s after a known sighting
         (`D:209`).
       - Gesture control was denied five times, each logged as "stranger
         alert SUPPRESSED" (`D:293-302`).
       - About 21:49 a confirmed intruder alert locked the display and alerted
         his phone (`D:348`, `background_monitor.py:418`). He was saying wake
         words at the time (`D:337`, `D:367`).
       - A false "stepped away" came at `D:527`, and he barged it at `D:531`.
    2. **Step 10 unlocked in silence.**
       - His screenshot at 22:09:51 shows "Welcome back, sir. I've been
         keeping the systems secure in your absence. Unlocking the interface
         now." on the HUD.
       - The log has no `[JARVIS]` line for it, so there was no TTS.
       - The bottom-left still read `STATUS: SECURITY_LOCKED`.
       - He was away from `D:579` (about 21:57) to `D:811` (about 22:11).
    3. **OS gestures outside the HUD tab (his report).** The pointer is still
       shaky, and a two-finger scroll stops partway.
    4. **Unanswered turns and the Step 4 split.**
       - Many `[EARS] Listening...` cycles ended with no `Processing
         speech...` (for example `D:275-305`, `D:320-344`, `D:367-399`).
       - He reports that his sentence with a 2 s pause came out as separate
         turns: `D:404` and `D:430`, then `D:478` and `D:503-505`. The last
         one ended in "Speech not understood".
    5. **Latency and calendar.**
       - `first_token` minus `stt` is 4.05 s. `first_audio` minus
         `first_sentence` is 1.81 s. `stt` itself is 635 ms.
       - The action turns (`D:248`, `D:430`, `D:478`) left no
         `[VOICE_LATENCY]` line.
       - The first calendar call failed with
         `[SSL: WRONG_VERSION_NUMBER]` (`D:260-261`), and the error was
         spoken (`D:265`).
       - A later call with target `'tomorrow'` (`D:489`) answered "clear
         today" (`D:492`).
       - The model also asked for an action that does not exist,
         `calendar_query`, and was refused (`D:439-445`).
    6. **Not exercised:**
       - Step 6, the open-palm interrupt. Both interrupts were voice.
       - Step 8 and `9fb2c5d`.
       - Step 9 and `fa57725`.
       - The Mousumi bridge, for `3f20099`, `5d3ce35` and `76cd2de`. Mousumi
         appears only in the identities line (`D:118`).
  - **Also seen:** the mic input was lost and restored twice (`D:136-139`,
    `D:169-171`).
  - **WP-4.8 stays open.** Steps 4, 6, 7 (OS target), 8, 9 and 10 are owed.
- **fix(gesture): face gate reads the unmirrored frame.** This fixes the
  denials at 214046 `D:293-302`, and `cacbf3a` caused them.
  - **What was wrong.**
    - SFace is not mirror-invariant.
    - `cacbf3a` turned the mirror on for webcam 0 (`D:162`), and the gesture
      daemon ran `gate.check` on the mirrored frame.
    - But the 2026-12-21 enrolment is unflipped. `enroll_face.py` read the
      stale global `"mirror": false` from `models/gesture_calibration.json`.
    - So the probe and the gallery disagreed. His face missed, the 3.5 s
      owner grace (`OWNER_GRACE_S`) ran out, and the daemon dropped his hand.
    - The login scan and ambient vision read unflipped frames, so they never
      saw it.
  - **The fix: one orientation for every face reader.**
    - `gesture_daemon` keeps `unmirrored = frame` before the flip and calls
      `gate.check(unmirrored)`. The new `roi_face_box()` reflects the box
      it returns (x' = W - x - w) for the mirrored hand ROI.
    - `enroll_face` detects and embeds on the unmirrored frame whatever the
      mirror says. The mirror flips only the preview, and the box overlay
      is reflected onto it. It also resolves the mirror with
      `resolve_mirror()`.
    - `calibrate_gesture` resolves the mirror with `resolve_mirror(cam)`. It
      stores the flag for its own camera through the new
      `gesture_calibration.with_mirror()`. That carries over the other
      cameras' entries and the legacy global flag, because `save()` rewrites
      the whole file. `from_config` now uses the same helper.
    - No re-enrolment is needed. The 2026-12-21 gallery is unflipped, which
      is what every reader now sees.
  - **Proof.** New `test_face_unmirrored.py`, 28/28.
    - It checks the `_session` AST: `unmirrored` is bound before the flip
      and is what `gate.check` receives.
    - A pixel-exact check shows the reflected box crops the mirror image of
      the raw face.
    - It drives the real `enroll_face.main()` with a fake camera and fake
      models, with no `.env` load and no disk write.
    - It checks `calibrate_gesture`'s source and `with_mirror`'s merge.
    - Against HEAD it scores 6/22: "every SFace crop came from the
      UNMIRRORED frame (0/24)".
  - **Affected harnesses, all green:**
    - `test_gesture_mirror` 22/22, `test_gesture_calibration` 48,
      `test_calibrate_gesture` 14/14, `test_enroll_face` 40,
      `test_gesture_camera` 61, `test_gesture_roi` 29.
    - `test_gesture_engine` 91/91, `test_gesture_click` 12/12,
      `test_gesture_reticle` 10/10, `test_gesture_dropout` 23/23,
      `test_perception_proc` 91/91, `test_live_gate_session4` 100.
    - `test_lockdown_exits` 84/84, `test_camera_owner` 68/68,
      `test_review_batch5` 72, `test_cursor_overlay` 61,
      `test_ambient_camera` 15, `test_single_source` 27,
      `test_shm_frame` 35/35.
  - **UNPROVED LIVE.** The next run should show no "stranger alert
    SUPPRESSED" lines while he gestures.
- **fix(ambient): faceless person is not a stranger; unify presence grace.**
  This fixes the false intruder raise at 214046 `D:209`, the phone alert at
  `D:348`, and the "stepped away" line at `D:527`.
  - **What was wrong.**
    - `ambient_vision` labelled every YOLO person box with no matched face
      "Unknown Person". A head turned to the monitor counted as a stranger,
      and two such reads raised `intruder_detected`.
    - `background_monitor`'s 180 s F-19 grace was stamped by the ambient
      camera alone. At `D:348` the alert reached his phone while he was saying
      wake words (`D:337`, `D:367`) and the gesture camera was watching him.
    - Its absence path acted on ambient's "no person for 30 s" alone, so
      "stepped away" played a second before "jarvis stop" (`D:527-534`).
  - **The fix.**
    - Ambient: only a face that was found and scored below the SFace
      threshold is "Unknown Person". A body with no detectable face is
      labelled `FACE_NOT_VISIBLE`. It restarts the 30 s absence clock but
      neither raises nor clears the intruder flag, so a real stranger who
      turns away stays flagged. The HUD still gets `identity: None` for it.
    - Monitor: each cycle reads the gesture daemon's owner verdict
      (`presence_probe.at_desk()`, fresh within 10 s, pushed every face
      check). A sighting refreshes the 180 s grace.
    - Monitor: a `THINKING` voice state in the owner's session (an utterance
      was captured) also refreshes it. `LISTENING`/`THINKING` count as voice
      activity.
    - Monitor: an absence locks only after no person, no owner sighting and
      no voice activity for 30 s (`JARVIS_ABSENCE_QUIET_S`).
  - **Proof.** New `test_presence_grace.py`, 18/18.
    - Ambient is driven through `_tick()` with fake detector and identifier.
      36 s of a faceless body never sets the flag. A below-threshold face
      still sets it on the second read. A flagged stranger who turns away
      stays flagged.
    - The monitor is driven through `_check_cycle()`. A gesture sighting or
      an owner voice turn holds the intruder alarm. Another user's turn does
      not. With nothing vouching, the alarm and the phone alert still fire.
    - No "stepped away" while he talks or the gesture camera sees him. It
      still locks after 30 quiet seconds.
    - Against HEAD it scores 8/16: "no intruder flag from a faceless body
      ([False, True, True, True, True, True])".
  - **Affected harnesses, all green:** `test_ambient_presence` 62/62,
    `test_proactive_rules` 134/134, `test_lockdown_exits` 84/84,
    `test_camera_owner` 68/68, `test_review_batch5` 72,
    `test_live_gate_session4` 100, `test_ambient_camera` 15,
    `test_conversational_truthfulness` 151, `test_partner_messaging` 36/36.
  - **UNPROVED LIVE.** The next run should show no intruder raise or phone
    alert while he sits at the desk looking at the screen.
- **fix(proactive): return greeting speaks and clears SECURITY_LOCKED.**
  This fixes the 22:09:51 HUD screenshot at 214046: "Welcome back, sir. ...
  Unlocking the interface now." shown under STATUS: SECURITY_LOCKED, and
  never spoken.
  - **What was wrong.** There were three faults, one per layer.
    - `barge_in.trigger` always set INTERRUPTED then LISTENING. "jarvis stop"
      on the proactive "stepped away" line (`D:527-534`) came from STANDBY,
      so no voice turn was waiting to capture, and the state stayed
      LISTENING.
    - `orchestrator.decide` turns a PROACTIVE stimulus during LISTENING into
      SHOW: HUD-only and never retried. So the greeting reached the screen
      and not the speaker. No decision was logged, so the desk log could not
      say why.
    - `App.jsx`: the absence lock frame is proactive and its status starts
      with `security_`, so it put the UI to sleep. The unlock frame is
      proactive too, and the asleep gate (`:417`) dropped it.
  - **The fix.**
    - `barge_in` D6: LISTENING only inside a voice turn (`TURN_STATES` =
      LISTENING/THINKING/EXECUTING/SPEAKING). Otherwise the state goes back to
      what it was (STANDBY here). `main.py` passes
      `voice_state=_ORCHESTRATOR.voice_state` through `start_barge_in`.
    - `orchestrator`: a greeting (`kind == "greeting"`) DEFERs while he is
      mid-turn, for its own 20 s ttl, and is spoken when the turn ends.
      Other proactive lines stay SHOW. Every decision with something to say
      or show is logged as `[ORCH] decision <VERDICT> why=... kind=...
      state=...`, including dedup and expiry drops.
    - `background_monitor` marks its unlock frame `unlock: True`. `App.jsx`
      arms `proactiveLockRef` on a proactive `security_locked` frame. Only a
      frame carrying that marker passes the asleep gate while the ref is
      armed. It disarms the ref and wakes the UI back up. Any session frame
      disarms it too. A generic proactive `online` revert still cannot unlock
      an absent-locked UI.
  - **Proof.** New `test_proactive_return.py`, 29/29.
    - It drives the real `BargeIn` on a real `EventBus`: from STANDBY or
      OFFLINE the state is restored, and from SPEAKING or THINKING it goes
      to LISTENING.
    - It drives the real `Orchestrator`: a greeting mid-turn DEFERs and is
      spoken on the next tick after STANDBY. It is dropped and logged after
      21 s. A non-greeting stays SHOW. A dedup drop is logged. A gesture
      intent logs nothing.
    - It replays the 214046 sequence (barge, then greeting). It checks the
      monitor's lock/unlock frames and pins the App.jsx gate and ref
      branches.
    - Against HEAD it scores 8/29: "after 'jarvis stop' on a proactive line
      the state is STANDBY (LISTENING)".
  - **Affected harnesses, 44 run, all green:**
    - `test_barge_in` 93/93, `test_orchestrator` 59/59,
      `test_voice_session` 69/69, `test_wake_kws` 42/42,
      `test_proactive_rules` 134/134, `test_hud_source_states` 67/67,
      `test_ws_hub` 52/52, `test_lockdown_exits` 84/84.
    - All 32 other harnesses that read `main.py` are green.
  - **Frontend.** `npm run build` exits 0. `npx eslint src/App.jsx` exits 1
    with the same 6 errors as HEAD (2 `no-unused-vars`, 4
    `react-hooks/set-state-in-effect`) and none new.
  - **UNPROVED LIVE.** Barge a proactive line, leave, and come back: the
    greeting should be spoken, the HUD should leave SECURITY_LOCKED, and
    the log should carry the `[ORCH] decision` lines.
- **feat(gesture): owner check holds mid-gesture while the hand is
  tracked.** This is **Kaustav's decision, 2026-12-23**: "should the owner
  check hold mid-gesture while the hand is tracked continuously? It trades
  security for smoother control. == yes".
  - **Why.** At 214046 SFace lost his face whenever he looked down at his
    hand. The 3.5 s `OWNER_GRACE_S` ran out mid-gesture, `_handle_intents`
    denied, and the two-finger scroll stopped partway.
  - **What it does.** The new `OwnerHold` in `gesture_daemon` arms on a frame
    where the raw owner verdict is good, the hand is in view and the engine is
    engaged. The hands keep the owner verdict while all of these stay true:
    - the hand stays tracked, with no gap over the engine's own
      `lost_grace_s` (0.25 s);
    - the engine stays engaged;
    - no stranger is confirmed.
  - Any break disarms the hold, and only a fresh owner sighting re-arms it.
  - Unlocking the soft lock still needs the raw verdict.
  - `[GESTURE] owner check HELD` / `hold ended` is logged on each
    transition.
  - `JARVIS_GESTURE_OWNER_HOLD=0` restores the strict gate.
  - **The security cost, accepted by him.** Once armed, a hand that never
    leaves the frame keeps control without a face check. Only a confirmed
    stranger, a lost hand or a disengage ends it.
  - **Proof.** New `test_gesture_owner_hold.py`, 20/20.
    - Unit cases: control is kept through 10 s on one sighting. A 0.2 s
      dropout keeps it. A 0.5 s loss, a confirmed stranger or a disengage
      breaks it until the next sighting. It never arms without an owner,
      and the switch-off is strict.
    - An AST pin shows `_session` feeds `hold.update` after
      `engine.process(pts)` and gives `hands_owner_ok` to `_handle_intents`
      only. The locked branch still tests raw `owner_ok`.
    - Against HEAD it scores 2/14.
  - **Affected harnesses, all green:** `test_face_unmirrored` 28/28,
    `test_gesture_mirror` 22/22, `test_gesture_engine` 91/91,
    `test_gesture_click` 12/12, `test_gesture_reticle` 10/10,
    `test_gesture_dropout` 23/23, `test_gesture_roi` 29,
    `test_gesture_camera` 61, `test_perception_proc` 91/91,
    `test_live_gate_session4` 100, `test_lockdown_exits` 84/84,
    `test_camera_owner` 68/68, `test_review_batch5` 72,
    `test_cursor_overlay` 61, `test_single_source` 27, `test_shm_frame`
    35/35, `test_gesture_calibration` 48.
  - **UNPROVED LIVE.** A long two-finger scroll while he looks at his hand
    should run to the end, with `owner check HELD` in the log.
- **fix(voice): capture threshold, TIMEOUT diagnostics, and a cached "Yes,
  sir?".** This is WP-4.8 run 214046 item 4.
  - **What was wrong.**
    - `recorder.py` returned "TIMEOUT" with no line, on both the hub path and
      the legacy path, so a missed command left no trace.
    - The onset threshold was computed once per capture from
      `hub.noise_floor()`. `AudioHub` tracked that floor on every frame up to
      3x itself, so his own "Yes, sir?" ramping up through the speaker
      dragged it up. The harness measures 0.0020 -> 0.0185, which puts the
      next onset threshold at 0.052, above his normal voice.
    - Once speech began, a frame counted as silence unless it beat that same
      onset threshold. Soft trailing words, and the quiet restart after a 2 s
      mid-sentence pause, ran the 2.5 s pause clock and cut him off.
    - "Yes, sir?" was synthesised by the cloud voice on every wake, and
      capture only opens after it plays.
  - **The fix.**
    - Every TIMEOUT prints `[EARS] TIMEOUT (hub|legacy): ... onset_thr=
      floor= floor_at_open= peak= peak/thr=`. `capture_utterance(diag=)`
      fills the values.
    - `AudioHub(is_speaking=...)` freezes the floor while JARVIS speaks and
      for 0.5 s after. `main.py` passes `speaker.is_system_speaking`.
    - Before speech, the onset threshold follows the live floor frame by
      frame.
    - From onset, silence means under `end_threshold`: 6 dB below onset
      (`END_HYST_DB`), but never within 3 dB of the floor (`END_MIN_DB`). A
      hum just above the floor still ends the capture. The F-33 pause and
      limit values are unchanged.
    - `speaker.CACHED_PHRASES` ("Yes, sir?", "Yes, Madam?") are synthesised
      once at boot (`prewarm_phrases`, a lifespan task) and replayed from
      memory. The cache is keyed on the text. An offline-voice stand-in is
      never cached.
    - **Residual.** Capture still opens after the ack has played (about
      0.6 s from memory). Speech over the ack itself is not kept, because
      that audio carries the ack's echo.
  - **Proof.** New `test_capture_threshold.py`, 27/27.
    - The TIMEOUT diag and line, plus pins on both branches.
    - A real `AudioHub` fed the floor, then an echo ramp, then the tail.
    - The onset threshold tracks a settling floor.
    - Speech, a 2 s pause and a soft restart make one capture. 3 s of soft
      trailing words are kept. A hum still ends the capture.
    - The real `speaker.speak_text` with a 1 s fake cloud synth: the second
      ack makes no synthesis call and is ready in 0.35 s.
    - Against HEAD it scores 2/19: "'Yes, sir?' through the speaker leaves
      the floor alone (0.0020 -> 0.0185)" and "one capture ... (ok,
      3.80 s)".
  - **Affected harnesses, all green:** `test_capture` 48/48,
    `test_audio_hub` 45/45, `test_speech_engine` 124/124,
    `test_speaker_errors` 5, `test_turn_latency_stages` 45/45,
    `test_speculative` 63/63, `test_stall_monitor` 20/20, `test_barge_in`
    93/93, `test_voice_session` 69/69, `test_wake_kws` 42/42,
    `test_proactive_return` 29/29, `test_proactive_rules` 134/134,
    `test_answer_provenance` 50/50, `test_live_gate_session4` 100,
    `test_single_source` 27, `test_log_encoding` 11,
    `test_live_gate_session2` 168, `test_voice_loop_owner` 66/66,
    `test_loop_hygiene` 28/28, `test_desk_fixes` 93/93.
  - **UNPROVED LIVE.** Things to check on the next run:
    - "Yes, sir?" followed at once by a command lands in one capture.
    - `wake acknowledgements cached: 2/2` appears at boot.
    - Every miss has an `[EARS] TIMEOUT` line.
    - A Step-4 sentence with a 2 s pause arrives whole.
- **fix(gesture): the OS pointer goes through the engine filter, with gesture
  diagnostics.** WP-4.8 run 214046, Step 7: the HUD pointer inside Chrome was
  steady, and the desktop cursor was not.
  - **What was wrong.**
    - The absolute OS cursor (`_update_move`) ran its own One-Euro filter. It
      was fed only on frames where the raw pose was an open palm, while the
      HUD's `_reticle` filtered every frame.
    - One frame where a finger read as curled starved that filter. It also
      dropped the easing anchor, so the next frame snapped the full gap. In
      the harness that snap is 0.0162 against a normal step of 0.0043.
    - The G5.5 precision easing ran on raw centroid speed, so landmark
      jitter counted as motion.
    - `PointerBackend` sent each target as it came, so the cursor stepped.
    - The log named neither the mapping mode nor the sensitivity in force.
      The file says 3.0 and the engine caps it at 2.0.
  - **The fix.**
    - `GestureEngine.filtered_xy` / `filtered_v` are the continuous filtered
      point and speed, updated in `_reticle` on every hand frame.
      `_update_move` targets that point and eases on that speed. The old
      `_move_prev_*` anchor is gone.
    - A non-palm frame still holds the cursor: that freeze is G2's
      drag-select guard. The filter keeps running underneath, so nothing
      snaps afterwards.
    - `PointerBackend` glides on absolute moves. Each `execute()`, one per
      frame, covers half the remaining gap (`JARVIS_POINTER_GLIDE`, default
      0.5, 0 = old behaviour). The cursor lands exactly within 0.0005.
      A click, right click or grab lands on the target first, never a
      midpoint. A sub-pixel change sends nothing. `release_all` and
      `disengaged` end the glide. Relative moves are unchanged.
    - `gesture_daemon` logs one startup line:
      `[GESTURE] pointer mapping=absolute box=35% of the frame
      sensitivity=3 effective=2 (capped) smooth(...) deadzone= precision=
      glide=` (relative mode names gain/accel).
    - `EngagedLog` adds `[GESTURE] dropout: hand back after N s
      (engaged=yes|no)` or `... hand lost N s - disengaged` for gaps of
      0.1 s or more while engaged. It also adds `[GESTURE] DENIED while
      engaged: owner not verified (last owner sighting N s ago) - control
      released`. Each is one line per event, never one per frame.
  - **Proof.** New `test_gesture_os_pointer.py`, 43/43. Against HEAD it
    scores 12/24.
    - One flicker frame: worst step 0.0057 vs 0.0043 (HEAD 0.0162). It
      trails at most the one step it held (0.0042; HEAD 0.0079).
    - Resting tremor over 20 seeds: a flicker every 9 frames adds 0.0003 to
      the OS spread (HEAD 0.0053, doubling it to 0.0080).
    - **The absolute spread-limit checks pass on HEAD too.** Worst
      tremor-only is 0.0039, against the 0.008 HUD limit, so they are
      regression guards. The flicker-adds-shake check is the one that fails
      first.
    - Also covered: the glide lands, clicks land on the target, glide 0
      passes through, the env clamp, the startup line plus its `_session`
      pin, dropout and denial lines.
  - **Seen on the way.** The HUD reticle's own spread over 20 seeds peaks
    at 0.0084, over its 0.008 limit. `test_gesture_reticle` uses seed 7
    only. Not touched here.
  - **Affected harnesses, all green:** `test_gesture_engine` 91/91,
    `test_gesture_reticle` 10/10, `test_gesture_click` 12/12,
    `test_gesture_dropout` 23/23, `test_gesture_owner_hold` 20/20,
    `test_face_unmirrored` 28/28, `test_gesture_mirror` 22/22,
    `test_lockdown_exits` 84/84, `test_shm_frame` 35/35,
    `test_gesture_camera` 61, `test_camera_owner` 68/68,
    `test_review_batch5` 72, `test_perception_proc` 91/91,
    `test_screen_context` 59/59, `test_live_gate_session4` 100,
    `test_single_source` 27, `test_gesture_calibration` 48,
    `test_ambient_camera` 15, `test_calibrate_gesture` 14/14,
    `test_cursor_overlay` 61, `test_gesture_roi` 29.
  - **UNPROVED LIVE.** Things to check on a Step-7 run:
    - The startup `pointer mapping=` line appears.
    - A resting hand on the desktop holds the cursor as still as the HUD.
    - Every drop or denial leaves a line.
- **feat(latency): latency records for action and delegated turns, with a
  per-step breakdown.** Run 214046 measured `first_token_ms` p50 4.05 s and
  1.81 s from first sentence to audio. The log said nothing about where
  either went.
  - **What was wrong.**
    - `_stream_voice_turn` published `[VOICE_LATENCY]` only at the end of a
      spoken turn.
    - Its two early returns published nothing: an action reply, and a stream
      that failed before its first sentence. So every action turn, and every
      turn delegated to `process_command` that came back as an action, was
      missing from `measure_latency`.
    - Nothing timed the steps between endpoint and first token, or the first
      clip's synthesis.
  - **The fix.**
    - Every exit publishes exactly one record with a `path`: `stream`,
      `action`, `fallback`, or the brain's own lane, `delegated` /
      `fast_path`, which wins.
    - Action records carry `action_ms` (endpoint to the action decision) and
      no `first_audio_ms`, because the dispatch speaks later and is not
      timed here.
    - `modules/turn_timing` opens a per-turn record (`begin_turn` /
      `end_turn`, a ContextVar). It reaches the brain thread through
      `asyncio.to_thread` and the speaker's synth tasks. It does not reach
      the speculative stream's thread or speech outside the turn.
    - The steps are DURATIONS, not stamps:
      - `classify_intent_ms`: summed over the two voice-path call sites
        (`process_command`, `_stream_turn_messages`). `process_stream`
        serves only `streaming_daemon` and is left alone, because
        `test_conversational_truthfulness` lifts it into a bare namespace.
      - `ollama_probe_ms`: the router's real `/api/ps` probe only, never a
        TTL cache hit.
      - `main_llm_ttft_ms`: model call to first chunk, including any probe
        that call made.
      - `process_command_ms`: a delegated turn run whole.
      - `tts_synth_ms`: the first clip.
    - `LatencyPayload` gains `path`, `action_ms` and those five fields.
    - `measure_latency` reports turns by path ("untagged" = records written
      before this) and an untargeted steps table. The five judged stages and
      their verdict are unchanged.
    - **Not covered.** A speculative hit's steps (that brain ran in its own
      thread) and the speech of an action's results.
  - **Proof.** New `test_latency_paths.py`, 60/60.
    - The turn record: sum / first-only / first lane wins. It reaches
      to_thread and tasks but not a plain thread, and nothing is written
      after `end_turn`.
    - The lifted `_stream_voice_turn`: action / delegated (action and
      spoken) / stream / fallback each publish one tagged record with their
      steps, and turns don't share steps.
    - The real producers: the brain notes classify/ttft/lane, the router
      probe is timed once with `requests.get` stubbed, and the real
      `speaker.speak_stream` times the first clip only.
    - `measure_latency` parses old and new records from both log formats
      with 0 malformed. Steps never change the verdict.
    - Against HEAD it scores 16/51.
  - **Affected harnesses, all green before the full run:**
    `test_turn_latency_stages` 45/45, `test_stream_turn` 52/52,
    `test_speculative` 63/63, `test_latency_soak` 45/45,
    `test_voice_session` 69/69, `test_speech_engine` 124/124,
    `test_capture_threshold` 27/27.
  - **Full suite after B1-B3:** `175/175 harnesses green | 6877 checks
    passed, 0 failed | 360.1s`.
    - The first full run was 174/175. `test_conversational_truthfulness`
      lifts `process_stream` into a bare namespace, and timing that site
      raised `NameError: _turn_timing`.
    - That site is not on the voice path, so it was reverted rather than
      widening the harness. The harness is back to 151/0.
  - **UNPROVED LIVE.** On the next run, `measure_latency` should show
    `paths=` with action turns in it, and the steps table should split the
    4.05 s.
- **WP-4.8 live run 000541 (2026-12-24, 00:05 to 00:42, 37 min).** This was
  the first run after `0b4942c`, so Batch A (`06e26bf`, `9224c2c`, `09a2ac1`,
  `a03fbf3`) and Batch B (`ccc0873`, `4334585`, `0b4942c`) were all live. The
  log is `jarvis-backend/logs/desk-20261224-000541.log`, cited as `G:`. `G:`
  numbers are `grep -n` lines; PowerShell's `Get-Content` counts 2 more after
  `G:69`, because that line holds a carriage-return progress bar. Kaustav's
  live notes are included and marked as his.
  - **PROVED PASS LIVE:**
    - **Stability, 37 min.**
      - 0 watchdog restarts: `watchdog.log:825` shows start #1 only.
      - 0 crash tracebacks.
      - 8 Groq 429s, each a one-line key rotation with no failed turn
        (`G:213`, `G:240`, `G:503`, `G:526`, `G:559`, `G:586`, `G:640`,
        `G:661`).
      - Clean authenticated shutdown (`G:985-1001`, `watchdog.log:826-828`).
    - **`06e26bf`.** No gesture stranger alert fired in 37 min. One was
      suppressed inside the owner's 90 s grace (`G:352`). Run 214046 had five
      denials and an intruder lockdown.
    - **`9224c2c`.** No intruder alert and no lockdown. The one "stepped
      away" (`G:712`, 00:25:13) is the Step 10 walk-out.
    - **`09a2ac1`.**
      - The return greeting was spoken: the `[ORCH] decision ...
        kind=greeting` line and its `[JARVIS]` line (`G:958-959`, 00:41:16).
        Kaustav confirms he heard "Welcome back, sir..." aloud. In 214046 it
        was silent.
      - 5 `[ORCH] decision` lines (`G:301`, `G:323`, `G:447`, `G:712`,
        `G:958`).
      - 3 barge-in state restores outside a voice turn (`G:256`, `G:451`,
        `G:966`).
    - **`0b4942c`.** All four paths published a record with its steps:
      `delegated` (`G:208`), `stream` (`G:290`), `action` (`G:561`) and
      `fast_path` (`G:576`). Each has its `[VOICE.LATENCY]` JSONL echo.
    - **Step 6.** An open palm cut the jet-engine answer,
      `reason=gesture spoken_chars=206` (`G:292`).
    - **Step 8 (`9fb2c5d`).** "can you fix the error on my screen" was forced
      to `read_screen` with no model asked (`G:575`). It was a `fast_path`
      turn of 684 ms (`G:576`), and the ZeroDivisionError was quoted with a
      fix (`G:588`).
    - **Step 9 with the TV off (`fa57725`).** `tv_volume mute` (`G:663`)
      timed out twice (`G:673`, `G:677`). He answered with the likely causes
      and the detail (`G:679`).
    - **Step 5 by "hey jarvis".** Voice barge-in silenced him in 32, 24 and
      2 ms (`logs/jarvis-20261224.jsonl` rows 59-60, 97-98 and 118-120).
  - **MEASURED.** Kaustav ran `tools/measure_latency.py --since
    2026-12-24T00:15:00`. It exited 1 with 8 turns
    (`paths=action:2 delegated:2 fast_path:1 stream:3`). The full log has 11
    turns.

    | Stage | p50 | p95 | Target | Verdict |
    |---|---|---|---|---|
    | `wake_ms` | 0 ms | 1 ms | 300 ms | OK |
    | `stt_ms` | 687 ms | 1126 ms | 400 ms | **MISS** |
    | `first_token_ms` | 4640 ms | 5015 ms | 900 ms | **MISS** |
    | `first_sentence_ms` | 4434 ms | 4685 ms | 900 ms | **MISS** |
    | `first_audio_ms` | 5557 ms | 5863 ms | 1250 ms | **MISS** |

    - Steps, p50: `classify_intent_ms` 1758 ms, `main_llm_ttft_ms` 1379 ms,
      `tts_synth_ms` 1024 ms, `process_command_ms` 4038 ms, `action_ms`
      4999 ms.
    - `ollama_probe_ms` p50 is 602 ms, and it sits inside
      `classify_intent_ms`. Classify is the turn's first light-tier call, and
      Ollama was not running (`G:60`), so every probe ran to its 0.6 s
      timeout.
    - On stream turns, 0.69 to 1.66 s of `first_token_ms` is not covered by
      stt + classify + ttft (`G:290`, `G:488`, `G:507`, `G:643`).
  - **REMAINING GAPS:**
    - **Step 10 took about 10 s (his note; the target is 3 s).** The HUD's
      `SECURITY_LOCKED` was not checked. No log line marks the moment he sat
      down, so the log can't measure the delay.
    - **The capture onset clamp rejects his speech.** The floor read
      `0.0000` on all six TIMEOUTs, so the onset sat on the 0.0046 clamp.
      Speech peaks of 0.0043 and 0.0035 were rejected (`G:165` peak/thr
      0.94, `G:174` 0.77). Inside the `G:165` window the KWS heard "hey
      jarvis" (`G:160`).
    - **Minor.**
      - "...the error you can see on my own screen" (`G:516`) missed the
        fast-path regex, because "my own" breaks it.
      - "ok" re-ran `read_screen` (`G:596-614`).
      - The `a03fbf3` hold released control mid-gesture twice: after a
        0.29 s dropout (`G:380-381`), and at `G:350-351` with no dropout line
        and no logged reason.
    - **Not exercised:** Step 4 (the 2 s pause), Step 9 with the TV on, and
      the Mousumi bridge (`3f20099`, `5d3ce35`, `76cd2de`).
  - **WP-4.8 stays open.** Step 4, Step 7 (the log has no pointer or click
    line, so OS and HUD need his check), Step 9 with the TV on, and Step 10
    (3 s, and the HUD state) are owed.
- **perf(router): a dead Ollama is probed once a minute, and every answered
  call names its provider.** Sprint batch 1, P1, from the 000541 diagnosis.
  - **What was wrong.**
    - `_local_state` reused a probe result for 5 s, whatever it said
      (`LOCAL_PROBE_TTL`). Turns are further apart than that.
    - Ollama was not running in 000541. A refused connect on Windows loopback
      does not return fast, so every probe ran to its 0.6 s timeout. Each LLM
      turn paid `ollama_probe_ms` 601 ms (p50) inside `classify_intent_ms`.
    - No line said which provider answered a call. The run had eight Groq 429s
      and no way to tie a latency number to a provider.
  - **The fix.**
    - A "down" answer is reused for `LOCAL_DOWN_TTL` (60 s;
      `JARVIS_LOCAL_DOWN_TTL` overrides it). warm, cold and unknown keep the
      5 s reuse.
    - `_warm_local` still clears the cache. A local answer now clears a cached
      "down" too, so an Ollama that came up is believed at once.
    - The boot preflight is untouched; it runs its own probe. `_route_order`
      is still the only caller of `_local_state`.
    - Every answered call prints `[LLM] <provider> answered model=<id> <n> ms
      (whole reply | first chunk)`. For a stream the time is to its first
      chunk. OpenRouter and NVIDIA name the list model that actually
      answered.
  - **Proof.** New `test_router_probe_telemetry.py`, 23/23. Nothing dials, and
    `dotenv` is stubbed.
    - **Correction (made in the P3 commit).** As first committed, the harness
      still let `llm_router`'s import-time `Settings()` (`_brain_settings`,
      `llm_router.py:110`) parse `.env` through pydantic-settings. No value
      was printed or used. It now sets `env_file` to None first.
    - A refused probe is made once in 60 s, and the next turn records no
      `ollama_probe_ms`. It probes again at 61 s.
    - warm is re-probed after 5 s. `_warm_local` and a local answer both clear
      a cached down.
    - One answer line per call, naming the provider, model and ms. A failed
      leg leaves none. A stream is timed to its first chunk. A list-walking
      leg names the second model when the first fails.
    - Against HEAD it scores 12/21.
  - **Affected harnesses, all green:** `test_latency_paths` 60/60,
    `test_urgency_budget` 12/12, `test_speculative` 63/63, `test_desk_fixes`
    93/93, `test_agent_core` 47/47, `test_tool_call` 52/52,
    `test_boot_preflight` 109, `test_llm_failover` 70, `test_screen_context`
    59/59, `test_cloud_breaker` 32/32, `test_nvidia_provider` 51/51,
    `test_live_gate_session4` 100, `test_ram_budget` 49, `test_single_source`
    27, `test_model_ids` 8/8, `test_live_gate_session2` 168,
    `test_router_warm` 18/18, `test_groq_no_sdk_sleep` 27/27.
  - **UNPROVED LIVE.** With Ollama off, the next run should show
    `ollama_probe_ms` on at most one turn a minute, and an `[LLM]` line for
    every model call.
- **perf(speaker): the wake-up tone plays during synthesis, and tts_synth_ms
  is split into net and decode.** Sprint batch 1, P2, from the 000541
  diagnosis.
  - **What was wrong.**
    - On all four stream turns in 000541, first_audio - first_sentence -
      tts_synth came to 151-152 ms. That is `jarvis_tts_prepad_ms` (150).
    - `_PygameOutput.start()` played a 30 Hz tone to wake a speaker idle for
      2 s. It then slept the tone out before the first word, after the clip
      was already synthesised.
    - tts_synth_ms (1024 ms p50) did not say whether the time went to the
      cloud voice or to the decode for the AEC reference.
  - **The fix.**
    - `begin_prepad()` starts the tone when the first clip's synthesis starts.
      `start()` waits only for what is left of it, which is nothing once
      synthesis is longer than the tone.
    - A fast or cached clip still gets the full 150 ms wake-up.
    - A tone more than 2 s old does not count, and the serial wake-up plays
      as before. An output without `begin_prepad` (every test fake) is left
      alone.
    - The first clip also records `tts_net_ms` (the voice's reply, edge-tts or
      the offline voice) and `tts_decode_ms` (the decode to 16 kHz PCM).
      `tts_synth_ms` still covers both.
    - Both steps are in `turn_timing.STEPS`, `LatencyPayload` and
      `measure_latency.STEPS`.
    - **AEC guard.** The decode stays before playback, so the clip's PCM is in
      the AEC reference from its first sample. Moving it would let barge-in
      hear his opening syllable as someone else talking.
  - **Proof.** New `test_tts_prepad_overlap.py`, 21/21. It drives the real
    `_PygameOutput` over a fake mixer. No sound, no network, and settings are
    stubbed so `.env` is never read.
    - A 200 ms clip: the tone starts inside synthesis, and the first word
      follows synthesis by under 80 ms (measured 1 ms; HEAD 152 ms).
    - A 30 ms clip still waits out the tone (150 ms).
    - No tone when the speaker just talked, for the second clip, or with
      prepad 0. A stale early tone falls back to the serial wake-up.
    - The AEC reference: the PCM is decoded before `start()`, the first push
      lands within one poll of play, and all 800 samples reach it.
    - `tts_net_ms` 60 and `tts_decode_ms` 31 come from the first clip, not
      the second. They are published, carried by the payload, and aggregated
      by `measure_latency`.
    - Against HEAD it scores 13/21.
  - **Affected harnesses, all green:** `test_latency_paths` 60/60,
    `test_capture_threshold` 27/27, `test_turn_latency_stages` 45/45,
    `test_stall_monitor` 20/20, `test_barge_in` 93/93, `test_speech_engine`
    124/124, `test_latency_soak` 45/45, `test_answer_provenance` 50/50,
    `test_live_gate_session4` 100, `test_single_source` 27,
    `test_speaker_errors` 5, `test_stream_turn` 52/52, `test_speculative`
    63/63, `test_contracts` 68/68.
  - **UNPROVED LIVE.** The next run should show first_audio - first_sentence -
    tts_synth near 0 ms instead of ~151 ms. It should also show
    `tts_net_ms` + `tts_decode_ms` in every turn that speaks. Barge-in on his
    first syllable still needs his check.
- **perf(brain): a streamed turn reads its memory while classify_intent
  waits, and records context_ms.** Sprint batch 1, P3, from the 000541
  diagnosis.
  - **What was wrong.** `_stream_turn_messages` ran four things one after
    another before it could build the prompt:
    - the semantic recall (Chroma)
    - the episodic recall (Chroma)
    - classify_intent, an LLM call at 1758 ms p50
    - the long-term memory read (SQLite)
  - **The fix.** `_start_turn_context` starts the reads on a bounded pool
    (`turn-ctx`, 4 workers, lazy) before classify_intent. Its `join()` runs
    after classify, before `build_dynamic_prompt`.
    - The two Chroma reads share one worker and run one after the other. Both
      collections live in the same on-disk store, and concurrent reads
      through it have never been exercised here. Overlapping them with
      classify is the saving either way.
    - The SQLite read gets its own worker. `get_relevant_memories` opens a
      connection per call. The DEK cache can race only to the same value
      (DPAPI unwrap, stateless AES-GCM).
    - **Persona stays inline, against the spec.** `get_persona_instructions`
      returns constant strings (`brain.py:1234-1261`); it has no I/O to hide.
    - Each read runs in `contextvars.copy_context()`. The collaborators are
      looked up as module globals at call time, so the harness fakes still
      apply.
    - A read's exception (MemoryLockedError) is raised again by `join()`, as
      it was inline.
    - `context_ms` is the reads' wall time. It is in `turn_timing.STEPS`,
      `LatencyPayload` and `measure_latency.STEPS`.
  - **Proof.** New `test_turn_context_parallel.py`, 24/24. Settings are kept
    off `.env`.
    - classify 200 ms + reads 200 ms finish in 0.201 s. HEAD takes 0.601 s.
    - The reads run on `turn-ctx` inside classify's span, and classify stays
      in the caller. The Chroma reads share a worker and do not overlap.
    - The `build_dynamic_prompt` arguments and the messages are identical,
      slot by slot.
    - context_ms 200.7 is recorded, and classify_intent_ms stays its own. A
      locked store still raises. There is one pool, of 4 workers.
    - context_ms is published and aggregated.
    - Against HEAD it scores 14/24.
  - **Affected harnesses, all green** (35): `test_stream_turn` 52/52,
    `test_speculative` 63/63, `test_conversational_truthfulness` 151,
    `test_intent_fallback` 22, `test_user_memory_isolation` 21/21,
    `test_partner_log_privacy` 3/3, `test_screen_error_intent` 59/59,
    `test_latency_paths` 60/60, `test_turn_latency_stages` 45/45,
    `test_romanise_nudge` 15, `test_claims_guard` 103,
    `test_live_gate_session2` 168, and 23 more that import brain.
  - **UNPROVED LIVE.** The next run should show `context_ms` on stream turns,
    and first_token should drop by the reads' former serial cost.
- **perf(llm): one Groq and one Gemini client per key, and an opt-in fast
  classify route.** Sprint batch 1, P4, from the 000541 diagnosis.
  - **What was wrong.**
    - `groq_key_manager._client` built a new Groq client (connection pool,
      TLS handshake) on every attempt.
    - `_run_with_gemini_rotation` called `genai.configure()` on every attempt.
      configure is process-global and empties the SDK's client cache
      (`google/generativeai/client.py:222`), so every Gemini call rebuilt its
      transport.
    - A `GenerativeModel` binds its client lazily (`generative_models.py:316`).
      With two threads on two keys, a request could go out on the other
      thread's key.
    - classify_intent (1758 ms p50) ran on the same thinking models as the
      reply.
  - **The fix.**
    - **Groq.** One client per key, under a lock, still `max_retries=0`. The
      cache is keyed on the constructor as well, so a harness that swaps
      `Groq` for a fake still gets fresh clients.
    - **Gemini.** A key's client is built once under `_gemini_lock`.
      configure runs only then, and only when the configured key changes.
      Returning to a key whose client is cached does not configure at all.
    - Each model is bound to its key's client inside the lock. Models are
      reused per (key, model, prompt, config), bounded at 32.
    - `_call_gemini` and the vision leg both build through `_gemini_model`.
      The rotation hands each attempt's key over a thread-local.
    - **Classify.** classify_intent passes `purpose="classify"`. Three flags
      apply to classify only, and are read on every call:
      - `JARVIS_CLASSIFY_GEMINI_MODEL`
      - `JARVIS_CLASSIFY_GROQ_MODEL`
      - `JARVIS_CLASSIFY_REASONING_EFFORT`, sent only to a Groq gpt-oss model
    - **Unset, nothing changes.** No model id is written in the code, since
      ids rot. The local leg is never overridden.
    - A failure under an override does not open the provider's shared breaker,
      so a bad classify-only id cannot take the provider away from the reply.
      The boot preflight does not check the override ids yet.
  - **Defects caught on the way.**
    - The first draft named its configure tracker `_gemini_configured`, which
      shadowed the existing `_gemini_configured()` function.
      `test_llm_failover`, `test_cloud_breaker`, `test_nvidia_provider` and
      `test_tool_call` all failed on `'NoneType' object is not callable`. It
      is now `_gemini_configured_for`.
    - `test_live_gate_session4`'s pin counted the literal
      `_groq_reasoning_kwargs(GROQ_MODEL)` twice. It now checks
      `_call_groq`'s own body for the shared `**reasoning` spread. The new
      harness checks the kwargs actually sent, streamed and not.
  - **Proof.** New `test_llm_client_reuse.py`, 34/34. Fakes only, and
    settings are kept off `.env`.
    - Groq: three calls on one key build one client, the same one as
      `brain.client`, with max_retries 0. A rotating 429 builds two clients,
      not four. Eight threads at once build one.
    - Gemini: one key configures once (HEAD: 3×) and reuses its model. A new
      key configures once, and a known key does not. A quota error rotates
      onto key 2's client. A stream uses the bound client.
    - Gemini: two threads on two keys send all 20 requests on their own key.
      The model cache stays at 32. A configure-only fake still rotates.
    - Classify: with no flags, a strict six-argument leg is reached unchanged.
      With flags, classify gets its model and `reasoning_effort=low`, while
      the reply, streamed and not, keeps the default model and reasoning
      format.
    - Classify: effort is never sent to a non-reasoning model. A bad effort is
      ignored with one warning. The Gemini flag picks the classify model.
      Only the reply's own failure opens the breaker.
    - Classify: classify_intent passes `purpose="classify"` (AST).
    - Against HEAD it scores 8/25.
  - **Affected harnesses, all green** (53): `test_llm_failover` 70,
    `test_groq_no_sdk_sleep` 27/27, `test_router_warm` 18/18,
    `test_boot_preflight` 109, `test_model_ids` 8/8, `test_intent_fallback`
    22, `test_latency_paths` 60/60, `test_tool_call` 52/52,
    `test_cloud_breaker` 32/32, `test_nvidia_provider` 51/51,
    `test_live_gate_session4` 100, `test_live_gate_session2` 168, and 41 more,
    P1-P3's harnesses included.
  - **UNPROVED LIVE.** The next run should show no `genai.configure` cost after
    the first call on each key, and Groq calls on reused connections. The
    classify flags stay unset until Kaustav picks ids from the LIVE catalogue
    and the preflight is taught to check them.
- **fix(voice): a digitally silent mic hears his quiet commands.** Sprint
  batch 2, P5, from the 000541 diagnosis.
  - **What was wrong.** His Realtek rear-panel input reads a hub floor of
    0.0000 between words. The onset threshold was then its clamp alone,
    `ENERGY_FLOOR` 150/32768 = 0.0046. His quieter commands peaked at
    0.0035-0.0043 and timed out.
  - **The fix.**
    - When the live floor is under `DIGITAL_SILENCE_FLOOR` (1e-4), the clamp
      drops to `QUIET_MIC_ONSET` (0.0025): `onset_clamp`, and a new
      `quiet_onset` argument on `capture_utterance`.
    - `_listen_hub` passes `quiet_onset_for_listen()`, which returns None
      when `JARVIS_STT_ENERGY_FLOOR` is set, so an explicit floor keeps the
      old clamp.
    - A mic with a measurable floor keeps its old threshold. Callers that do
      not pass `quiet_onset` (every existing harness) are unchanged.
  - **Proof.** New `test_quiet_mic_onset.py`, 11/11. Settings are kept off
    `.env`.
    - On a 0.0 floor, speech at 0.0035 and 0.0043 is captured, and the
      threshold reads 0.0025. 0.0002 noise still times out.
    - Floors 0.0005 and 0.002 give the same threshold as before.
    - With `JARVIS_STT_ENERGY_FLOOR=150`, the quiet clamp is off and 0.0035
      times out.
    - `_listen_hub` passes it (AST).
    - Against HEAD it scores 1/7: 0.0035 and 0.0043 time out at 0.00458.
  - **Affected harnesses, all green:** `test_capture_threshold` 27/27,
    `test_capture` 48/48, `test_voice_session` 69/69, `test_wake_kws` 42/42,
    `test_barge_in` 93/93, `test_audio_hub` 45/45, `test_speech_engine`
    124/124, `test_turn_latency_stages` 45/45.
  - **UNPROVED LIVE.** His quiet commands should open a capture. The
    `[EARS] TIMEOUT` line should read `onset_thr=0.0025` when the floor is
    0.0000. A rise in false captures on a silent mic needs watching.
- **fix(proactive): he comes back and is greeted and unlocked in seconds.**
  Sprint batch 2, P6, from Step 10 of the 000541 run.
  - **What was wrong.**
    - The welcome-back line came about 10 s after he sat down.
    - Ambient vision polled an empty room every 10 s, even while
      `user_absent` was set.
    - The first frame of a return often cannot name him. That `arrived`
      carries no identity, and `background_monitor` ignored the
      `identified` that followed. Only the 60 s poll could send the
      `unlock: True` frame and say "welcome back".
    - Nothing in the log marked the return, so the delay could not be
      measured.
  - **The fix.**
    - `ambient_vision`: while `user_absent` is set, the room is polled every
      `away_interval` (2 s, env `JARVIS_AWAY_POLL_S`). The 10 s idle pace is
      unchanged when nobody is away.
    - `ambient_vision` prints `[PRESENCE] <who> returned (via
      arrived|identified) after <n> s away at <time>` when a returning person
      is named.
    - `background_monitor` keeps an unnamed arrival pending for 120 s
      (`RETURN_IDENTIFY_WINDOW_S`). A `left` cancels it. An `identified`
      inside that window is handled as the arrival, with its `away_s`.
    - When the absence lock is up (`was_absent`) and the arrival names a
      known person, the event path calls the new `_welcome_back`. It clears
      `was_absent` and `absence_notified`, sends `unlock: True`, says the
      welcome-back line, and logs `[PRESENCE] return greeting + unlock sent`.
    - The 60 s poll now calls the same `_welcome_back`, so whichever door
      fires first leaves the other nothing to do.
    - Standby still only wakes the HUD. A stranger's name still unlocks
      nothing.
  - **Proof.** New `test_return_greeting.py`, 22/22. Settings and the
    `sensors` import's `load_dotenv` are kept off `.env`: 0 `Settings()`
    builds.
    - Away polling is 0.5 fps. An empty room with nobody away stays 0.1 fps.
    - An unnamed arrival followed by `identified` sends one `unlock: True`,
      says the welcome-back line once, clears `was_absent`, and logs both
      `[PRESENCE]` lines.
    - Repeat events, strangers, standby, a stale identification and an
      intervening `left` greet nobody.
    - The poll has no copy of the lines left (AST).
    - Against HEAD it scores 8/20: 0.1 fps while away, no unlock on the
      event path, no `[PRESENCE]` line.
  - **Affected harnesses, all green:** `test_live_gate_session4` 100,
    `test_proactive_return` 29/29, `test_presence_grace` 18/18,
    `test_conversational_truthfulness` 151, `test_lockdown_exits` 84/84,
    `test_camera_owner` 68/68, `test_proactive_rules` 134/134,
    `test_review_batch5` 72, `test_ambient_presence` 62/62,
    `test_partner_messaging` 36/36, `test_ambient_camera` 15.
  - **UNPROVED LIVE.** On the next Step 10, the gap between the two
    `[PRESENCE]` lines and the moment he sat down should be under 3 s, and
    the HUD should leave SECURITY_LOCKED on that frame.
- **fix(gesture): the owner hold rides out a half-second dropout and says
  why it lets go.** Sprint batch 2, P7, from Step 7 of the 000541 run.
  - **What was wrong.**
    - `OwnerHold` judged hand continuity by the engine's `lost_grace_s`
      (0.25 s). That tolerance decides whether a dropout is the same
      gesture.
    - Borrowed for the hold, it meant a hand that blurred for half a second,
      while his face was out of grace, lost control outright.
    - When a hold ended the log said only "hold ended", so a gap, a
      disengage and a confirmed stranger looked the same.
  - **The fix.**
    - The hold has its own gap, `HOLD_GAP_S` 1.0 s
      (`JARVIS_GESTURE_HOLD_GAP_S`; zero, negative or junk falls back to
      1.0). `_session` builds it with `hold_gap_s()` and prints the gap at
      session start. The engine's 0.25 s is untouched.
    - Every time an armed hold ends, one line is printed:
      `[GESTURE] owner hold released: reason=gap|disengaged|stranger_confirmed`.
      It also carries `holding=yes|no`, which says whether control rested on
      the hold at that moment. A gap release adds the gap and the limit.
    - The daemon's own "hold ended" line now appears only when his face is
      verified again. A release is logged by the hold.
    - **Guardrail kept.** A confirmed stranger still ends the hold on the
      frame it is confirmed, whatever the gap. The 000541 diagnosis traced
      one release to that rule. It stays as it is, and the line now names
      it.
  - **Proof.** New `test_gesture_hold_gap.py`, 21/21, built the way
    `_session` builds the hold. Settings and `load_dotenv` are kept off
    `.env`: 0 `Settings()` builds.
    - A 0.5 s dropout with his face out of grace keeps control and logs
      nothing.
    - A 1.2 s dropout keeps control for the first second, then ends with
      `reason=gap gap=1.02s limit=1.00s holding=yes`.
    - A stranger on an unbroken hand ends control on that frame, logged as
      `reason=stranger_confirmed`.
    - A disengage is logged as `reason=disengaged`. A release while his face
      is verified is marked `holding=no`. A hold that never armed logs
      nothing.
    - AST checks: one `OwnerHold(hold_gap_s())`, and the hold still sees the
      confirmed stranger.
    - Against HEAD it scores 8/18: gap 0.25, 84 denials in the 0.5 s
      dropout, no release lines.
    - `test_gesture_owner_hold.py`: two wiring pins moved from
      `engine.cfg.lost_grace_s` to `hold_gap_s()`, now 20/20. Its class tests
      still pass an explicit 0.25 s.
  - **Affected harnesses, all green:** `test_gesture_engine` 91/91,
    `test_gesture_dropout` 23/23, `test_gesture_os_pointer` 43/43,
    `test_gesture_mirror` 22/22, `test_gesture_camera` 61,
    `test_face_unmirrored` 28/28, `test_live_gate_session4` 100,
    `test_lockdown_exits` 84/84, `test_camera_owner` 68/68,
    `test_perception_proc` 91/91, `test_screen_context` 59/59,
    `test_single_source` 27, `test_ambient_camera` 15, `test_shm_frame`
    35/35.
  - **UNPROVED LIVE.** In the next Step 7, a short blur while he looks at
    his hand should not drop control. Every lost hold should show one
    `owner hold released: reason=...` line.
- **fix(fast_path): "ok" is acknowledged, not obeyed, and "my own screen" is
  his screen.** Sprint batch 2, P8, from the 000541 run.
  - **What was wrong.**
    - After a read_screen turn he said "ok". The model saw `[Executed:
      read_screen. Done.]` as the last thing it had done, and read the
      screen again.
    - "error you can see on my own screen" went to the model. Every
      screen-pointer form in `screen_error_intent` wanted "my screen" or
      "the screen", so "own" broke them all.
  - **The fix.**
    - `fast_path.bare_ack` matches a whole utterance that is only an
      acknowledgement, optionally with "jarvis"/"sir": ok, okay, alright,
      all right, got it, thanks, thank you, cool, great, perfect, noted,
      understood, fine, nice. Two of them may be combined.
    - `match()` answers it with `ACK_REPLY` ("Very good, Sir.") and
      `"ack": True`. There is no action, and no model is asked.
    - **Guardrail.** "ok fix this error", "okay open chrome" and "ok mute
      the tv" never match. `_PREFIX_RE` still strips the "ok", so "ok mute"
      and "ok lock the screen" stay commands. Yes/no words are left out
      because they answer questions. Pending governance and notepad answers
      are read before `match()` on every door (main.py:4321, :2915, :2464),
      so an "okay" there is unaffected.
    - **Added beyond the spec, on the voice door only.** If JARVIS's last
      reply ended with "?", the bare "okay" is his answer, and
      `process_command_stream` hands it to the model. The remote and
      backdoor doors call `match()` directly and get the plain
      acknowledgement.
    - The screen regex accepts `(?: own)?` in all four my/the-screen forms.
  - **Proof.** New `test_fast_path_ack.py`, 50/50. Settings are kept off
    `.env`: one `Settings()` build at the llm_router import, with
    `env_file=None`.
    - 17 acknowledgement forms are answered with no action. 14 commands and
      answers are not, including the three named in the spec.
    - Five "my own screen" phrasings read the screen. "don't read my own
      screen" does not.
    - Through `process_command_stream` with the real `match()`, "ok" after
      a read_screen stub makes no action and zero model or classifier
      calls, and speaks one line.
    - "okay" after "Shall I open it?" reaches the model.
    - "error you can see on my own screen" is one read_screen with zero
      model calls.
    - "okay open chrome" reaches the model.
    - Against HEAD it scores 24/50: every acknowledgement form returned
      None, and "my own screen" did not read the screen.
  - **Affected harnesses, all green:** `test_latency_paths` 60/60,
    `test_screen_error_intent` 59/59, `test_stream_turn` 52/52,
    `test_turn_latency_stages` 45/45, `test_partner_log_privacy` 3/3,
    `test_speculative` 63/63, `test_user_memory_isolation` 21/21,
    `test_desk_fixes` 93/93, `test_soft_lock_exit` 31/31, `test_voice_lock`
    57, `test_perception_proc` 91/91, `test_face_gate` 21/21,
    `test_claims_guard` 103, `test_confirm_path` 81.
  - **UNPROVED LIVE.** "ok" after a screen read should get "Very good, Sir."
    with no `[BRAIN] screen intent` line. The run 000541 phrasing should log
    `screen intent: forcing read_screen`.
- **fix(calendar): "tomorrow" reads tomorrow, and no two threads share one
  Calendar connection.** Sprint batch 2, P9, from the 000541 run.
  - **What was wrong.**
    - He asked about tomorrow. The engine dispatched `self._check_calendar()`
      without its target, and `_check_calendar` called
      `get_summary_string()` (today). He was told his calendar was clear
      today.
    - The Calendar service was a process-wide singleton. httplib2, under
      googleapiclient, is not thread-safe. The HUD widget, the proactive
      agent and voice turns used it at once, and the TLS stream came apart:
      `[SSL: WRONG_VERSION_NUMBER]`.
  - **The fix.**
    - `action_engine` passes `target` to `_check_calendar`, which calls the
      new `CalendarAgent.get_schedule_for(target)`.
    - `resolve_target` reads today, tomorrow, yesterday, day after tomorrow,
      week, a weekday (with "next") or an ISO date. Anything else is today,
      as every target was before.
    - `get_day_schedule(offset, day_label)` queries that IST day and names it
      in the reply: "clear tomorrow", "2 events on Friday, December 25".
      Today's sentences are unchanged. "week" uses `get_week_preview`.
      Without credentials it still says not-configured, or names the expired
      token.
    - `_get_service` keeps one service per thread (`threading.local`).
      Each `build()` makes its own AuthorizedHttp. `reset_service()` replaces
      the old `_service_singleton = None` reset.
    - The prompt docs say what the target can be: brain.py (both action
      tables), the action_router shelf line and planner.py now list
      today|tomorrow|week|a weekday.
    - Not changed: the agent-tool registry's `check_calendar` takes no
      parameters (pinned by `test_agent_schema`), so the agent loop still
      asks for today.
  - **Proof.** New `test_calendar_target_threads.py`, 19/19. A socket
    guard refuses every connection, the credentials are fake, and Settings
    are kept off `.env`: 0 `Settings()` builds.
    - The engine method, lifted from source, queries 25 Dec 00:00 to 26 Dec
      00:00 IST for "tomorrow". It says "You have 2 events tomorrow: ..." or
      "Your calendar is clear tomorrow".
    - today, "" and "my schedule" keep today's window and sentence.
    - Week is seven days. Weekday, "next", ISO date and "day after
      tomorrow" resolve. The no-service sentences still hold.
    - Four threads get four services and four http objects. A real offline
      `build()` from the static discovery document gives two threads two
      AuthorizedHttp objects. Each thread's second call waits on a barrier,
      so a shared cache cannot pass by racing.
    - Against HEAD it scores 1/12: a TypeError on the target, and one shared
      Resource for both threads.
    - Writing it caught a real bug: the event loop's own `label` variable
      overwrote the day label.
    - `test_google_auth_door.py` now calls `reset_service()`, 27/27.
  - **Affected harnesses, all green:** `test_dry_engine` 50/50,
    `test_agent_schema` 27/27, `test_agent_tools` 50/50,
    `test_agent_wave1` 20/20, `test_agent_wave3` 22/22,
    `test_reference_compliance` 32, `test_schedule_claims` 67/67,
    `test_answer_provenance` 50/50, `test_shelf_preload` 46.
  - **Full suite after P9 (end of sprint batch 2, P5-P9):** `184/184
    harnesses green | 7102 checks passed, 0 failed | 399.7s`.
  - **UNPROVED LIVE.** "what's on tomorrow" should answer for tomorrow. The
    log should show one `service initialised for thread` line per worker
    thread and no `WRONG_VERSION_NUMBER`.
- **WP-4.8 live run 004205 (2026-12-25, 00:42 to 01:20, 38 min).** This was
  the first run with both sprint batches live (P1 `8b048d5` to P9 `d1c8d2b`).
  The log is `jarvis-backend/logs/desk-20261225-004205.log`, cited as `H:`.
  `H:` numbers are `grep -n` lines; PowerShell's `Get-Content` counts 2 more
  after `H:78`. Kaustav's live notes and his screen recording are included
  and marked as his.
  - **PROVED PASS LIVE:**
    - **Stability, 38 min.** Ready in 10.1 s (`H:47`), start #1 only
      (`H:6`), no traceback, clean authenticated shutdown (`H:1062-1078`).
    - **P2 `06089da`.** first_audio - first_sentence - tts_synth is about
      1 ms on all four stream turns. It was 151-152 ms in 000541. The record
      now splits the voice's reply from the decode.
    - **P3 `bd9c487`.** On three of the four stream turns, first_token -
      (stt + classify + ttft) is 2 to 14 ms, so `context_ms` (up to 1097 ms)
      hides behind classify. The first stream turn has 874 ms unexplained
      (`H:233`).
    - **P4 `2605207`.** 17 `[LLM]` lines, all groq `openai/gpt-oss-120b`.
      Two 429s rotated to the next key inside the turn (`H:253`, `H:286`).
    - **P5 `a50bd26`.** The onset is 0.0025 (`H:307`). No TIMEOUT peaked
      above 0.39 of it (10 TIMEOUTs), so none of them rejected speech.
    - **P6 `065e11e`.** One spoken greeting, sent with the unlock at
      01:18:42.552 after 1190 s away (`H:1036-1039`). Kaustav heard it. The
      log can't measure the 3 s target, because nothing marks the moment he
      sat down.
    - **P7 `6e42939` and `a03fbf3`.** The gap is 1.00 s (`H:71`). Four
      mid-gesture holds ended with his face verified again (`H:435-437`,
      `H:465-466`, `H:469-471`, `H:478-479`). Each release names its reason
      (`H:303`, `H:309`, `H:516`, `H:567`).
    - **P9 `d1c8d2b`.** "calendar for tomorrow" got "clear tomorrow"
      (`H:276-294`). There is one Calendar service per thread (`H:63`,
      `H:132`, `H:259`) and no SSL error. The date window itself is still
      unproven: his calendar was empty, so a wrong window would sound the
      same.
    - **`9fb2c5d`.** "yeah fix this error" was forced to `read_screen`
      (`H:651-653`, 718 ms). J.A.R.V.I.S. quoted the ZeroDivisionError and
      gave a fix (`H:665`, `H:674`), once the terminal was restored and
      maximized (his note).
    - **Steps 1, 2, 6, 8 and 10 (spoken) PASS.** Step 5 passes on speed
      only. A voice stop silenced him in 7 to 38 ms, but most of those stops
      were his own voice (defect 1).
  - **MEASURED.** `tools/measure_latency.py --since 2026-12-25T00:42:05`.
    **Exit code 1.** 8 turns (`paths=delegated:2 fast_path:2 stream:4`),
    `speculative_hits=0`, `interrupted=7` (voice 5, gesture 2).

    | Stage | p50 | p95 | Target | p50 in 000541 | Verdict |
    |---|---|---|---|---|---|
    | `wake_ms` | 0 ms | 0 ms | 300 ms | 0 ms | OK |
    | `stt_ms` | 695 ms | 1262 ms | 400 ms | 687 ms | **MISS** |
    | `first_token_ms` | 3618 ms | 4284 ms | 900 ms | 4640 ms | **MISS** |
    | `first_sentence_ms` | 3504 ms | 4273 ms | 900 ms | 4434 ms | **MISS** |
    | `first_audio_ms` | 4673 ms | 5416 ms | 1250 ms | 5557 ms | **MISS** |

    - Steps, p50: `classify_intent_ms` 1372 ms (was 1758),
      `main_llm_ttft_ms` 570 ms (was 1379), `context_ms` 722 ms,
      `ollama_probe_ms` 627 ms, `tts_net_ms` 1148 ms, `tts_decode_ms` 5 ms,
      `action_ms` 2513 ms (was 4999).
    - `first_sentence_ms` and `first_audio_ms` include one fast-path turn.
      The four stream turns alone are 3637 ms and 4798 ms.
    - The `[LLM] ... (first chunk)` time is not the first word. The router
      stops the clock at Groq's first chunk, which carries no text
      (`llm_router.py:765`). The first word came 266 to 982 ms later on the
      four stream turns.
  - **LIVE DEFECTS.** Causes are from a read-only diagnosis of the log and
    the code. Nothing is fixed yet.
    1. **J.A.R.V.I.S. interrupts himself.** There were 7 interruptions. Only
       the open palm on the black-hole answer (`H:403-406`) was clearly
       meant.
       - `H:158-161`: "jarvis silence" cut the briefing at "at your service,
         Sir".
       - `H:371-374`: "jarvis silence" cut "Yes, sir?" at 7 characters.
       - `H:989-992`: "hey jarvis" cut the 1 AM line at 9 characters, with
         nobody at the desk.
       - `H:676-681`: "jarvis" and "quiet" were paired from two results, 58
         characters into the fix. Probably his own voice.
       - `H:348-352`: "jarvis silence", just after "thrust, Sir." Unclear:
         this was the Step 5 turn, so it may have been Kaustav.
       - `H:431-433`: an open palm cut the midnight nudge after 1 character,
         while Kaustav was steering the cursor in Step 7. The open palm is
         also the cursor pose, and the stop is forwarded whenever
         J.A.R.V.I.S. speaks (`gesture_daemon.py:627-639`).
       - **Cause.** The stop spotter hears the raw microphone, so it hears
         him. It took "Yes, sir?" for "silence" on 7 of 9 wake-ups. The echo
         guard compares the hit with the text of his line, and the misheard
         word is never in that text (`barge_in.py:261-274`).
       - An offline replay of his 23 distinct lines from this run, through
         the real spotter, gave stop words in 20 and 21 of them for two
         voices. Those were Windows voices, so the counts are only
         indicative.
    2. **P1 `8b048d5` half works.** Four of the six LLM voice turns still
       paid a probe, 601 to 900 ms each.
       - The 60 s cache works, but turns are about a minute apart, so it had
         run out each time (`H:335` to `H:391` is 60.0 s).
       - Every probe was wasted. `_route_order` probes first
         (`llm_router.py:441`) and decides after (`:442`). All 17 decisions
         came from rules that never read the probe.
       - The model-scoped cache key (`llm_router.py:370`) is not the cause,
         although the first audit of this run named it. No caller passes
         another model.
    3. **He talks to an empty desk.** The 1 AM line was spoken at 01:00:41
       and again at 01:15:48 (`H:749-751`, `H:985-987`). The desk had been
       locked since 00:59:41 (`H:729-730`). Kaustav's recording shows the
       first one.
       - The late-night line has no presence check
         (`background_monitor.py:598-607`), and `orchestrator.decide()`
         returns SPEAK for any PROACTIVE line on a free floor
         (`orchestrator.py:42-73`).
       - The work timer, the weather line and the midnight nudge have the
         same hole.
    4. **The HUD's SYSTEM_LOG keeps retyping the same two lines** (his
       recording). Each sensor daemon sends a heartbeat every 2 s even when
       nothing changed (`contracts.py:552-560`), and the HUD turns each one
       into a new log line (`hudStore.js:224-229`). It does this all the
       time; while the HUD is locked, nothing else covers it.
    5. **Step 7 FAILS on left click and scroll** (his note).
       - The log has no click line, so which cause hit him is unproven.
         `2eb085b` and `4334585` did not change the click dispatch.
       - In a simulation with his calibration, a pinch never clicks if the
         fingertips stay more than 0.30 of the hand size apart. A tap with
         the other fingers curled becomes a drag if the hand reopens slowly
         (`gesture_engine.py:912-917`). With the other three fingers held
         open, every full pinch clicked.
       - While the HUD window is in front, no gesture reaches Windows
         (`gesture_daemon.py:605-625`, `:710-719`).
       - Scroll follows finger travel (`gesture_engine.py:948-962`), so it
         stops when the hand runs out of frame.
    6. **Six captures gave no transcript** (`H:168`, `H:355`, `H:520`,
       `H:612`, `H:635`, `H:685`), and the turn ended in silence
       (`main.py:4244-4263`).
       - Google heard audio and returned nothing. There is no second try, by
         design (`stt_route.py:124-126`, F-38).
       - Three of the six came straight after an interruption, so they
         recorded the end of his own line. The log keeps no length or level
         for any of them.
    7. **A false stranger released gesture control** (`H:491-494`). Three
       face checks in a row failed in 4.5 s during Step 7. Kaustav was alone
       in the room. The alert was held back by the 90 s grace. The scores
       are not logged, so whether his hand or a turned head caused it is
       unknown.
  - **NOT EXERCISED:** Step 9 with the TV on (`fa57725`), P8 (`d73e87c`), the
    Mousumi bridge (`3f20099`, `5d3ce35`, `76cd2de`), and the wake
    acknowledgement cache (0/2, because DNS was down at boot, `H:76`). Steps
    3 and 4 have no verdict from this run.
  - **WP-4.8 stays open** on Steps 3, 4, 5, 7 and 9.
- **fix(barge-in): block self-cut echo mishears and disable palm-stop while
  steering.** Pre-reset sprint batch 1, item a, from the 004205 run (defect 1).
  - **What was wrong.**
    - The stop spotter hears J.A.R.V.I.S. through the open microphone. It took
      his "Sir" for "silence" on 7 of 9 "Yes, sir?", and cut the briefing at
      "at your service, Sir" (`H:158-161`, `H:371-374`). The echo guard
      compares the hit with the text of his line, and a misheard word is never
      in the text.
    - An open palm resting on the cursor in Step 7 cut the midnight nudge after
      1 character (`H:431-433`). The open palm is also the cursor's own pose.
  - **The fix.**
    - Every clip now goes through the same stop grammar as soon as it is
      decoded (`KeywordSpotter.scan`), once clean and once as a room would
      return it. A live hit is ignored when his own clip gives the same stop
      word 0.3 s before to 0.6 s after it (`OwnVoice`, barge_in D7).
    - The stop word decides, not the name. "jarvis stop" over a line where he
      is only misheard as "jarvis" still cuts him off.
    - "Sir" also counts as "silence" at its place in the text, so a clip with
      no decoded audio is covered too.
    - The scan runs on its own thread, faster than the clip plays, so it adds
      nothing before his first word. If it is late or fails, the hit counts as
      Kaustav's.
    - The daemon drops the open-palm stop while the hand steers a pointer or
      the practice reticle, and logs that at most once a minute. A palm with
      the pointer released, his voice and the HUD stop all still cut speech.
  - **How good it is, offline.** Real spotter, lines from the desk logs, two
    Windows voices, three simulated rooms:

    | | Before | After |
    |---|---|---|
    | His own lines that cut themselves off | 75 of 480 | 19 of 480 |
    | Real stops spoken over him, caught at the first try | 626 of 672 | 584 of 672 |

    - So it is about four times rarer, not gone. The price is a real stop that
      sometimes has to be said twice.
    - These are Windows voices, not his cloud voice, so the rates are only
      indicative.
  - **Proof.** New `test_self_cut.py`, 50/50. Against HEAD it scores 16/42.
    It replays three of his lines through the real model: all three cut
    themselves off before, none does now, and a real "Jarvis, stop." over each
    still works.
  - **Affected harnesses, all green:** barge_in 93, wake_kws 42, speech_engine
    124, tts_prepad_overlap 21, voice_session 69, voice_loop_owner 66,
    proactive_return 29, speaker_errors 5, single_source 27, orchestrator 59,
    live_gate_session4 100, lockdown_exits 84, capture_threshold 27,
    turn_latency_stages 45, screen_context 59, latency_paths 60, speculative
    63, stall_monitor 20, perception_proc 91, and the gesture and camera set
    (engine 91, owner_hold 20, hold_gap 21, os_pointer 43, mirror 22,
    gesture_camera 61, camera_owner 68, ambient_camera 15, face_unmirrored 28).
  - **UNPROVED LIVE.** Wake him ten times: "Yes, sir?" should finish each time,
    and the log should show `his own clip gives it here` with a `lag_ms`. Then
    say "jarvis stop" over a long answer, and rest an open palm on the cursor
    while he speaks.
- **perf(router): decide route before probing Ollama.** Pre-reset sprint batch
  1, item b, from the 004205 run (defect 2). It finishes P1 `8b048d5`.
  - **What was wrong.** `_route_order` asked Ollama first and decided after.
    Turns are about a minute apart, so the 60 s cache had run out each time
    and four of six LLM voice turns paid 601 to 900 ms. All 17 decisions in
    that run came from rules that never read the answer.
  - **The fix.**
    - `_route_order` decides as if the local model were ready. Only a turn that
      would then go local asks Ollama, and it decides again with the answer.
    - A turn that skips the probe records `ollama_probe_ms: 0.0`, so the
      latency table shows 0 instead of a gap.
    - The probe, its two reuse windows, `_warm_local` and the boot preflight
      are unchanged.
  - **Proof.** `test_router_probe_telemetry.py`, 37/37 (14 new checks). Against
    HEAD it scores 31/37. Five cloud turns 75 s apart made 4 probes before
    and make none now.
  - **Affected harnesses, all green:** router_warm 18, llm_failover 70,
    cloud_breaker 32, nvidia_provider 51, urgency_budget 12, desk_fixes 93,
    agent_core 47, tool_call 52, boot_preflight 109, screen_context 59,
    live_gate_session2 168, live_gate_session4 100, ram_budget 49,
    single_source 27, model_ids 8, llm_client_reuse 34, turn_context_parallel
    24, turn_latency_stages 45, latency_paths 60, speculative 63,
    groq_no_sdk_sleep 27.
  - **UNPROVED LIVE.** With Ollama off, every conversation turn should show
    `ollama_probe_ms` 0, and `classify_intent_ms` should drop by about 600 ms.
- **fix(proactive): single absence gate for all proactive speech.** Pre-reset
  sprint batch 1, item c, from the 004205 run (defect 3).
  - **What was wrong.** The desk locked at 00:59:41 (`H:729-730`). At 01:00:41
    and again at 01:15:48 J.A.R.V.I.S. told the empty room "It's past 01 AM,
    sir" (`H:749-751`, `H:985-987`). Kaustav came back at 01:18:42
    (`H:1036-1039`). The Orchestrator had no idea of absence, and the routine
    scheduler, the morning briefing and the overnight worker speak without it.
  - **The fix.**
    - `ProactiveAgent.owner_absent()` is the only answer. It is true while a
      lock is up (the absence lock, the gesture soft lock, or a lock asked for
      by voice), and as soon as the sensors agree that he has left. The lock
      itself can come up to a minute later.
    - `Orchestrator.decide()` makes every TASK and PROACTIVE line HUD-only while
      that is true. Only the kinds `absence` ("stepped away") and `greeting`
      are exempt. The log says `decision SHOW why=owner-absent`.
    - `global_speak` in `main.py`, the voice of the routine scheduler and the
      morning briefing, passes the same gate (`Orchestrator.withhold`).
    - The 60 s poll no longer spends a late-night, break, briefing or weather
      line on an empty room. One such line also held the lock back by a full
      poll. Being away restarts the two-hour work timer.
    - `SYSTEM_ONLINE` stays true through an absence, so a calendar reminder or
      a finished task never took the "he is away" path it already had. Both now
      go to his phone. Overwatch no longer asks the LLM for a line that nobody
      will hear.
  - **Still spoken while he is away:** the intruder alarm (SAFETY) and answers
    to a request (USER, CONFIRM). Neither is a routine line.
  - **Known limit.** The absence lock lifts when the camera names him. If the
    camera dies while he is away, routine lines stay HUD-only until it is back.
  - **Proof.** `test_absence_gate.py`, 80/80. Against HEAD it scores 33/80 and
    replays the night: both 1 AM lines are spoken there.
  - **Affected harnesses, all green:** orchestrator 59, proactive_return 29,
    proactive_rules 134, presence_grace 18, return_greeting 22,
    ambient_presence 62, owner_notify 20, review_batch1 31,
    review_batch1_medium 114, review_batch2 60, review_batch2_medium 83,
    review_batch3 20, ws_hub 52, ws_reader 31, lockdown_exits 84,
    loop_hygiene 28, partner_messaging 36, partner_send_gate 26,
    daemon_supervisor 24, router_warm 18, capture_threshold 27,
    voice_session 69, voice_loop_owner 66, voice_lock 57, soft_lock_exit 31,
    turn_latency_stages 45, self_cut 50, live_gate_session2 168,
    live_gate_session4 100, single_source 27, schedule_claims 67,
    briefing_truthfulness 48, confirm_path 81, backdoor_gate 15,
    stream_turn 52, screen_context 59, watchdog_policy 93, desk_fixes 93,
    ambient_camera 15, stall_monitor 20, perception_proc 91, latency_paths 60,
    speculative 63.
  - **UNPROVED LIVE.** Leave the desk until "stepped away" is said, and stay
    away past a routine line (after 01:00, or 22:00). Nothing may be spoken
    until the return greeting, which must be.
- **fix(hud): log daemon status in SYSTEM_LOG only on state change.** Pre-reset
  sprint batch 1, item d, from the 004205 run (defect 4).
  - **What was wrong.** Each sensor daemon beats every 2 s. `hudStore.js` made
    a log line of every beat, and `App.jsx` retypes the panel for every new
    line. So SYSTEM_LOG typed "DAEMON SCREEN_CONTEXT RUNNING" and "DAEMON
    AMBIENT_VISION RUNNING" in turn for the whole session, and a line that
    meant something was typed over within 2 s.
  - **The fix.** The reducer compares a beat's state with that daemon's last
    one and logs a line only when it differs. Every beat still updates
    `daemons`, which the gauges read, so `contracts.py` and its 2 s beat are
    unchanged. A new error or restart count in the same state is not a change.
  - **Proof.** `test_hud_daemon_log.py`, 12/12, runs the real `hudStore.js`
    under Node on frames from the real `DaemonHealth` contract. Against HEAD it
    scores 7/12: a quiet minute types 60 lines there, and 2 now.
  - **Build.** `npm run build` exit 0. `npx eslint src/hudStore.js` exit 0.
  - **Affected harnesses, all green:** hud_source_states 67, hud_assets 22,
    contracts 68, daemon_supervisor 24, ws_hub 52, proactive_return 29,
    lockdown_exits 84, frontend_api_base 11, gesture_click 12, launcher 38,
    review_batch5 72, ambient_presence 62, governor 28.
  - **UNPROVED LIVE.** With nothing going on, SYSTEM_LOG should type one line
    per daemon after start and then stay still.
- **fix(stt): log empty capture stats, skip own TTS tail, and speak brief retry
  once.** Pre-reset sprint batch 1, item g, from the 004205 run (defect 6).
  - **What was wrong.** Six captures ended with no transcript (`H:168`,
    `H:355`, `H:520`, `H:612`, `H:635`, `H:685`). The log said nothing about
    what had been recorded, and J.A.R.V.I.S. said nothing to Kaustav. Three of
    them (`H:168`, `H:355`, `H:685`) opened right after a barge-in. The audio
    handed to the recorder starts 50 ms before the cut, so the end of his own
    line counted as the start of a command.
  - **The fix.**
    - The "no transcript" line now carries the capture's length, the speech in
      it, its peak and its RMS (`capture=`, `speech=`, `peak=`, `rms=`), on the
      hub and on the legacy microphone.
    - `speaker.quiet_for()` says how long ago his voice was last audible.
      Nothing in the first 0.5 s after his last sound starts a capture, neither
      in the handed-over audio nor live. If Kaustav talks through that time and
      goes on, the capture keeps every syllable. A TIMEOUT line names the part
      that was ignored (`own_tail=`).
    - A capture with at least 150 ms of speech and no transcript gets "I didn't
      catch that, Sir." once, until a turn lands or he is called again.
      Silence, a knock, a filler word ("um") and his own tail get no answer. A
      pending confirmation keeps its own two re-asks (F-35).
    - `stt_route.py` is unchanged. A rejected capture still gets no second
      opinion (F-38), and only the recorder knows the levels.
  - **Cost.** An answer that starts and ends within 0.5 s of his last sound is
    ignored.
  - **Not proved.** Why `H:520`, `H:612` and `H:635` were empty. They followed
    lines that he finished, and that log keeps no level or length. The new line
    will say.
  - **Proof.** `test_empty_capture.py`, 57/57, runs the real recorder, play
    loop, `BargeIn` and `main.py` turn loop on a simulated microphone. Against
    HEAD it scores 19/53. Fourteen single breakages of the fix each fail it.
  - **Affected harnesses, all green:** absence_gate 80, admin_override 34,
    agent_trigger 52, answer_provenance 50, audio_hub 45, backdoor_gate 15,
    barge_in 93, briefing_truthfulness 48, capture 48, capture_threshold 27,
    clock_sanity 20, confirm_path 81, daemon_supervisor 24, desk_fixes 93,
    dry_engine 50, gate_row_43 29, groq_no_sdk_sleep 27, identity_challenge 61,
    latency_paths 60, live_gate_session2 168, live_gate_session4 100,
    lockdown_exits 84, log_encoding 11, loop_hygiene 28, orchestrator 59,
    partner_contact 47, partner_messaging 36, partner_send_gate 26,
    perception_proc 91, presence_grace 18, proactive_return 29,
    proactive_rules 134, quiet_mic_onset 11, review_batch1 31,
    review_batch1_medium 114, review_batch2_medium 83, review_batch3 20,
    router_warm 18, schedule_claims 67, self_cut 50, single_source 27,
    speaker_errors 5, speculative 63, speech_engine 124, stall_monitor 20,
    stream_turn 52, tts_prepad_overlap 21, turn_latency_stages 45,
    voice_lock 57, voice_loop_owner 66, voice_session 69, wake_kws 42,
    watchdog_policy 93, ws_reader 31.
  - **UNPROVED LIVE.** Say "Jarvis, stop" over a long line, then keep quiet:
    the log must show a TIMEOUT with `own_tail=` and no "Speech not
    understood". Then mumble twice: "I didn't catch that, Sir." must come once.
- **perf(reply): reply reasoning-effort flag, first-word LLM timing, and trim
  dead classify rules.** Pre-reset sprint batch 2, item e, from the 004205 run.
  - **What was wrong.** The first word of a reply took 3.6 s at p50. Groq's
    reasoning effort could be set for classify but not for replies. The `[LLM]`
    line's time was 266 to 982 ms short of the first word, because the router
    stopped its clock at Groq's first chunk, which carries no text. And
    classify_intent sent 1,484 characters of file rules with every request,
    for an answer that its JSON has no field for.
  - **The fix.**
    - `JARVIS_REPLY_REASONING_EFFORT` (none, default, low, medium, high) is
      sent with the five calls that write a spoken answer, only to a Groq
      reasoning model. Unset, nothing changes.
    - `_reject_empty` reads a stream up to its first word, so the `[LLM]` line
      now says `(first word)`. A stream that ends without a word goes on to the
      next provider. Before, it ended the turn in silence.
    - The file rules are gone from the classify prompt. All six fields and
      every category stay.
  - **Cost.** With the flag set, a Groq failure on a reply does not open the
    shared breaker, not even a 429. Each reply then pays for the failed try.
  - **Not proved.** Whether a lower effort makes the reply faster or worse, and
    whether classify still picks the same intents. Both need live calls.
  - **Proof.** `test_reply_effort.py`, 37/37. Against HEAD it scores 23/37.
  - **Affected harnesses, all green:** agent_core 47, agent_files 39,
    boot_preflight 109, briefing_sources 44, briefing_truthfulness 48,
    claims_guard 103, cloud_breaker 32, code_writer 39,
    conversational_truthfulness 151, desk_fixes 93, fact_governance 33,
    fast_path_ack 50, gate_row_43 29, groq_no_sdk_sleep 27,
    hud_source_states 67, intent_fallback 22, latency_paths 60,
    live_gate_session2 168, live_gate_session4 100, llm_client_reuse 34,
    llm_failover 70, log_encoding 11, model_ids 8, nvidia_provider 51,
    partner_contact 47, partner_log_privacy 3, protected_paths 70,
    ram_budget 49, review_batch3 20, review_batch5 72, romanise_nudge 15,
    router_probe_telemetry 37, schedule_claims 67, screen_context 59,
    screen_error_intent 59, single_source 27, soft_lock_exit 31,
    speculative 63, stream_turn 52, tool_call 52, turn_context_parallel 24,
    turn_latency_stages 45, urgency_budget 12, url_precondition 70,
    user_memory_isolation 21, ws_hub 52.
  - **UNPROVED LIVE.** Set the flag to `low` and ask three open questions. Each
    `[LLM]` line must say `(first word)`. Compare `main_llm_ttft_ms` and
    `first_token_ms` with this run's 570 ms and 3618 ms. Then ask for the files
    on the Desktop: it must still list them.
- **fix(gesture): click logging, curled-tap click fix, HUD escape, and
  rate-based two-finger scroll.** Pre-reset sprint batch 2, item f, from the
  004205 run (defect 5).
  - **What was wrong.** Left click and scroll failed in Step 7, and the log had
    no click line to say why. Offline, a tap with the other fingers curled
    became a drag when the hand reopened slowly. One whose tips stayed just
    over 0.30 of the hand size apart did nothing useful. Scroll stopped when
    the hand ran out of frame. With the HUD window in front, no gesture reached
    Windows.
  - **The fix.**
    - Every click, right click, double click, grab and drop is logged with its
      target: `[GESTURE] click target=windows (hud in front) held=0.23s`.
    - A fist shape is a grab only once the gap between thumb and index has
      settled for 0.1 s, or 0.2 s with the thumb near the index. A tap keeps
      moving, so it stays a click.
    - With the other fingers curled, a tap that comes within 0.40 and opens
      again is a click (`JARVIS_CURLED_TAP_DOWN`). With them open, 0.30 still
      applies.
    - Scroll is a joystick. Neutral is where the two-finger pose lands. Holding
      the hand more than 3% of the frame above or below it keeps scrolling,
      faster further out, up to 15 ticks a second (`JARVIS_SCROLL_RATE`,
      `JARVIS_SCROLL_DEADZONE`).
    - With the HUD window in front, the hand drives the real Windows cursor.
      The taskbar, the title bar and every HUD button take a real click.
      `JARVIS_GESTURE_TARGET=hud` still keeps Windows out.
  - **Cost.** A grab starts 0.1 to 0.2 s later. A fist whose thumb brushes past
    the index on its way in can click once before it grabs. The HUD reticle no
    longer shows while the HUD is in front, because the Windows cursor is the
    pointer there. The old `scroll_gain` in his calibration file is ignored.
  - **Known limit.** A hand that is still rising when the two-finger pose lands
    sets its neutral too low and scrolls up. An open palm for half a second
    clears the neutral.
  - **Not proved.** Which of these causes hit Kaustav. The new lines will say.
  - **Proof.** `test_gesture_tap_scroll.py`, 51/51. Against HEAD it scores
    16/51. `test_two_finger_scroll_up` now also holds the hand still, because
    it pinned the old finger-travel scroll.
  - **Affected harnesses, all green:** absence_gate 80, ambient_camera 15,
    barge_in 93, calibrate_gesture 14, camera_owner 68, contracts 68,
    cursor_overlay 61, enroll_face 40, event_bus 72, face_gate 21,
    face_unmirrored 28, frame_bus 30, gesture_arbiter 28,
    gesture_calibration 48, gesture_camera 61, gesture_click 12,
    gesture_dropout 23, gesture_engine 91, gesture_hold_gap 21,
    gesture_mirror 22, gesture_os_pointer 43, gesture_owner_hold 20,
    gesture_reticle 10, gesture_roi 29, hud_source_states 67,
    live_gate_session4 100, lockdown_exits 84, log_encoding 11,
    memory_entry 32, perception_proc 91, presence_grace 18, presence_probe 25,
    proactive_return 29, review_batch5 72, screen_context 59, self_cut 50,
    shm_frame 35, single_source 27, soft_lock_exit 31, speech_engine 124,
    store_retirement 15, vision_lazy 6, voice_session 69, ws_hub 52.
  - **UNPROVED LIVE.** With the HUD in front, tap a taskbar icon with the other
    fingers curled: the log must show one `click target=windows`, and no
    `grab`. Then hold two fingers a little above where they started for 5 s: the
    page must keep scrolling, and stop when the hand comes back.
- **fix(gate): log SFace scores and add capped same-position grace.** Pre-reset
  sprint batch 2, item h, from the 004205 run (defect 7).
  - **What was wrong.** Three face checks failed in 4.5 s in Step 7 while
    Kaustav sat alone at the desk (`H:491-494`), and gesture control was
    released. The log did not say how near the scores were.
  - **Kaustav's decision, 2026-12-25 (Option A).** One face that stays where
    the owner's face just was may miss for up to 10 s and 5 checks in a row.
    It trades some security for smoother control: someone who takes the seat
    between two checks, with their face in the same place, keeps gesture
    control for that long.
  - **The fix.**
    - Every face check logs its scores: `[FACE-GATE] score=0.312 need=0.363
      faces=1 miss`.
    - `SamePosGrace` is armed by a real match of a face that is alone in the
      frame. It holds a miss only while there is one face, overlapping that
      place by half or more. The place never follows a miss.
    - A second face, a moved face, an empty seat, a failed check, the 10 s cap,
      a sixth miss or a locked desk ends it until the next real match. The log
      names the reason.
    - The old evidence keeps counting underneath, so the check that ends the
      grace confirms a stranger at once if there were three misses. Before the
      third miss, the old 3-miss rule applies unchanged.
    - `JARVIS_FACE_SAME_POS_GRACE_S=0` restores the strict rule.
  - **Unchanged.** The grace never says "owner". Unlocking still needs a real
    SFace match, and a locked desk is judged by the strict rule.
  - **Cost.** The desk log gets a line for every check that sees a face, about
    one a second.
  - **Proof.** `test_same_pos_grace.py`, 32/32. Against HEAD it scores 16/32.
  - **Affected harnesses, all green:** absence_gate 80, ambient_camera 15,
    camera_owner 68, cursor_overlay 61, desk_fixes 93, enroll_face 40,
    face_gate 21, face_unmirrored 28, gesture_camera 61, gesture_engine 91,
    gesture_hold_gap 21, gesture_mirror 22, gesture_os_pointer 43,
    gesture_owner_hold 20, governance 7, harness_integrity 4,
    live_gate_session4 100, lockdown_exits 84, log_encoding 11,
    nudge_subject 15, perception_proc 91, presence_grace 18, presence_probe 25,
    review_batch5 72, runner_log_isolation 7, screen_context 59, self_cut 50,
    shm_frame 35, single_source 27, soft_lock_exit 31, url_precondition 70,
    vision_lazy 6.
  - **UNPROVED LIVE.** Steer the pointer while looking down at the hand. The
    log must show `same-position grace: miss n/5 held`, and no `owner hold
    released: reason=stranger_confirmed`. Then have a second person lean in
    during a miss: it must say `grace over: second face`.
- **perf(tts): stream edge-tts audio playback as chunks arrive.** Pre-reset
  sprint batch 2, item i, from the 004205 run.
  - **What was wrong.** First audio waited until the whole MP3 of the first
    clause had arrived: `tts_net_ms` was 1148 ms at p50.
  - **The fix.**
    - Playback starts once about 0.4 s of speech has arrived. The rest is
      decoded while he speaks, and SDL pulls it as one endless WAV, so there is
      no gap between the pieces. No new package.
    - `tts_net_ms` and `tts_decode_ms` now time the first playable piece. So
      `tts_synth_ms` ends there too.
    - SDL takes 93 ms at a time on this desk. Each block goes into the AEC
      reference whole before SDL gets it, with the moment it can sound.
      `pull_reference_pcm` leaves out what has not sounded yet, so the echo
      canceller is never late and still in step. After a stop the unheard rest
      is taken out again.
    - The own-voice map of `03ca554` is filled while the clip grows, and
      `quiet_for()` of `e703c8f` marks his last audible sample.
    - A barge-in stops the sound and cancels the download.
    - A slow network makes him pause. The own-voice map moves with the pause.
    - A download that breaks off is asked for again and goes on where it
      stopped. If that breaks too, the offline voice says the whole line.
  - **Not streamed.** The cached wake answers, the offline voice, and a
    prefetched sentence that is already complete. They play as before.
  - **Cost.** On a network slower than speech, he can pause inside a sentence.
    Before, he started later instead. The log line is `speech paused`, with
    `network_ms`, and `stall_ms` for holes because Python was too busy to hand
    SDL the next block. The old path had such holes too, but never logged them.
  - **Known limit.** The own-voice scan runs again each time the clip has
    doubled. When a line downloads slower than twice the speed of speech, a word
    can sound before it is scanned; then only the estimate from the text covers
    it.
  - **Not proved.** How much time it saves. That depends on how fast edge-tts
    sends the first 0.4 s, and no log has that number yet. Also not proved: that
    edge-tts returns the same audio when a broken line is asked for again.
  - **Proof.** `test_tts_streaming.py`, 32/32, on the real engine, pygame and
    SDL with real MP3 data and SDL writing to a file. With the last piece 0.6 s
    after the first, he starts more than 0.3 s before it comes. Against HEAD it
    scores 13/32. A first version pushed the reference from the play thread.
    With that thread stalled, 13 of 27 blocks were late, so it was replaced. The
    real edge-tts client was also run against a server on this machine: a stop
    gave the turn back in 3 to 6 ms, also when the server never closed the line.
  - **Full suite after batch 2** (`run_harnesses.py`, six at a time):
    `193/193 harnesses green | 7474 checks passed, 0 failed | 193.6s`.
  - **Affected harnesses, all green:** absence_gate 80, agent_wave3 22,
    answer_provenance 50, barge_in 93, capture_threshold 27, claims_guard 103,
    conversational_truthfulness 151, empty_capture 57, latency_paths 60,
    latency_soak 45, live_gate_session2 168, live_gate_session4 100,
    orchestrator 59, presence_grace 18, proactive_return 29,
    proactive_rules 134, return_greeting 22, romanise_nudge 15, self_cut 50,
    single_source 27, speaker_errors 5, speculative 63, speech_engine 124,
    stall_monitor 20, stream_turn 52, tts_prepad_overlap 21,
    turn_latency_stages 45, voice_session 69, wake_kws 42.
  - **UNPROVED LIVE.** Ask three open questions and compare `tts_net_ms` with
    this run's 1148 ms and `first_audio_ms` with 4673 ms. Listen for a click or
    a pause inside a sentence, and look for `speech paused` in the log. Then say
    "Jarvis, stop" early in a long line: he must go quiet and stay quiet, and
    never cut himself off.
- **WP-4.8 live run 170819 (2026-12-25, 17:08 to 18:09, 21 turns).** The
  first run with pre-reset batches 1 and 2 live (HEAD `00c8193`). The log is
  `jarvis-backend/logs/desk-20261225-170819.log`, cited as `R:`. `R:` numbers
  are `grep -n` lines; PowerShell's `Get-Content` counts 2 more after `R:277`.
  Kaustav's own notes are marked as his. WP-4.8 stays open: four blockers.
  - **PROVED PASS LIVE:**
    - **b `000e22c`.** `ollama_probe` is 0 ms on all 17 turns that logged it.
    - **c `3371493`.** Silent for 29 minutes while he was away, after the
      "stepped away" line itself.
    - **d `3b17045`.** Kaustav's HUD photo (stamped 17:38:54) shows a calm
      SYSTEM_LOG with no daemon line every 2 s. The log can't show this.
    - **g `e703c8f`.** No capture of his own voice tail. Empty captures log
      length and level, and he listens again (`R:1812-1813`).
    - **h `f7f3e3a`.** Misses held up to 4/5, then he matched again
      (`R:1918-1928`). No `stranger_confirmed` in the run.
    - **P8 `d73e87c`.** A bare "ok" got "Very good, Sir." (`R:1892-1893`) with
      no reply, classify or action call. One background memory call ran
      (`R:1895`).
    - **Step 4.** Tomorrow's calendar in one turn (`R:671-690`).
    - **Step 6.** A palm cut him off (`R:1177`). No palm stop while steering.
    - **Step 7, in part.** Rate-based scroll and look-down steering, both
      confirmed by Kaustav. Scrolling is not logged.
    - **Shutdown.** Clean and authenticated (`R:2567-2584`), 0 tracebacks.
  - **Latency at p50, against 004205** (`tools/measure_latency.py --since
    2026-12-25T17:08:24`):

    | Stage | 004205 | 170819 | Change |
    |---|---|---|---|
    | `first_audio_ms` | 4673 | 3742 | -20% (p95 4818) |
    | `first_sentence_ms` | 3504 | 2334 | -33% |
    | `first_token_ms` | 3618 | 2508 | -31% |
    | `main_llm_ttft_ms` | 570 | 632 | now times the first word |
    | `tts_net_ms` | 1148 | 1089 | -5% |
    | `classify_intent_ms` | 1372 | 766 | -44% |
    | `ollama_probe_ms` | 627 | 0 | gone |

    `speculative_hits` is 2 of 21. Every stage with a target still misses it,
    except `wake_ms`.
  - **Kaustav's notes:**
    - Clicks and stutters in the streamed voice (i): minimal.
    - Step 10: the greeting came about 3 to 4 s after he sat down. It was
      about 10 s before.
    - In the same photo the "stepped away" entry in SYSTEM_LOG is shown twice,
      joined by " // ".
    - The photo also shows that the HUD did not lock while he was away. Only
      the `STATUS: SECURITY_LOCKED` header and the log text changed. The orb
      stayed blue, and READY, COMMAND LINE and EXECUTE stayed live.
    - The photo's stamp is 23 s before the line was sent (17:39:17), so the
      two clocks differ.
  - **BLOCKERS:**
    1. **a `03ca554` FAIL.** He stopped his own "stepped away" line while
       Kaustav was away (`R:2045-2054`). Four "hey jarvis" cuts are
       unexplained (`R:770`, `R:928`, `R:1029`, `R:1450`), and one voice stop
       needed a second "stop" (`R:804-807`).
    2. **e `a323c29` PARTIAL.** `(first word)` is logged 36 times, but the
       Desktop files question failed 3 of 3 (`R:584`, `R:632`, `R:730`).
    3. **f `4782cb5` PARTIAL.** Clicks reach Windows with the HUD in front
       (`R:1254`), but the taskbar icon did not open. 13 right clicks fired
       against 16 left clicks.
    4. **Boot.** Start #1 stopped answering before the HUD opened
       (`R:160-163`), and the watchdog restarted it once. Start #2 was
       healthy.
  - **GAPS:**
    - **i `00c8193` PARTIAL.** `tts_net_ms` fell only 5%, and three replies
      took 2.0 to 2.6 s. One `speech paused`: a 240 ms stall during the face
      scan (`R:259`).
    - **Step 8** worked only after an explicit "look at my screen"
      (`R:1738-1757`).
    - **Unconfirmed:** the HUD's INTERRUPTED label in Step 6, and whether
      SECURITY_LOCKED cleared on his return.
    - **Skipped:** Step 9 (TV) and the Mousumi bridge.
- **fix(barge): the wake-tail guard starts at his first sound.** Blocker 1 of
  run 170819.
  - **What was wrong.** For the first 1.2 s of a line nothing spoken is a stop,
    because the words that summoned him are still in the recogniser. That time
    ran from SPEECH_START, which comes before the audio is asked for. The
    audio takes about a second, so the guard was over when he became audible.
    "hey jarvis" cut him 6, 9 and 15 characters in (`R:770`, `R:928`,
    `R:1029`). And a "jarvis" from about his first sound paired with a "shut
    up" 2.4 s later while nobody was at the desk (`R:2045-2054`).
  - **The fix.**
    - The 1.2 s run from the first sound the speaker reports.
    - A word heard before that sound, or inside the 1.2 s, never pairs with a
      word heard later.
    - While he is still silent, a whole "jarvis stop" cancels the line, as
      before. The first 1.2 s after SPEECH_START stay guarded there.
    - Palm and HUD stops work from the first moment.
    - A line that starts within 1 s of the last one gets no new guard, unless
      he was called in between. A search answer is one line per sentence;
      without this, every sentence would begin with 1.2 s of no voice stop.
    - The log line has `after_sound_ms`.
  - **Cost.** A real spoken stop in the first 1.2 s of his voice is ignored.
    So "Yes, sir?" can no longer be stopped by voice.
  - **Not covered.** `R:1450`: "hey jarvis" about 5 s into a line. Still
    unexplained.
  - **Proof.** `test_wake_tail_anchor.py`, 34/34, the last group through the
    real speaker engine with a slow download. Against HEAD it scored 20/34.
    `test_self_cut.py` now lets him talk for 1.3 s before the line it tests.
  - **Affected harnesses, all green:** absence_gate 80, barge_in 93,
    capture_threshold 27, empty_capture 57, latency_paths 60, latency_soak 45,
    live_gate_session2 168, live_gate_session4 100, orchestrator 59,
    proactive_return 29, return_greeting 22, self_cut 50, speaker_errors 5,
    speculative 63, speech_engine 124, stream_turn 52, tts_prepad_overlap 21,
    tts_streaming 32, turn_latency_stages 45, voice_session 69, wake_kws 42.
  - **UNPROVED LIVE.** Ask an open question. Say "hey jarvis" as he starts: he
    must go on. Say "Jarvis, stop" two seconds in: he must go quiet. Then step
    away and let him say the whole "stepped away" line to an empty room.
- **fix(files): "What files are on my Desktop?" lists the Desktop.** Blocker 2
  of run 170819.
  - **What was wrong.** The question failed 3 of 3 (`R:584`, `R:632`,
    `R:730`). The model sent `find_file` "Desktop", a search by file name, and
    he read out desktop.ini. The prompts offered `list_directory` only as a
    verb of `run_terminal_command`, which governance blocks.
  - **The fix.**
    - Every prompt offers `list_directory` as an action of its own, and the
      router retrieves it. The blocked command no longer offers to list.
    - `find_file` for a bare "Desktop", "Downloads", "Documents" or "Pictures"
      lists that folder. A file name is still searched for.
    - On this desk Windows keeps Desktop and Documents in OneDrive. The names
      now lead there: 12 files, where `~/Desktop` holds 3 old ones.
    - The count comes before the names, because the spoken summary sees only
      the first 1,200 characters. Hidden system files are left out.
    - On his phone a listing is lines of text, the newest 30, not raw JSON.
  - **Not covered.** `find_file` still searches `~/Desktop` and `~/Documents`,
    not the OneDrive ones, so a search by name misses files there.
  - **Proof.** `test_folder_listing.py`, 49/49 on a temporary home folder.
    Against HEAD it scored 17/47. The real embedder, offline, ranks
    `list_directory` first for four ways to ask.
  - **Affected harnesses, all green:** agent_core 47, agent_errors 14,
    agent_files 39, agent_governed 8, agent_metrics 22, agent_parallel 28,
    agent_runner 50, agent_schema 27, agent_search 32, agent_skills 27,
    agent_subagents 14, agent_tools 50, agent_trigger 52, agent_wave1 20,
    agent_wave2 29, agent_wave3 22, agent_wave4 19, agent_wave5 20,
    agent_wave6 24, agent_yield 15, answer_provenance 50, claims_guard 103,
    conversational_truthfulness 151, desk_fixes 93, dry_engine 50,
    gate_row_43 29, governance 7, live_gate_session2 168,
    live_gate_session4 100, protected_paths 70, reference_compliance 32,
    reply_effort 37, review_batch1 31, review_batch1_medium 114,
    router_warm 18, shelf_preload 46, shell_safety 90, stall_monitor 20,
    url_precondition 70.
  - **UNPROVED LIVE.** Ask "What files are on my Desktop?". The panel must show
    the files he sees on his Desktop, and the spoken count must be right. Then
    ask to find a file by name.
- **fix(gesture): a hand that relaxed is no longer a right click.** Blocker 3
  of run 170819.
  - **What was wrong.** 13 right clicks beside 16 left ones, held 1.63 to
    13.87 s (`R:1240`, `R:1292`), and the taskbar icon did not open. A pinch
    lands under a 0.30 gap but stays down until 0.60. A hand that relaxed at
    0.45, or curled into a fist, was still a held pinch, and opening it past
    1.5 s was a right click. A hand out of the picture counted as holding too.
  - **The fix.**
    - A hold is a right click only if the tips stayed within 0.40 all along
      (`JARVIS_DWELL_MAX_GAP`). Apart, in a fist or out of sight for more than
      0.3 s cancels it: no click at all.
    - Taps are untouched, curled ones too.
    - Every click line has the closest gap, the typical gap and the cursor in
      screen pixels. A cancelled hold gets a line as well.
  - **Cost.** A right click held loosely, past 0.40, is lost. The log line
    will say so, with the gap to tune by.
  - **Not covered.** Run 170819 logged no gap, so how many of the 13 were
    parked hands is not known. The missed taskbar click is not explained yet;
    the position in the log is there to explain it.
  - **Proof.** `test_gesture_parked_pinch.py`, 44/44: the real engine, daemon
    dispatch and pointer on synthetic hands. Against HEAD it scored 13/44. Two
    older tests pinned the right click after a fist and now pin the cancel.
  - **Affected harnesses, all green:** absence_gate 80, ambient_camera 15,
    calibrate_gesture 14, camera_owner 68, face_unmirrored 28,
    gesture_calibration 48, gesture_camera 61, gesture_click 12,
    gesture_dropout 23, gesture_engine 91, gesture_hold_gap 21,
    gesture_mirror 22, gesture_os_pointer 43, gesture_owner_hold 20,
    gesture_reticle 10, gesture_tap_scroll 51, live_gate_session4 100,
    lockdown_exits 84, perception_proc 91, review_batch5 72, same_pos_grace 32,
    screen_context 59, self_cut 50, shm_frame 35, single_source 27.
  - **UNPROVED LIVE.** Click a taskbar icon with a quick tap, then rest the
    hand half open for 5 s: no menu may open. Then hold the tips together for
    2 s: one menu. Compare `at=(x, y)` with the icon.
- **fix(health): /health answers while every worker is busy, and a miss says
  why.** Blocker 4 of run 170819.
  - **What was wrong.** The server answered 42 probes, missed three and was
    killed at 17:13:14 (`R:160`). The watchdog threw the reason away. No stacks
    came out either: the event loop was alive, and only a dead loop dumps them.
    `/health` waited for one of AnyIO's 40 worker threads. With all 40 busy it
    hangs; the harness shows it on the real route.
  - **The fix.**
    - `/health` runs on the event loop. Nothing it reads takes a lock.
    - The watchdog logs every miss with its count and reason: no answer within
      3 s, refused, or the HTTP error. The restart line has the last reason.
    - Two beats with a pool full and work waiting dump every stack, once a
      minute at most. That covers AnyIO's pool and asyncio's own, where the
      voice loop and the brain run.
    - Added: a dump as well when `/health` has answered nobody for 12 s while
      the loop is alive. That is after two misses and before the kill.
  - **Cost.** A probe no longer notices a full pool, so a server whose voice
    threads are all stuck is not restarted for it. The dump is the sign of it.
  - **Not covered.** That a full pool caused this kill is not proven. AnyIO's
    pool serves only `/health`, `/` and the HUD's files, so filling it takes a
    lot. If the kill comes back, the log will name the cause.
  - **Proof.** `test_health_probe.py`, 30/30: the real route behind 40 busy
    threads, the real probe against real sockets, the dumps in child
    processes. Against HEAD it scored 10/24.
  - **Affected harnesses, all green:** app_link 46, app_tokens 70,
    daemon_supervisor 24, google_auth_door 27, governor 28,
    hud_source_states 67, latency_soak 45, launcher 38, orchestrator 59,
    reasoning_leak 8, router_warm 18, shared_memory 29, stall_monitor 20,
    user_memory_isolation 21, watchdog_policy 93.
  - **UNPROVED LIVE.** After a normal run, `watchdog.log` should have no
    `/health probe failed` line past the boot. If it has one, read its reason
    and the `[STALL` block in the desk log.
- **fix(hud): his spoken lines appear once in SYSTEM_LOG.** From Kaustav's
  notes on run 170819.
  - **What was wrong.** A spoken line reaches the HUD as a message, with its
    first 80 characters as the title, because an alert must have a title
    (`background_monitor.py`, `orchestrator.py`, `overwatch_agent.py`). The
    log joined the two: "Welcome back, Sir. // Welcome back, Sir.".
  - **The fix.** In `hudStore.js`, where every producer passes.
    - The same text, whatever its case or spacing, is shown once.
    - A long line differed from its title only by the cut at 80 characters, so
      it would have stayed doubled. That title goes, the whole line stays.
    - A title that says something else still joins with " // ". The toasts
      follow the same rule.
  - **Proof.** `test_hud_daemon_log.py`, 27/27 with the real store in Node.
    With the new checks it scored 17/27 on HEAD. ESLint on `App.jsx` and
    `hudStore.js`: 6 errors before and after, none in the store. The HUD build
    passes, and `dist` has it.
  - **Affected harnesses, all green:** frontend_api_base 11, gesture_click 12,
    hud_assets 22, hud_source_states 67, launcher 38, lockdown_exits 84,
    proactive_return 29, review_batch5 72, ws_hub 52.
  - **UNPROVED LIVE.** Leave the desk and come back. SYSTEM_LOG must show the
    greeting once.
- **fix(fast-path): "fix the error" reads the screen.** From run 170819.
  - **What was wrong.** With a ZeroDivisionError on his screen he said "fix the
    error" (`R:1630`) and "yeah fix the error" (`R:1673`), and the model got
    both. The screen rule takes "this error" or "the error on my screen". "The
    error" alone points at nothing, so it was left out on purpose.
  - **The fix.** "Fix the error" counts when it is the whole request. In front
    it may have "yeah", "okay", "please", "hey Jarvis" or "can you", and
    "please" or "now" behind. Any other word sends it to the model as before:
    "how do I fix the error in my recipe" is not a screen read.
  - **Cost.** Said about an error that is in the talk and not on the screen, he
    reads the screen first.
  - **Proof.** `test_screen_error_intent.py`, 92/92, on both brain paths with no
    model asked. With the new checks it scored 80/92 on HEAD.
  - **Affected harnesses, all green:** agent_runner 50, agent_schema 27,
    agent_search 32, agent_subagents 14, agent_tools 50, desk_fixes 93,
    face_gate 21, failure_detection 17, fast_path_ack 50, latency_paths 60,
    partner_log_privacy 3, perception_proc 91, soft_lock_exit 31,
    speculative 63, stream_turn 52, tool_call 52, turn_latency_stages 45,
    user_memory_isolation 21, voice_lock 57.
  - **UNPROVED LIVE.** Put a traceback on the screen and say "Fix the error".
    He must quote it on the first try.
- **feat(lock): while he is away, the desk takes no commands.** From run 170819.
  - **What was wrong.** "Securing the interface until your return" (`R:2045`)
    secured nothing. The monitor sent a frame, the HUD changed a label, and
    every spoken and typed command still ran. "Hey Jarvis" at the locked desk
    was answered "Yes, sir?" 22 s before the unlock (`R:2507`).
  - **The fix.** `modules/absence_lock.py` holds one lock for the process. The
    monitor arms it when it says he has stepped away. While it is up, the voice
    loop, the full-duplex microphone, `/api/backdoor`, `/api/tasks`,
    `/api/autopilot`, an agent approval and the brain itself refuse. A refused
    call is not recorded or transcribed, and refused text is not logged.
  - **What lifts it.** A known face (the presence rule or the login scan), or
    `JARVIS_UNLOCK_CODE` typed on the HUD (`/api/unlock`; five wrong codes in a
    minute start a wait). Both clear the backend and the HUD together. After a
    code the desk does not lock again until the camera has seen somebody.
    A spoken code is not taken: it would go to a transcriber and into the log.
  - **The HUD.** `AbsenceLock.jsx` covers everything except the login overlays.
    What is behind it stays as he left it, and cannot be clicked or tabbed to.
    A reload while locked starts locked.
  - **It does not arm** when `JARVIS_NEVER_LOCK` is set, or when there is no
    unlock code, because a camera fault would then leave no way in. The log says
    `[LOCK] absence lock NOT armed`, and he no longer claims to have locked.
  - **Not affected.** His phone (Telegram, the app), and stopping his speech.
  - **Cost.** Commands wait until the camera names him, or he types the code. If
    he sits out of the camera's view and says nothing for 30 s, it can lock on
    him.
  - **Not covered.** The small Sidecar and Notch windows show no lock screen, so
    the calendar and task list stay readable there. Windows is not locked. A
    restart drops the lock, and the login scan takes its place.
  - **Proof.** `test_absence_lock.py`, 89/89, on the real monitor, routes, voice
    loop and brain doors, and on App.jsx's own frame handler under Node. On HEAD
    it scored 21/87. The lock screen was also looked at in Chrome against a
    stand-in backend: wrong code, reload, right code. `npm run build` exits 0,
    and eslint has the same 6 errors as before.
  - **Affected harnesses, all green:** absence_gate 80, admin_override 34,
    agent_subagents 14, agent_trigger 52, agent_wave3 22, agent_wave6 24,
    answer_provenance 50, backdoor_gate 15, briefing_truthfulness 48,
    capture_threshold 27, claims_guard 103, clock_sanity 20, code_writer 39,
    confirm_path 81, conversational_truthfulness 151, daemon_supervisor 24,
    desk_fixes 93, empty_capture 57, fact_governance 33, fast_path_ack 50,
    folder_listing 49, gate_row_43 29, health_probe 30, hud_daemon_log 27,
    hud_source_states 67, identity_challenge 61, intent_fallback 22,
    latency_paths 60, live_gate_session2 168, live_gate_session4 100,
    lockdown_exits 84, log_encoding 11, loop_hygiene 28, orchestrator 59,
    owner_notify 20, partner_contact 47, partner_log_privacy 3,
    partner_messaging 36, partner_send_gate 26, perception_proc 91,
    presence_grace 18, proactive_return 29, proactive_rules 134,
    reply_effort 37, return_greeting 22, review_batch1 31,
    review_batch1_medium 114, review_batch2_medium 83, review_batch3 20,
    review_batch5 72, romanise_nudge 15, router_warm 18, schedule_claims 67,
    screen_error_intent 92, self_cut 50, single_source 27, soft_lock_exit 31,
    speculative 63, stall_monitor 20, stream_turn 52, turn_latency_stages 45,
    user_memory_isolation 21, voice_lock 57, voice_loop_owner 66,
    voice_session 69, watchdog_policy 93, ws_reader 31.
  - **UNPROVED LIVE.** Leave the desk for a minute. The HUD must show DESK
    LOCKED, "Hey Jarvis" must be refused, and coming back must open both. Then
    leave again, cover the camera, and type the code.
- **chore(tts): the wait for his voice, in two numbers.** From run 170819.
  - **What was missing.** `tts_net_ms` was about 1 s on a turn's first clip.
    Every clip opens a new WebSocket, and nothing said whether the second goes
    into the connection or into the voice. The two need different cures.
  - **What is logged now.** One line per cloud clip, `[SPEAKER] tts net
    connect_ms=... first_byte_ms=...`. The first is DNS, TCP, TLS and the
    WebSocket handshake. The second runs from the open socket to the first
    audio byte. A turn's first clip also puts `tts_connect_ms` and
    `tts_first_byte_ms` into the latency record, and `measure_latency.py`
    prints both. What is left of `tts_net_ms` is the wait for 0.4 s of speech.
  - **How.** `edge_tts` does not say when its socket is up. It reads its own
    `partial_text` to write the request, which is the first thing it does on an
    open socket, and that read is noted. If a later version stops doing it, the
    clip plays as before and no number is logged.
  - **Nothing else changes.** The same request, the same bytes. The line is
    written after playback has the first piece.
  - **Proof.** `test_tts_net_split.py`, 24/24: the installed `edge_tts` against
    a WebSocket server on this machine, then the real engine. The clip is the
    same byte for byte, and every block is in the AEC reference before SDL gets
    it. On HEAD it scored 14/24.
  - **Full suite:** 199/199 harnesses, 7792 checks. Two earlier runs of the same
    code had one timing check fail each, while an IDE installer used the CPU:
    `test_groq_no_sdk_sleep.py` (2.62 s where 0.10 s is normal), then
    `test_shm_frame.py`. Alone, each passed five times out of five.
  - **Affected harnesses, all green:** absence_gate 80, agent_wave3 22,
    answer_provenance 50, barge_in 93, capture_threshold 27, claims_guard 103,
    conversational_truthfulness 151, empty_capture 57, latency_paths 60,
    latency_soak 45, live_gate_session2 168, live_gate_session4 100,
    presence_grace 18, proactive_return 29, proactive_rules 134,
    return_greeting 22, router_probe_telemetry 37, runner_log_isolation 7,
    self_cut 50, single_source 27, speaker_errors 5, speculative 63,
    speech_engine 124, stall_monitor 20, stream_turn 52, tts_prepad_overlap 21,
    tts_streaming 32, turn_context_parallel 24, turn_latency_stages 45,
    voice_session 69, wake_kws 42, wake_tail_anchor 34.
  - **UNPROVED LIVE.** After ten turns, run `measure_latency.py` on the day's
    log and read the p50 of `tts_connect_ms` and `tts_first_byte_ms`. If
    connecting is most of it, a socket opened early is the fix.
- **WP-4.8 live run 222558 (2026-12-25, 22:25 to 23:08, 15 turns).** The first
  run with the eight fixes above live (HEAD `5949a10`). The log is
  `jarvis-backend/logs/desk-20261225-222558.log`, cited as `V:` by `grep -n`
  line. 42 minutes, 0 restarts, 0 tracebacks, a clean shutdown
  (`V:3728-3747`). What Kaustav saw or heard is marked as his. WP-4.8 stays
  open: six blockers.
  - **PROVED PASS LIVE:**
    - **2 `ebe3cae`.** `list_directory` read 12 entries from the OneDrive
      Desktop, the panel opened, and he named the newest one (`V:1003-1007`,
      `V:1027`).
    - **6 `a188eaa`.** "yeah fix the error" and "fix the error" went straight
      to `read_screen` the first time each was heard, and he named the
      ZeroDivisionError (`V:1890-1909`, `V:2065-2079`, `V:3131-3148`).
    - **8 `5949a10`.** 72 clips logged `connect_ms` and `first_byte_ms`, and
      `measure_latency.py` read them.
  - **PARTIAL:**
    - **7 `94bee36`.** It locked and opened by face twice (`V:2437`, `V:2503`,
      `V:3296`, `V:3321`). Kaustav saw only the code box and the unlock button.
      The "stepped away" line played to its end (`V:2439-2449`). The typed code
      and a blocked click were not tried.
    - **4 `ac323ae`.** 501 of 505 probes were answered. Three misses were in
      the boot (`V:318-320`), which also dumped the stacks once (`V:61`). One
      came after it (`V:501`).
  - **Latency at p50, against 170819** (`tools/measure_latency.py --since
    2026-12-25T22:26:00`):

    | Stage | 170819 | 222558 | Change |
    |---|---|---|---|
    | `first_audio_ms` | 3742 | 3475 | -7% (p95 8588, was 4818) |
    | `first_sentence_ms` | 2334 | 2671 | +14%, slower |
    | `first_token_ms` | 2508 | 2044 | -19%, only 4 turns |
    | `main_llm_ttft_ms` | 632 | 396 | -37%, only 4 turns |
    | `classify_intent_ms` | 766 | 590 | -23% |
    | `ollama_probe_ms` | 0 | 0 | 12 of 12 turns |
    | `tts_net_ms` | 1089 | 884 | -19% |
    | `tts_connect_ms` | - | 596 | new |
    | `tts_first_byte_ms` | - | 233 | new |

    `first_audio_ms` is 37.5% under the 5557 ms of the first baseline.
    `stt_ms` is 835, `tts_decode_ms` 2, `speculative_hits` 0 of 15. The p95 is
    mostly one turn whose cloud transcription timed out after 7 s (`V:584`).
    Connecting is about two thirds of the wait for his voice.
  - **BLOCKERS:**
    1. **1 `fc43d98` FAIL.** The spotter heard "hey jarvis" in his own voice
       and cut him off twice, 1.4 s and 1.7 s after his first sound
       (`V:644-649`, `V:1292-1295`). The 1.2 s guard was over. No wake
       word came before either line.
    2. **New: the first word is lost.** Kaustav misses the first word of
       nearly every spoken reply. The log can't show it.
    3. **New: clear requests answered "I didn't catch that, Sir".** Six of six:
       "show me the corrected line" (`V:2011`, `V:2042`, `V:2124`) and "thank
       you" (`V:2569`, `V:2613`, `V:2655`). The transcripts were good and the
       model answered in under 1 s. The France question worked (`V:2965`).
    4. **3 `b8b0b35` FAIL.** Eight tries on the taskbar gave one left click at
       (895, 1063), where Kaustav saw nothing open (`V:1314`), one right click
       after 5.76 s at (579, 1072) (`V:1239`), and six cancelled holds of 3.6
       to 22.5 s.
    5. **5 `38a0f2a` NOT PROVED, and the HUD label FAILS.** As reported, the
       status pill never said INTERRUPTED at the palm stop (22:59:21,
       `V:3167`). SYSTEM_LOG was not on the screen at all, so the "stepped
       away" entry could not be checked. (Corrected 2026-12-26: this said that
       the recording shows a blank pill. The recording ends at 22:40:01, 19
       minutes before that stop, and its pill always has a word.)
    6. **7 `94bee36`, the refusal is spoken.** Off camera, "hey jarvis" at the
       locked desk was refused (`V:2460`, `V:2474`), but he said "The desk is
       locked, Sir" aloud (`V:2461`, `V:2475`). It must be silent.
  - **Smaller:**
    - The code filter put "I have generated the code for you, Sir." in place of
      the first sentence about the Desktop files (`V:1012-1013`).
    - The second "Welcome back" was dropped by the greeting cooldown
      (`V:3323`), as designed.
- **fix(barge): "hey jarvis" alone no longer stops him.** Blocker 1 of run
  222558.
  - **What was wrong.** While he speaks, "hey jarvis" counted as a whole stop.
    The spotter heard it in his own voice, 1.4 s and 1.7 s after his first sound
    (`V:644-649`, `V:1292-1295`). His sentence had neither word, and the map of
    his own clip had not heard them either. From 19 to 25 December it was
    reported 23 times while he spoke, and 20 of those cut him off.
  - **The fix.**
    - A spoken stop needs a stop word: "Jarvis, stop". "Hey Jarvis" and then
      "stop" within 2.5 s works as well.
    - "hey jarvis" no longer resets the recogniser while he speaks, so "Hey
      Jarvis, stop" arrives whole.
    - Palm and HUD stops are untouched and work from the first moment.
  - **Cost.** "Hey Jarvis" no longer silences him.
  - **Not covered.** A misheard "hey jarvis" and a misheard stop word of his
    own within 2.5 s still cut him off. In an offline replay a real call over
    his voice paired like that in 10 of 32 mixes. Without the pairing it was 8,
    and "Hey Jarvis ... stop" worked 11 times instead of 24, so it stays.
  - **Proof.** `test_barge_in.py`, 108/108, 99 on the code before.
    `test_self_cut.py` replays both calls over three of his lines through the
    real recogniser: 53/53, 51 before. `test_wake_kws.py` 44/44, 43 before.
  - **Affected harnesses, all green:** absence_gate 80, absence_lock 89,
    capture_threshold 27, config_log 39, empty_capture 57, latency_paths 60,
    latency_soak 45, live_gate_session2 168, live_gate_session4 100,
    orchestrator 59, proactive_return 29, return_greeting 22, self_cut 53,
    speaker_errors 5, speculative 63, speech_engine 124, stream_turn 52,
    tts_prepad_overlap 21, tts_streaming 32, turn_latency_stages 45,
    voice_session 69, wake_kws 44, wake_tail_anchor 34.
  - **UNPROVED LIVE.** Ask an open question. Say "hey jarvis" three seconds in:
    he must go on. Say "Jarvis, stop": he must go quiet. Then the open palm.
- **fix(brain): "show me the corrected line" has something to point at.**
  Blocker 3 of run 222558.
  - **What was wrong.** Six clear requests were answered "I didn't catch that,
    Sir" (`V:2011`, `V:2042`, `V:2124`, `V:2569`, `V:2613`, `V:2655`). The model
    wrote it each time.
    - Of a screen read, history kept only `[Executed: read_screen. Done.]`. What
      he had said about the error was gone.
    - Prompt rule 3b gave the model that exact sentence for unclear input, and
      each one went into the history for the next turn to copy. The copying is
      an inference: the prompt is not logged.
  - **The fix.**
    - The spoken answer joins the line of the read, on the voice, typed and
      phone doors. The model also sees the first 900 characters of what was on
      the screen, because in this run he never spoke the code itself (`V:1897`,
      `V:2071`).
    - That text is marked as data. The lock check, the proof that an action
      ran and the digest on disk never see it. Without that, `brain.py` open in
      an editor could have locked him out of the conversation.
    - A bare "I didn't catch that" is left out of the history the model gets.
    - Rule 3b asks one short question about what is missing, and has no
      sentence to copy. It still never guesses an intent (F-31).
    - "Yeah, thank you" and "okay thanks" get "Very good, Sir." with no model.
      "Yeah, okay" still goes to the model: that is how he accepts an offer.
  - **Cost.** Screen text goes to the cloud model again on the next turns, up
    to 12 messages. It went there once before.
  - **Not covered.** A web search or a camera look has the same gap: history
    keeps only that it ran.
  - **Proof.** `test_screen_answer_memory.py`, 33/33: "fix the error" and then
    "show me the corrected line" through the real voice loop and brain, with a
    fake model. Against HEAD it scored 18/33. `test_fast_path_ack.py` 76/76,
    65 before.
  - **Affected harnesses, all green:** absence_lock 89, answer_provenance 50,
    briefing_sources 44, claims_guard 103, conversational_truthfulness 151,
    desk_fixes 93, empty_capture 57, face_gate 21, fast_path_ack 76,
    folder_listing 49, intent_fallback 22, latency_paths 60, llm_failover 70,
    loop_hygiene 28, memory_entry 32, partner_log_privacy 3,
    perception_proc 91, review_batch2_medium 83, review_batch3 20,
    schedule_claims 67, screen_context 59, screen_error_intent 92,
    soft_lock_exit 31, speculative 63, store_paths 11, store_retirement 15,
    stream_turn 52, turn_context_parallel 24, turn_latency_stages 45,
    user_memory_isolation 21, voice_lock 57, voice_loop_owner 66,
    voice_session 69, working_memory_lock 4, ws_hub 52.
  - **UNPROVED LIVE.** The model's own wording can only be judged live. With an
    error on the screen say "fix the error", "show me the corrected line" and
    "yeah, thank you".
- **fix(tts): the wake-up tone lasts until his first word.** Blocker 2 of run
  222558. Kaustav has not run the `JARVIS_TTS_PREPAD_MS=1000` test, and chose to
  have this built unproved.
  - **What was wrong.** The first word of nearly every reply was lost. A 150 ms
    tone wakes the Bluetooth speaker. It played when the voice was asked for
    (`06089da`), and then came digital silence until the voice arrived: 623 to
    2688 ms in this run, 737 at the median. Kaustav does hear the "Yes" of
    "Yes, sir?", which is cached, so there the word follows the tone at once.
    That the speaker sleeps again so soon is a suspicion. The silence is
    measured.
  - **The fix.**
    - The tone plays from the request to the first word and fades out under it.
      The 150 ms minimum stays, because "Yes" is heard with it.
    - It also fills the wait for a later sentence that is late, and for a reply
      that follows another. Nothing waits for it there.
    - A stop, a voice that never comes and a 20 s limit end it.
    - New log line `speaker kept awake tone_ms=...` before the first word.
  - **Proof.** `test_tts_awake_tone.py`, 35/35, measured in the samples SDL
    writes: with the voice 0.9 s away the silence before the word went from
    766 ms to under 20. Against HEAD it scored 27/35. The word itself is not
    later, `tts_net_ms` is unchanged, and the tone is not in the echo
    canceller's reference, which still has each block before SDL.
  - **Seen on the way.** `test_tts_streaming.py` failed one check twice in a
    row, "the reference ends where the sound did", which compares with the
    clock. The next three full runs and 24 of 24 repeats of that check passed,
    on the old code as well. So it is a timing check that a busy machine can
    fail.
  - **Affected harnesses, all green:** absence_gate 80, absence_lock 89,
    barge_in 108, capture_threshold 27, empty_capture 57, latency_paths 60,
    live_gate_session2 168, proactive_rules 134, self_cut 53, speaker_errors 5,
    speculative 63, speech_engine 124, stall_monitor 20, stream_turn 52,
    tts_net_split 24, tts_prepad_overlap 21, tts_streaming 32,
    turn_latency_stages 45, voice_session 69, wake_tail_anchor 34.
  - **UNPROVED LIVE.** Ask three questions and listen for the first word. If it
    is still lost, the tone is not the cause: set `JARVIS_TTS_PREPAD_MS=1000`,
    and then look at `00c8193`.
- **fix(gesture): a tap ends when the fingers part, and a right click is
  tight.** Blocker 3 of run 222558.
  - **What was wrong.** A pinch ended only when the tips were more than 0.60
    hand sizes apart. Kaustav's relaxed hand rests at 0.31 to 0.53, so 13
    pinches stayed down for 1.8 to 25 s and were then cancelled: the taskbar
    clicks never came. One hand parked at 0.32 gave a right click.
  - **The fix.**
    - A pinch also ends when the gap is 0.20 wider than at its closest, for two
      frames (`JARVIS_TAP_REOPEN`). That is a left click under 1.5 s.
    - After such a half-open tap the next pinch must close to 0.25, and no grab
      starts until the hand opens. So a hand at rest does not click again.
    - A right click needs the tips within 0.25, typically and all along. It was
      0.40 (`JARVIS_DWELL_MAX_GAP`).
    - The log line has the closest, the typical and the release gap.
  - **Cost.** A pinch he did not mean used to be cancelled in silence when his
    hand stayed half open. Now it is a left click. A loose right click, 0.25 to
    0.40, is lost, and one that loosens before 1.5 s is a left click.
  - **Not covered.** With all fingers curled, a short tap that stops half open
    is still a grab: a closing fist looks the same. This run had no such grab.
    A tap that opens by less than 0.20 is still not seen.
  - **Proof.** `test_gesture_parked_pinch.py`, 126/126. The 13 stuck pinches,
    rebuilt from their logged gaps with noise, give one left click each and
    nothing after it. A minute of steering gives none. Against HEAD it scored
    43/126. Two checks in `test_gesture_engine.py` now expect the click.
  - **Affected harnesses, all green:** absence_gate 80, ambient_camera 15,
    barge_in 108, calibrate_gesture 14, camera_owner 68, contracts 68,
    event_bus 72, face_gate 21, face_unmirrored 28, frame_bus 30,
    gesture_arbiter 28, gesture_calibration 48, gesture_camera 61,
    gesture_click 12, gesture_dropout 23, gesture_engine 91,
    gesture_hold_gap 21, gesture_mirror 22, gesture_os_pointer 43,
    gesture_owner_hold 20, gesture_reticle 10, gesture_roi 29,
    gesture_tap_scroll 51, hud_source_states 67, live_gate_session4 100,
    lockdown_exits 84, memory_entry 32, perception_proc 91, presence_grace 18,
    proactive_return 29, review_batch5 72, same_pos_grace 32,
    screen_context 59, self_cut 53, shm_frame 35, single_source 27,
    soft_lock_exit 31, speech_engine 124, store_retirement 15,
    voice_session 69, wake_tail_anchor 34, ws_hub 52.
  - **UNPROVED LIVE.** Click five taskbar icons with the hand relaxed, then hold
    one tight for 2 s. Read `gap=`, `typical=` and `release=` on each line.
- **fix(hud): INTERRUPTED for 1.5 s, and SYSTEM_LOG and toasts after an
  unlock.** Blocker 5 of run 222558.
  - **What was wrong.**
    - The pill had no INTERRUPTED label. The backend also goes on to LISTENING
      at once, and the page draws once per frame, so nothing was drawn.
    - SYSTEM_LOG shows while the status is `security_*`. The absence lock covers
      it for just that time.
    - A toast's 8 s ran out behind the lock.
  - **The fix.**
    - The pill says INTERRUPTED for 1.5 s after a voice, palm or HUD stop, or
      until he speaks again. An unknown status says READY, so there is always a
      word.
    - SYSTEM_LOG stays 10 s after an unlock. It keeps one line, so "stepped
      away" would be typed over by "Welcome back". The spoken lines and alerts
      of the absence now stand above it with their time: the first and the last
      three.
    - A toast's clock starts at the unlock.
    - The hold is in the HUD, not in `barge_in.py`: there it would keep the
      microphone waiting for 1.5 s. `App.scss` is untouched.
  - **Not covered.** The small notch window has no INTERRUPTED label.
  - **Proof.** `test_hud_interrupted.py`, 36/36. The built page in headless
    Chrome against a scripted backend, on HEAD: SPEAKING, LISTENING, and after
    an unlock no log and no old toast. Now: SPEAKING, INTERRUPTED for 1518 ms,
    LISTENING, and after an unlock both lines and both toasts. `npm run build`
    passes. ESLint finds the same 6 errors in `App.jsx` as before.
  - **Affected harnesses, all green:** absence_gate 80, absence_lock 89,
    barge_in 108, empty_capture 57, frontend_api_base 11, gesture_click 12,
    hud_assets 22, hud_daemon_log 27, hud_source_states 67, launcher 38,
    lockdown_exits 84, orchestrator 59, proactive_return 29,
    return_greeting 22, review_batch5 72, self_cut 53, tts_streaming 32,
    voice_session 69, wake_kws 44, wake_tail_anchor 34.
  - **UNPROVED LIVE.** Stop him by palm and by voice and read the pill. Leave
    until the desk locks, come back, and read SYSTEM_LOG within 10 s.
- **fix(lock): a locked desk refuses a voice in silence.** Blocker 6 of run
  222558.
  - **What was wrong.** "hey jarvis" from off camera made him say "The desk is
    locked, Sir. Let the camera see you, or type your code." twice, to an empty
    room. Three sites in `main.py` spoke it, and so did a refusal by the brain.
  - **The fix.**
    - The wake word, the turn that was being heard when the lock came up, and
      the full-duplex microphone: a log line and a frame for the HUD, no speech.
    - The brain's refusal is no longer a sentence. If the lock comes up while he
      thinks, that turn is silent too.
    - His name does not chime at a locked desk.
    - The lock screen says "Voice command refused." for 5 s.
    - The spoken line is gone from the code, so no door can say it.
      "Welcome back" is as it was.
  - **Cost.** Somebody at the desk whom the camera does not see hears nothing.
    The way in is on the screen only.
  - **Proof.** `test_absence_lock.py`, 108/108: the real voice loop, brain and
    full-duplex callbacks. Its 21 new or changed checks fail on HEAD. The built
    page in headless Chrome shows the notice, and drops it again.
  - **Affected harnesses, all green:** absence_gate 80, admin_override 34,
    barge_in 108, calendar_target_threads 19, claims_guard 103, code_writer 39,
    desk_fixes 93, empty_capture 57, fast_path_ack 76, hud_daemon_log 27,
    hud_interrupted 37, hud_source_states 67, latency_paths 60,
    listen_request 12, live_gate_session2 168, live_gate_session4 100,
    lockdown_exits 84, orchestrator 59, owner_notify 20, presence_grace 18,
    proactive_return 29, proactive_rules 134, reply_effort 37,
    return_greeting 22, screen_error_intent 92, speculative 63,
    speech_engine 124, stream_turn 53, turn_latency_stages 45,
    user_memory_isolation 21, voice_loop_owner 66, voice_session 69,
    wake_kws 44.
  - **UNPROVED LIVE.** Lock the desk, say "hey jarvis" from off camera twice:
    no sound, two `[LOCK] voice refused` lines, the notice on the screen.
- **fix(speech): a list with semicolons is not code.** From "Smaller" of run
  222558.
  - **What was wrong.** Asked for the files on the Desktop, he said "I have
    generated the code for you, Sir." Four semicolons were enough to call a
    sentence code. The log does not hold the reply he had, but a list such as
    "a.lnk; b.lnk; c.lnk; d.lnk; e.lnk" gives exactly that line.
  - **The fix.** `speech_sanitizer.py` also wants a real sign of code: a brace,
    `=>`, an assignment, a call that ends in a semicolon, a keyword that starts
    a line, two lines of CSS or an SQL verb. Fences, markup and action payloads
    are removed as before.
  - **Cost.** Bare code of semicolons only, such as `int x; float y;` four
    times without a fence, is now read aloud.
  - **Seen on the way.** The suite runner reported 16 new rows in the live log
    folder, `jarvis-20261226.jsonl`. They came from `test_tts_prepad_overlap.py`
    and the log line that `2f99d8b` added. `206278e` gives that harness a temp
    folder, and the file, which held nothing else, is removed.
  - **Proof.** `test_speech_sanitizer.py`, 61/61, with six lists and eight
    kinds of bare code. Against HEAD 18 of its checks fail. Full suite after
    `206278e`: 202/202 harnesses, 8080 checks, 118 s, live log untouched.
  - **Affected harnesses, all green:** code_writer 39, desk_fixes 93,
    speech_engine 124, stream_turn 53, tts_prepad_overlap 21.
  - **UNPROVED LIVE.** Say "list the files in my Desktop folder": he reads out
    names.
- **WP-4.8 live run 011449 (2026-12-26, 01:14 to 01:37, 15 turns).** The first
  run with commits A to G live (HEAD `2e2430b`). The log is
  `jarvis-backend/logs/desk-20261226-011449.log`, cited as `N:` by `grep -n`
  line. 23 minutes, one start, 0 restarts, 0 tracebacks, two single `/health`
  misses while it booted (`N:105`, `N:148`), a clean shutdown
  (`N:1161-1177`). What Kaustav saw or heard is marked as his. WP-4.8 stays
  open: three blockers.
  - **PROVED PASS LIVE:**
    - **C `2f99d8b`.** The tone covered the wait for the voice, 1478, 1610 and
      1458 ms (`N:320`, `N:368`, `N:420`). By Kaustav's ear the opening words
      were clear, three times out of three.
    - **G `2e2430b`, the request.** The 12 entries of the OneDrive Desktop were
      read out (`N:1089-1110`), and "I have generated the code for you" was
      said nowhere in the run. The new rule itself was not needed: this list
      had commas and not one semicolon.
    - **A `4a9518b`, one half.** "Hey Jarvis" alone let him talk on
      (`N:635-636`).
    - **B `7c884be`, one half.** No "I didn't catch that" loop. It was said
      once, for a capture with no words in it (`N:793-794`).
  - **PARTIAL:**
    - **E `2f43b8a`.** Kaustav saw INTERRUPTED on his voice stop. The voice
      ended about 40 ms after the hit (`N:640-643`).
  - **Speed against run 222558, median of all turns with a voice:**
    - first_audio 3462 ms (was 3475), first_sentence 2012 (2671), first_token
      1936 (2044), classify_intent 787 (590).
    - tts_net 1489 (884): tts_connect 554 (596), tts_first_byte 852 (233).
    - The two runs have different turns. On streamed turns alone first_audio
      went from 2970 (4 turns) to 3615 (11 turns), because the cloud voice took
      0.6 s longer to send its first byte.
  - **BLOCKERS:**
    - **1. He cuts himself off (A `4a9518b`).** Three times while Kaustav was
      silent. Twice a false "hey jarvis" paired with a false stop word after
      it: "quiet" 2.4 s later (`N:369-375`) and "enough" 1.9 s later
      (`N:538-547`). Once a false whole "jarvis stop" after 21 characters
      (`N:933-935`).
    - **2. Follow-ups on the screen (B `7c884be`).** "I said fix the error" did
      not read the screen (`N:848-858`). "Show me the corrected line" got
      "Which script file contains the line" (`N:942-953`). "Yeah thank you" and
      "yeah ok thanks" went to the model (`N:982-991`, `N:1025-1034`).
    - **3. The camera side went quiet without an error.** The face checks ran
      once a second until 01:18:43 (`N:255`), came back for one check
      (`N:303`), and never again. The cursor overlay left twice for want of a
      state frame (`N:263`, `N:334`). No fault, no supervisor restart. Kaustav
      saw the webcam light stay on and a camera picture on the HUD. The log has
      one camera stream, from 01:17:12 (`N:123`), and its owner let go of the
      camera at `N:277`.
  - **NOT EXERCISED:** D `f8f9047`, F `60ec7c8`, the palm stop, and E's
    SYSTEM_LOG after an unlock. With no camera the desk could not lock either:
    the log has no lock line.
- **fix(camera): one webcam owner, and a camera that stops is noticed.**
  Blocker 3 of run 011449. Kaustav's answer after the run: the HUD preview was
  still MOVING around 01:19, while the face checks had stopped.
  - **What was wrong.**
    - The gesture daemon opened the webcam at boot, put one frame on the bus and
      loaded models for two and a half minutes. The bus went cold after 1.5 s,
      the HUD feed took that for a free camera and opened a second capture.
    - The reader opened the new capture before it let go of the old one. A
      reopen that gave no frame counted as a success, so it tried for ever, and
      printed nothing.
    - A pass without a frame was skipped: no face check, no HUD state, no line.
      The supervisor asked only whether the thread was alive, and its restart
      did nothing while the daemon was running.
  - **The fix.**
    - Whoever opens the webcam is registered until the capture is released. The
      HUD feed, the login scan, ambient vision and the gesture daemon ask for
      that holder, not for a warm bus. A holder without a picture is waited for,
      never opened against.
    - The reader thread feeds the bus from the moment the device opens.
    - Reopening releases first. A reopen must bring a steady picture, three that
      do not end the session. Each is logged, three lines in five minutes at
      most, and the next line says how many were held back.
    - `restart()` stops, then starts. The supervisor calls it after 30 s without
      a frame. A soft lock stays up through it. An old session that hangs in a
      read ends by itself, and the new one waits for the webcam.
    - After 3 s without a frame the HUD chip says NO PICTURE and the camera
      panel NO CAMERA PICTURE. The stream's last image is a red cross, not the
      last frame. `camera_error` now reaches the HUD too, it never did.
  - **Limits.**
    - That the second capture starved the first is what the log and his answer
      point to. The real webcam was not opened to prove it.
    - A camera that hangs while it is being opened is not covered by the 30 s.
    - `enroll_face.py` and `calibrate_gesture.py` are programs of their own and
      still open the webcam themselves. Run them with J.A.R.V.I.S. off.
  - **Proof.** `test_camera_recovery.py`, 55/55, with the real session loop,
    reader, login scan and supervisor over a fake webcam. On HEAD the same
    sequence has two captures at once and 49 silent reopens. The built page in
    headless Chrome shows the cross, then NO CAMERA PICTURE, then the feed.
  - **Affected harnesses, all green:** absence_gate 80, absence_lock 108,
    ambient_camera 15, ambient_presence 62, barge_in 108, camera_owner 68,
    camera_stream 15, contracts 68, controllers 50,
    conversational_truthfulness 151, cursor_overlay 61, daemon_supervisor 24,
    desk_fixes 93, empty_capture 57, event_bus 72, face_unmirrored 28,
    frame_bus 30, gesture_camera 61, gesture_engine 91, gesture_hold_gap 21,
    gesture_mirror 22, gesture_os_pointer 43, gesture_owner_hold 20,
    governor 28, hud_daemon_log 27, hud_interrupted 37, hud_source_states 71,
    live_gate_session4 100, lockdown_exits 84, log_encoding 11, login_scan 27,
    memory_entry 32, orchestrator 59, perception_proc 91, presence_grace 18,
    proactive_return 29, proactive_rules 134, return_greeting 22,
    review_batch5 72, same_pos_grace 32, screen_context 59, self_cut 53,
    shm_frame 35, single_source 27, speculative 63, speech_engine 124,
    tts_net_split 24, tts_prepad_overlap 21, turn_context_parallel 24,
    turn_latency_stages 45, vision_lazy 6, voice_loop_owner 66,
    voice_session 69, wake_tail_anchor 34, ws_hub 52, ws_reader 31.
  - **UNPROVED LIVE.** Say "wake up" while he is still loading: the log must
    have no `HUD feed owner started`. Then keep the camera panel open for five
    minutes: `[FACE-GATE]` lines go on, or `[CAMERA]` lines say why not.
- **fix(barge): his own voice does not stop him any more.** Blocker 2 of run
  011449: three voice stops with nobody speaking (`N:` 21, 45 and 88 characters
  into a line).
  - **What was wrong.**
    - A false "hey jarvis" paired with a false "quiet" 2.4 s later, and with a
      false "enough" 1.9 s later. Of the 14 paired cuts from 19 to 26 December
      only two ended in "stop".
    - Once the recogniser heard a whole "jarvis stop" in his own sentence. The
      map of his clip had no "stop" there, so it counted.
  - **The fix.**
    - Across two results a name pairs with "stop" and nothing else (D10).
      "Jarvis, quiet" in one breath still works.
    - Every spoken stop is measured (D11). What he plays is taken out of the
      last two seconds of the microphone. Less than -8 dB left in the last
      second means it was him, and he talks on (`modules/left_over.py`).
    - Every candidate logs `left_db` and `his_words`: the ones that count, the
      ones left out for it, and whole stops the clip map had already ignored.
    - It fails open. No recording, no samples of the clip, no scipy, a fault or
      a reference that does not fit: the stop counts as before.
    - A whole stop said again 0.8 to 4 s later counts whatever is left.
    - Palm and HUD stops do not go through any of this.
  - **Measured offline** (real recogniser, 36 of his real lines, Windows voices,
    three simulated rooms, one of them also with automatic gain).
    - His own hits left -9.2 dB at most, a real stop about -3 dB. At -8 dB none
      of 471 own hits pass and 276 of 280 real whole stops do. 10 ms each.
    - Old and new controller on the same mixes: he cuts himself off in 0 of 66
      lines, before in 2. Real stops: 107 of 249 now, 114 before. So about one
      in sixteen is lost, most of what is missed was missed before as well.
    - "Hey Jarvis" alone, over his voice, still ends in a cut in 19 of 64
      (before 25), because his own words then follow a real name.
  - **Limits.** A real room, noise suppression and Bluetooth leave more behind
    than the simulation. That makes the check pass more, not less. The -8 dB
    has to be confirmed from the `left_db` values of a live run.
  - **Test only.** `test_tts_streaming.py` failed 30/32 on every commit today,
    also before this one: Windows 11 gives a program without a visible window
    coarse timers. It now asks for fine ones for itself, 32/32.
  - **Proof.** `test_left_over.py`, 44/44, 12/31 on the code before.
  - **Affected harnesses, all green:** audio_hub 45, barge_in 109,
    capture_threshold 27, empty_capture 57, hud_interrupted 37,
    latency_paths 60, orchestrator 59, proactive_return 29, self_cut 53,
    speaker_errors 5, speech_engine 124, stall_monitor 20, tts_awake_tone 35,
    tts_net_split 24, tts_prepad_overlap 21, tts_streaming 32,
    turn_latency_stages 45, voice_session 69, wake_kws 44, wake_tail_anchor 34.
  - **UNPROVED LIVE.** Let him read something long, stay silent: he finishes.
    Then "Jarvis, stop" over him three times: `voice stop` with its `left_db`.
- **fix(brain): "I said fix the error", the corrected line, "yeah ok thanks".**
  Blocker 1 of run 011449. Kaustav's answer after the run: PowerShell showed
  only the error text, no line of code.
  - **What was wrong.**
    - "I said fix the error" (`N:848`) is not "fix the error" to the fast lane.
      The model got it and asked which error he meant.
    - "Show me the corrected you know line" got "Which script file contains the
      line you wish to correct, Sir?" (`N:953`). The error was in the history.
      Rule 3b told him to ask "which file" when something is missing.
    - "Yeah thank you" then counted as an answer to that question, and he asked
      for the file again. "Yeah ok thanks" was no acknowledgement at all.
  - **The fix.**
    - "I said", "I meant", "I told you to" and "I asked you to" may come before
      "fix the error". "He said", "I said don't" and "I said I will" may not.
    - The corrected line, asked for within two replies of a screen read, reads
      the screen again and asks it for that line of code. "You know" and the
      like are taken out of his words first.
    - No such line there: he says so in a fixed sentence and asks for it to be
      brought up. No model answers, so none can guess a line or want a file.
    - A line that is there goes to the model with a rule of its own: change as
      little as the error needs, never make a line up. `<module>` and `a < b`
      are no longer taken for HTML in what was read from a screen.
    - Rule 3b no longer names a file, and says what to do with a bare error.
    - Fillers may be chained before a thanks. A thanks passes a question
      ("Which file is it?") and never an offer ("Shall I send it?"). A question
      he does not recognise counts as an offer. A bare "ok" waits as before.
    - The typed and the phone door ask the same now. They had no such check, and
      the wider wording would have swallowed a yes there.
  - **Limit.** Whether a line of code is legible is the vision model's answer.
    No live model was asked.
  - **Proof.** `test_screen_answer_memory.py` 83/83, 49/83 on the code before;
    `test_fast_path_ack.py` 170/170, 139/169; `test_screen_error_intent.py`
    112/112, 107/112. Full suite: 204/204 harnesses, 8350 checks, 138 s, live
    logs byte-identical.
  - **Affected harnesses, all green:** absence_lock 108, agent_files 39,
    agent_schema 27, agent_tools 50, agent_wave1 20, agent_wave3 22,
    agent_wave6 24, android_tv_agent 6, boot_preflight 109,
    briefing_sources 44, briefing_truthfulness 48, calendar_target_threads 19,
    claims_guard 103, controllers 50, desk_fixes 93, dry_engine 50,
    face_gate 21, fact_governance 33, failure_detection 17, fast_path_ack 170,
    folder_listing 49, gate_row_43 29, intent_fallback 22, latency_paths 60,
    live_gate_session2 168, live_gate_session4 100, memory_source 26,
    model_ids 8, partner_contact 47, partner_log_privacy 3,
    partner_messaging 36, partner_send_gate 26, perception_proc 91,
    protected_paths 70, ram_budget 49, review_batch1 31,
    review_batch1_medium 114, review_batch2_medium 83, review_batch3 20,
    review_batch4 29, schedule_claims 67, screen_context 59,
    screen_error_intent 112, shell_safety 90, single_source 27,
    soft_lock_exit 31, speculative 63, stream_turn 53,
    turn_context_parallel 24, turn_latency_stages 45, url_precondition 70,
    user_memory_isolation 21, voice_lock 57.
  - **UNPROVED LIVE.** With an error in PowerShell: "I said fix the error", then
    "show me the corrected line", then "yeah ok thanks".
- **WP-4.8 live run 122215 (2026-12-26, 12:22 to 14:49, 22 turns).** The first
  run with the three fixes for run 011449 live (HEAD `0c2ed99`). The log is
  `jarvis-backend/logs/desk-20261226-122215.log`, cited as `N:` by `grep -n`
  line. Two and a half hours, one start, 0 restarts, 0 tracebacks, a clean
  shutdown (`N:7295-7312`). What Kaustav saw or heard is marked as his. WP-4.8
  stays open and `feat/cloud-gateway` is not ready to push: one blocker.
  - **PROVED PASS LIVE:**
    - **`2028a33` camera.** 0 lines `HUD feed owner started`, 0 reopen loops,
      3120 face checks (2457 of them him), gestures up to `N:7271`. The restart
      after 30 s without a frame was never needed, so it is not exercised.
  - **PASS, item by item:**
    - **D `f8f9047`.** 5 of 5 taskbar icons opened (Kaustav), 0 right-clicks
      nobody asked for.
    - **F `60ec7c8`.** 13 locks and 13 unlocks by face. 11 voice calls refused
      without a sound (`N:1839` to `N:6647`). Kaustav heard nothing. He did not
      see "Voice command refused." on the lock screen.
    - **E `2f43b8a`.** The palm stop cut him off and Kaustav saw INTERRUPTED
      (`N:2739`). He saw no " // " in SYSTEM_LOG.
    - **`0c2ed99`.** "Show me the corrected line" read the screen again and gave
      `print(10 / 1)` (`N:5201`, `N:5218`). "Yeah ok thanks" got "Very good,
      Sir." without a model for the answer (`N:3494`).
    - **`ab4b505`, in part.** A bare "jarvis" did not stop him (`N:2446`). Three
      real stops counted, `left_db` -0.8, -1.1 and -0.4 (`N:2567`, `N:2652`,
      `N:3179`). Two stops out of his own voice were ignored, -15.9 and -16.3
      (`N:637`, `N:3120`). Two long answers ran to their end.
  - **NOT PROVED:**
    - "I said" and "I told you to fix the error": the speech recogniser wrote
      other words every time (`N:3248`, `N:5097`, `N:6483`).
    - The corrected line of a typed command such as `python -c "1/0"`. The
      question to the vision model asks for code in an editor or a traceback
      (`N:3453`).
  - **PUSH BLOCKER: he cut himself off once (`ab4b505`).** "I notice you've
    stepped away" ended after 23 characters on a "jarvis stop" with `left_db`
    -5.3 (`N:6625`, `N:6628`). Kaustav was out of view and says he said nothing.
    By the JSONL times it came 1.9 s after his first sound. The report of the
    run said "about 1 s", which was wrong.
  - **SETTLE BEFORE THE PUSH: the right-click on purpose.** Kaustav saw a menu,
    the log has no right-click at all. Four long holds ended as "fingers came
    apart" (`N:5389`, `N:5392`, `N:5409`, `N:5429`).
  - **Speed against run 011449, median of all turns with a voice:**
    - first_audio 4542 ms (was 3462), first_sentence 2872 (2012), first_token
      2722 (1936), tts_net 1654 (1489), classify_intent 860 (787).
    - The log has 22 Groq rate limits. The worst answer took 80 s, on a slow
      backup model (`N:6468`).
  - **AFTER THE PUSH (none of these blocks it):**
    - False wakes: 13 of the 23 wakes while unlocked led to no request. Some
      were a cough, some were calls with nothing said after them.
    - A false stranger alarm: it was Kaustav (`N:4984`), after about 30 face
      scores under the limit.
    - The calendar contradicted itself: a film at 4:05 PM, then no appointments
      (`N:6211`, `N:6255`).
    - One sentence was spoken twice (`N:619-620`).
    - The weather key stands in the log in plain text (`N:3050`). Do not share
      this log. The fix is a commit of its own, below.
- **fix(barge): a stricter limit for the first 2.5 s of his voice.** The push
  blocker of run 122215: "I notice you've stepped away" ended on a "jarvis stop"
  nobody said, with -5.3 dB left (`N:6625`).
  - **What was wrong.** The limit of -8 dB came from simulated rooms, where his
    own hits left -9.2 dB at most. The real room left more. Both false whole
    stops on record came early, 1.3 s (run 011449) and 1.9 s after his first
    sound.
  - **The fix (D12).**
    - Until 2.5 s after his first sound -3.5 dB must be left, after that -8 as
      before. A new sentence of the same answer is not a new start.
    - 2.5 s and not 2: the false stop came at 1.93 s, so 2 s would have caught
      it by 70 ms.
    - "Jarvis, stop" said again 0.8 to 4 s later counts whatever is left. That
      now also holds when the first one was heard in two pieces.
    - Palm and HUD stops are not measured. No answer from the check still means
      that the stop counts. The log line has `limit_db`, `early`, `left_db`.
  - **Measured offline** (real recogniser, 36 of his real lines, Windows voices,
    five simulated rooms, one with automatic gain, one with noise suppression).
    - Early hits out of his own voice, at most -5.3 dB: 0 of 59 pass at -3.5,
      5 at -8.
    - Early real stops: 197 of 264 pass at the first try at -3.5, 260 at -8, 222
      at -4, 170 at -3. Soft ones 6 of 49, 47 at -8.
    - Old and new controller on the same mixes: 0 of 128 lines cut themselves
      off in both. Early real stops 126 of 254, 164 before. Said twice 75 of 96,
      81 before. Later stops 66 of 113 in both.
  - **Limits.**
    - One value out of the real room is little to set a limit by. Why it left
      -5.3 dB there is not known.
    - A real stop in his first 2.5 s more often has to be said twice.
  - **Proof.** `test_left_over.py`, 67/67, 53/67 on the code before.
  - **Affected harnesses, all green:** audio_hub 45, barge_in 109,
    capture_threshold 27, empty_capture 57, gesture_parked_pinch 126,
    hud_interrupted 37, latency_paths 60, orchestrator 59, proactive_return 29,
    self_cut 53, speaker_errors 5, speech_engine 124, stall_monitor 20,
    tts_awake_tone 35, tts_net_split 24, tts_prepad_overlap 21,
    tts_streaming 32, turn_latency_stages 45, voice_session 69, wake_kws 44,
    wake_tail_anchor 34.
  - **UNPROVED LIVE.** Leave the camera's view and stay silent: "I notice you've
    stepped away" ends by itself. Then "Jarvis, stop" about 2 s into an answer:
    he stops at the first or the second try. Read `early` and `left_db`.
- **fix(security): no API key in a printed URL or request error.** Run 122215,
  `N:3050`: the weather service timed out, and the key stood in the desk log.
  - **What was wrong.** `requests` puts the whole path of a failed request in
    the text of its error, `&appid=<the key>` included, and `sensors.py` printed
    that text. The check of the Gemini keys at start had the same gap: a key
    with a space in it is refused by `urllib`, and the error repeats it.
  - **The fix.** `modules/log_redact.py`: `redact(error, KEY)` masks the value
    of `appid`, `key`, `api_key`, `token` and the like wherever they stand, and
    the key itself in any other place. Host, path, status and all other
    parameters stay. Both places use it. A refused weather request now also
    logs its status code, it had only the message.
  - **Still to do by hand.**
    - Two logs on this machine hold the key: `desk-20261225-004205.log` and
      `desk-20261226-122215.log`, one line each. They are not in git and were
      not changed. If one was ever shared, the key has to be replaced.
    - The weather request goes over `http`, so the key crosses the network in
      the clear. Not changed here.
  - **Proof.** `test_log_redact.py`, 33/33, 12/33 on the code before. The error
    texts are real ones, from a closed port of this machine. All keys are made
    up.
  - **Affected harnesses, all green:** absence_gate 80, ambient_presence 62,
    boot_preflight 109, briefing_sources 44, briefing_truthfulness 48,
    clock_sanity 20, config_log 39, governor 28, log_encoding 11,
    nvidia_provider 51, partner_log_privacy 3, presence_grace 18,
    proactive_return 29, proactive_rules 134, ram_budget 49,
    return_greeting 22, runner_log_isolation 7, single_source 27,
    turn_context_parallel 24.
  - **UNPROVED LIVE.** The next weather fault: a `[SENSORS]` line with
    `appid=<redacted>`.
- **WP-4.8 desk gate PASSED, run 010607 (2026-12-27, 01:06 to 01:32, 2 turns).**
  Closed on Kaustav's word and the review of this run. `feat/cloud-gateway` is
  READY TO PUSH. The run was on `77959f0`. The log is
  `jarvis-backend/logs/desk-20261227-010607.log`, cited as `N:` by `grep -n`
  line. Steps 9 (TV on) and the Mousumi bridge were left out on purpose, see
  the list at the end.
  - **Stability: PASS.** One start, 0 restarts, 0 tracebacks, 0 lines
    `HUD feed owner started`, a clean shutdown (`N:1495-1511`), nobody listens
    on ports 8000 and 8009 after it.
  - **Check 1, the "stepped away" line (`245c3b3`, `2f43b8a`): PASS.** It played
    in full twice (`N:511`, `N:1480`), 0 self-cuts. Three words out of his own
    voice were ignored the first time (`N:517`, `N:520`, `N:523`). Kaustav
    checked SYSTEM_LOG by eye.
  - **Check 2, "Jarvis, stop" (`245c3b3`): PASS on the second try.**
    - `N:976`, 1.5 s after his first sound: "jarvis enough", `left_db` -8.4,
      early limit -3.5, refused. `N:984`, 3.6 s later: "jarvis stop", 0.0, limit
      -8, cut at `N:985`.
    - An earlier answer was cut by "jarvis stop" at -0.4 (`N:875`), 11 s in.
    - The new early limit has decided nothing live yet: -8.4 fails the old limit
      of -8 as well. No real stop inside the first 2.5 s has been accepted live.
  - **Check 3, the right-click on purpose (`f8f9047`): PASS, but hard to hit on
    the taskbar.** One there: held 1.52 s, gap 0.11, typical 0.13, release 0.60
    (`N:1398`). By place: 5 of 5 in the middle of the screen, 1 of 4 at the top
    edge, 1 of 6 at the taskbar. The other holds ended as "fingers came apart".
  - **Keys and logs (`77959f0`): PASS.** No key in the new desk log or JSONL.
    The 120 commits not yet pushed have no key-shaped string but the made-up one
    in `test_log_redact.py`, no `.env` and no log file. The weather key of
    `N:3050` in run 122215 is not in them. The masked line itself was not seen
    live: no weather request failed.
  - **AFTER THE PUSH (none of these blocks it):**
    - Right-click at the edges of the screen: the limit of 0.25 is too tight
      there.
    - A false stranger alarm again (`N:1335`), right after a face check that
      knew him (`N:1328`, 0.422).
    - Live checks still owed: Step 9 with the TV on (`fa57725`), the Mousumi
      bridge, "I said fix the error" (`0c2ed99`), a real stop in the first
      2.5 s of an answer.
    - The weather request goes over `http`. It should be `https`.
    - Keep `desk-20261225-004205.log` and `desk-20261226-122215.log` private,
      the weather key is in both.
    - A push redeploys the cloud gateway. Read `/health` after it.

**Baseline, 2026-12-19, after the `test_dry_engine` fix:** `155/155 harnesses
green | 6274 checks passed, 0 failed | 309.8s`, with no zero-check harness.
That is 7 checks more than the `700fef1` line, from `f450bde`, `5405fbd`,
`e3268a2` and this fix.

### Eight desk fixes after the barge-in entry — harnessed, UNPROVED LIVE (2026-11-15/16)

Backfilled 2026-12-19. These eight commits (`fd805ca` … `0d10b87`) landed after the
entry below and were never written up here, which broke this document's third
rule. **Every row is proven by harness only.** The five desk logs written after
them were audited read-only on 2026-12-19 (results below the table):
`desk-20261115-121735`, `desk-20261115-233746`, `desk-20261115-235710`,
`desk-20261116-000001`, `desk-20261116-215809` (all in `jarvis-backend/logs/`).

| Commit | What changed | Harness (checks, 2026-12-19 run) | Live |
|---|---|---|---|
| `fd805ca` | Seven faults read from `desk-20261115-031605.log`: hybrid is cloud by default with a local allowlist (`brain_mode.decide`); new `speech_sanitizer` keeps code, HTML and action JSON out of speech; new `code_writer` regenerates file content in its own call; barge-in stop is name + stop-word co-occurrence; new on-demand `camera_owner` for the HUD feed; app-launch focus polls up to 6 s; an explicit lock raises the new `soft_lock` overlay | new `test_camera_owner` (12), `test_code_writer` (39), `test_speech_sanitizer` (26), `test_voice_lock` (57); touched `test_barge_in`, `test_llm_failover`, `test_wake_kws` | UNPROVED LIVE. The 12:17 run used it and **found a regression it introduced** (camera, fixed in `92e26fe`) |
| `92e26fe` | `camera_owner.OPEN_LOCK` serialises every camera open, so the HUD feed and the face scan no longer both get "no device"; `BASE_CORE` states what the router actually is | `test_camera_owner` (21; +9 added 2026-12-19) | UNPROVED LIVE. **Harnessed 2026-12-19**: the 12:19 race replayed through the real `camera_owner.ensure` and the real `vision.scan_for_faces` opener on a fake one-open webcam (device opened once, never refused, scan still matches, HUD still gets frames); an opener holding `OPEN_LOCK` keeps the owner from opening; a frame is on the bus before the lock is let go; an AST check that every open in both functions sits inside `OPEN_LOCK`; a bus-reading scan keeps the owner alive. With `OPEN_LOCK` swapped in memory for a lock that never blocks, 5 of those checks fail in 3 of 3 rounds, reproducing the original symptom (`refusals=1`, HUD feed `False`); with the `with` stripped from the source, the AST check fails for both files. The `BASE_CORE` half of this commit has no harness |
| `a866d91` | A bare "hey jarvis" within 1.2 s of speech start no longer stops "Yes, sir?" | `test_barge_in` | UNPROVED LIVE. Superseded by `49b8ce7` |
| `49b8ce7` | No spoken stop is accepted in the first 1.2 s of an utterance, and nothing heard there is kept for pairing | `test_barge_in` (93) | UNPROVED LIVE |
| `c6d47d1` | "Update that file" with a bare name returns to the path this session wrote, not the first workspace root that has one | `test_code_writer` | UNPROVED LIVE |
| `84fd18b` | Any wording of "unlock the desk" is the `unlock_desk` action with no model asked; across results a stop needs the name first; new `spoken_path` (not wired in at this commit) | `test_barge_in`, `test_voice_lock` | UNPROVED LIVE |
| `56fe4d0` | Lock overlay polls `GetAsyncKeyState`, so Ctrl+Alt+Shift+U or a 1.5 s Esc works with another window focused; dictated file names reach files; `code_writer` takes reference documents as specs; new `look` action (one camera frame, described by the vision cascade). **`governance.json`: `"look": "AUTO"`** — a camera frame is taken with no CONFIRM | new `test_desk_fixes` | UNPROVED LIVE |
| `0d10b87` | Gestures inert until login completes (or "gestures on"); open-palm stop only while he is speaking; reticle smoothing and pinch hysteresis; vision cascade Groq first; Groq vision `qwen/qwen3.6-27b` → `qwen/qwen3.8-27b`; OpenRouter `:free` and NVIDIA ids swapped to ones that answered. Touches `cloud_gateway.py` and `render.yaml` | `test_desk_fixes` (64), `test_gesture_engine` (91), `test_boot_preflight` (104) | UNPROVED LIVE |

**Owed live, with him at the desk:** the one-shot look; the panic chord with
another window focused; gestures staying inert until login; "unlock" by voice;
the wake-tail barge-in; "update that file" returning to the right path; qwen3.8
vision on the desk camera.

**Log audit, 2026-12-19 (read-only; line numbers are each log's own).** Which
commit each run was on is read from the commit times, not from the log.

| Log | Code | What it shows |
|---|---|---|
| `121735` (12:17–13:06) | `fd805ca` | camera "no device" race `:1094`; `code_writer` `:1549`; "update that file" rewrote `F:\work\nike_shoes.html` `:1689`; soft lock `:1819`; "unlock the screen" refused 3× `:1866/:1910/:1979` |
| `233746` (23:37) | `56fe4d0` | mic bound to "Line in (Blue)" `:34`, so no voice turn at all; gesture daemon started `:27` |
| `235710` (23:57) | `56fe4d0` | "Line in (Blue)" again `:33`; "input lost, no audio frames" `:142` |
| `000001` (00:00) | `56fe4d0` | mic "Mic in (Pink)" `:33`; login MATCH `:90`; "I can see the live image" `:222` with no frame; "what am I holding" ×4 `:238-358`, no `look`; voice unlock `:405-409`; SOP asked for by name, model asked him to paste it `:434/:480` |
| `215809` (21:58) | `0d10b87` | preflight vision `qwen3.6` DEAD `:44`, 10 other ids alive; login MATCH `:298`; "Yes, sir?" survived a stop word `:393-396`; RAM 95–96 %, `ollama app.exe` heaviest `:382/:422` |

- `fd805ca`: soft lock, `code_writer` and the HUD owner PASS
  (`121735:1819/:1549/:1359`); the camera race FAIL (`:1094`), fixed by `92e26fe`.
- `84fd18b`: **PROVED PASS**, voice unlock with no model call (`000001:405-409`).
- `56fe4d0`: **PROVED FAIL** twice: one-shot look (`000001:222`, `:238-358`) and
  reference documents (`000001:434/:480`). Both already fixed by `0d10b87`
  (`fast_path.look_intent`, `code_writer.reference_block`), which landed after
  that run. Panic chord: no evidence.
- `0d10b87`: OpenRouter/NVIDIA swap **PROVED PASS** (`215809` preflight); Groq
  vision id **PROVED FAIL** at `215809:44`, the preflight half fixed above.
- `92e26fe`, `a866d91`, `49b8ce7`, `c6d47d1`: no evidence either way.
- Not from these commits: Google `invalid_grant` in all five logs (Gmail,
  Calendar and Fit dark; re-auth, then **Publish app**); the mic device changed
  between runs (pin it); RAM is the limit with Ollama up.

**Baseline, 2026-12-19, after `fa6d78a`:** `155/155 harnesses green | 6208
checks passed, 0 failed | 292.1s`, with no zero-check harness. The runner
printed a "discovered since the last written list" note for 48 harnesses; all
ran.

**Baseline, 2026-12-19, after `700fef1`:** `155/155 harnesses green | 6267
checks passed, 0 failed | 338.0s`. That is 59 checks more than the line above,
from `2308c0f`, `09c5630` and `700fef1`. No harness reported zero checks.

**Earlier baseline, 2026-12-19:** `154/155 harnesses green | 6089 checks passed, 1 failed
| 457.9s`. The failure is `test_fact_governance.py`, at
`test_a_refused_record_is_kept_as_ciphertext_not_plaintext`: `'4417' was
dead-lettered in the clear`. **CLOSED 2026-12-19: a collision, not a leak.**
Replaying the test body 300 times twice caught `4417` only inside the record id,
a uuid4 hex string (`"id": "76a365644b344177af87516458e0a4cb"`, in both the
quarantine JSON and `ledger.drained.id`), about one run in 150–300. No other
secret was ever found. The secret is now `Q4417!Z`, which cannot occur in hex or
an ISO timestamp; every assertion is unchanged. After the fix: 300 replays, 0
hits; `test_fact_governance` 33/33; `test_protected_paths` 70/70;
`test_review_batch1` 31/31; `test_review_batch4` 29/29; `test_tracker_html`
62/62. The `invalid escape sequence '\w'` SyntaxWarning was
`modules/protected_paths.py:29` (`F:\work` in the docstring), now escaped; a
compile of every `.py` under `jarvis-backend` with SyntaxWarning as an error
passes. **The full suite was not re-run after this fix; deferred.**

**A push redeploys the cloud gateway.** `0d10b87` changed `cloud_gateway.py` and
`render.yaml` (the vision model id), and Render builds on `rootDir:
jarvis-backend`. Read `/health` after it.

### Barge-in was hearing his own voice — a spoken stop must now name him (2026-11-15)

**The desk's audio, as he described it:** output is an external **FINGERS
Bluetooth speaker** (Windows lists it as `Headphones (2- FINGERS StereoCu…)` —
it is not a headset), input is a wired **Frontech headset** microphone. So his
voice leaves a loudspeaker and goes straight back into an open mic. That answers
the open question in the section below: nobody said "stop" 9.6 s into the
briefing, nor "enough" inside "Yes, sir?". The keyword spotter matched them out
of JARVIS's own speech.

- **`modules/barge_in.py`, decision D4:** while he is speaking, a spoken stop
  interrupts only if it names him — `jarvis stop`, `jarvis cancel`,
  `jarvis enough`, `jarvis quiet`, `hey jarvis`. A bare `stop` / `enough` /
  `cancel` / `quiet` / `silence` is ignored and counted. This used to hinge on
  `jarvis_aec` being on, which was read as proof that echo was being cancelled.
  It was on, and it was not. The open-palm gesture and the HUD stop are
  unchanged and instant.
- The stop grammar (`jarvis_kws_stop`) gained the addressed phrases and **kept
  the bare words** — a five-phrase grammar forces every sound onto one of five
  phrases, so they stay as somewhere for a near-miss to land.
- **`speaker.py` pre-pad:** after 2 s of silence, 150 ms of a 30 Hz tone at about
  −58 dBFS plays before the first word, so a Bluetooth speaker that has powered
  its amplifier down does not swallow it. `JARVIS_TTS_PREPAD_MS=0` turns it off.
  It costs 150 ms on the first sentence after an idle gap, nothing otherwise.
- `.env`: **`JARVIS_CLOUD_ORDER=groq,gemini,openrouter,nvidia`** (his call),
  while Gemini answers 503. Resolved chain confirmed: groq first.

`test_barge_in.py` 61/61; 35 harnesses touching the changed modules pass;
`tools/audio_check.py` PASS on the FINGERS speaker at 80 % volume.

**Not verified, and it matters:**
- **Whether "jarvis stop" is actually heard over his own voice has not been
  tried.** The rule that rejects false stops is tested; the phrase that is
  supposed to get through, spoken by him at a talking speaker, is not. If it
  does not, the gesture and the HUD stop are the only interrupts.
- Whether the pre-pad saves the first word: only an ear at the desk can tell,
  and a 30 Hz tone may be below what that speaker reproduces at all.
- The transcript-level stop in `main.py` (`_barge_words`) still accepts a bare
  "stop" from the STT path while he speaks. It did not fire in either log, so it
  was left alone.
- The briefing's wait with Groq first is expected to be about a second; it has
  not been timed since the change.

### His first live desk run: silent, no HUD, "Booting" for a minute — what the log said (2026-11-15)

Run `desk-20261115-022232.log`. Five complaints; the log gave one cause each.

| He saw | The log / code said | Fix |
|---|---|---|
| **Zero speech, every turn** | 34 × `[SPEAKER WARNING] TTS synthesis failed ... 403 ... speech.platform.bing.com`, then `Segment skipped (unsynthesisable)`. `edge-tts` 7.2.8 was refused by Microsoft. Not pygame, not the mixer, not a silent `except`. | `edge-tts` 7.3.1 (pinned). **And a voice that cannot go silent:** when the cloud voice fails the sentence is spoken by Windows SAPI, with one loud line naming the cause. |
| **"Wake up" did nothing** | It worked. `[KWS] wake phrase="wake up"` → `[VISION] MATCH: KAUSTAV` → greeting and briefing written. All of it unspoken, and drawn on a window that did not exist. | Same two fixes as the rows above and below. |
| **No full HUD, ever** | `electron/main.js` created the notch and the sidecar and nothing else. The full HUD was only a browser route. | A real HUD window, opened at start, maximised. Notch has an expand button; a login (`booting`/`waking`/`auth_face_scanning`) brings the HUD forward. |
| **Notch stuck on "Booting" 1–2 min** | `status: booting` is sent on ACCESS GRANTED and holds while the briefing is written. That call waited out **four `DeadlineExceeded` in a row**, one per Gemini key. Nothing to do with the backend starting. | A timeout no longer rotates keys (one wait, not four). The label is now `PREPARING BRIEFING…`. The notch reads the current state from `sys.hello`. |
| **Flat sound effects** | Five April WAVs: bare tones, 0.5–4.4 s long, two clipping at full scale. The KWS wake path played no chime at all. | `tools/gen_sfx.py`: eight layered sounds, 0.26–2.6 s, peaks −6 to −12 dBFS. Wake chimes on the KWS path; `boot` plays on ACCESS GRANTED. |

**Voice:** `en-GB-RyanNeural`, default register pitch `-2Hz`, rate `+4%`.
**DevTools are opt-in** (`JARVIS_DEVTOOLS=1`); they used to open two 800×600
windows over everything on every dev start.

**Measured on the real output device** (`tools/audio_check.py` reads the Windows
peak meter of the default output while the real `speaker` and `sfx_manager`
play; device `Headphones (2- FINGERS StereoCu…)`, master 50 %, idle peak 0.0000):

| Check | Peak | Audible |
|---|---|---|
| `speaker.speak_text("Systems online, Sir.")` | 0.54 | 1.4 s |
| `speaker.speak_stream(...)` | 0.64 | 2.5 s |
| Offline voice, cloud voice forced to fail | 0.94 | 3.1 s |
| All eight SFX | 0.25 – 0.50 | each |

**Then the whole thing, live, `-Dev`:** three windows on screen — HUD
1936×1048 maximised, notch, sidecar. He said "wake up" himself during the run:
face matched, greeting and briefing **spoken** (`speech.start` →
`speech.sentence` ×3 on `/ws`, speaker meter audible 7.9 s of 80 s, zero
`SPEAKER WARNING`). "stop" and "enough" interrupted him; "hey jarvis" got
"Yes, sir?".

**Still wrong, not fixed:**
- **Gemini is overloaded right now**: `503 This model is currently experiencing
  high demand` on `gemini-flash-latest`, even for a one-word prompt. It is the
  first cloud leg, so the briefing still waited **35 s** on it before Groq
  answered, and it will again every time the 180 s breaker closes. Until Google
  recovers: `JARVIS_CLOUD_ORDER=groq,gemini,openrouter,nvidia` in `.env`. His
  call — Gemini-first was his decision.
- **"stop" and "enough" may have been his own voice coming back through the
  speaker.** The briefing was cut 9.6 s in by a single-word `stop`. I cannot
  tell from the log whether he said it. If he did not, barge-in is firing on
  JARVIS's own speech.
- **The meter cannot hear the room.** It proves samples reached the default
  output device, not that an amplifier is on.
- The default output device is a **headphone** endpoint. If he expects the
  desk speakers, Windows is not pointed at them.
- The HUD window's layout, the face overlay on it, and the notch button were
  never looked at by a person. Window presence and size were read from Win32.
- Google token is still dead (`invalid_grant`); the briefing now says so aloud.
- The scan-fails-in-a-dim-room path was not exercised: his face matched.

### The launcher shut JARVIS down seconds after booting it — fixed, run live (2026-11-15)

His first `.\start_jarvis.ps1 -Dev -WithOllama` printed "JARVIS is running" and
"Shutting down..." back to back. Two defects, one on top of the other:

- **Electron was never a dependency.** `49e64a5` (2026-08-16) added the
  `electron:*` scripts to `package.json` without `electron` or `electron-builder`,
  so `npm run electron:dev` died with `'electron' is not recognized`. Both are now
  devDependencies (`electron` 36.9.5 — the version the existing packaged HUD was
  built with).
- **The launcher waited on the `cmd /c npm ...` wrapper**, read its exit as "the
  HUD was closed", and took the system down. It now starts
  `node_modules\electron\dist\electron.exe` itself and waits on that process.

Also changed in `start_jarvis.ps1`: Vite is waited for, not slept on; HUD stderr
goes to `logs\hud-<stamp>.err.log` and is printed if the HUD exits in under 5 s;
a missing or crashed Electron opens the HUD in the browser and waits for Ctrl+C
instead of shutting down; shutdown stops the helpers by name ("Stopping Vite dev
server."), then asks the watchdog and reports "Watchdog exited cleanly."; an
Ollama that this run started is stopped on exit.

**"Process 20024 still alive; stopping its tree" was Vite, not the watchdog.**
That run's log shows the watchdog down 1 s after it was asked. The old message
named no process, so it read as a watchdog failure.

**Run live:** `-Dev` booted, Electron stayed up (main + 4 windows, title
`J.A.R.V.I.S`) for 45 s with `/health` 200; closing it gave `HUD closed` →
`Stopping Vite dev server` → `Watchdog exited cleanly` → offline in 2 s, nothing
left behind. **Not run:** the under-5-s crash path, the browser fallback, the
production (built HUD) path, and Ctrl+C from a real console.

**Three things found on the way, none fixed:**
- **`npm install` does not finish installing Electron on Node 24.** Its unzip
  step dies silently after the first file and leaves `dist\` holding only
  `locales`. Done by hand here: `tar -xf` the cached
  `%LOCALAPPDATA%\electron\Cache\...\electron-v36.9.5-win32-x64.zip` into
  `node_modules\electron\dist`, then write `electron.exe` into
  `node_modules\electron\path.txt`. A fresh `npm install` will need that again.
- **The packaged HUD in `release\win-unpacked` is from 2026-06-28** — older than
  `49e64a5`, which changed how the packaged HUD loads. Plain
  `.\start_jarvis.ps1` (no `-Dev`) launches that stale build. Rebuild with
  `npm run electron:dir` before trusting the production path.
- **Shutdown prints `[MEMORY] No session digest for KAUSTAV` 611 times in one
  second.** Harmless to the exit, but it is a loop that should run once.

### Local-first hybrid brain on the RX 7600 — measured, not yet run through the real brain (2026-11-15)

**This box is not CPU-only.** Ollama 0.33.1 runs every installed model at
`100% GPU` on the RX 7600 (8 GB). Older notes that say "17 GB CPU-only" are
wrong about the GPU. 33 harnesses that touch the changed modules pass; the full
suite was **not** re-run. **No real spoken or typed turn has gone through
`brain.py` in hybrid mode yet** — the live check below used brain-sized prompts
against the router, with the cloud legs stubbed so nothing was billed.

**Nothing starts Ollama at logon any more.** Removed: the Startup shortcut
`Ollama.lnk` (it launched the tray app, `ollama app.exe`) and the scheduled task
`JARVIS ensure ollama` (a logon PowerShell — the console flash). Ollama runs only
with `start_jarvis.ps1 -WithOllama` / `watchdog.py --with-ollama` /
`JARVIS_ENSURE_OLLAMA=1`, headless (`ollama serve`, hidden window,
`CREATE_NO_WINDOW`). An Ollama update may put the Startup shortcut back.

**VRAM limits** — User environment variables, and the same six in
`tools/ensure_ollama.ps1` and `watchdog.OLLAMA_ENV` (a harness fails if they
drift): `OLLAMA_KEEP_ALIVE=2m`, `OLLAMA_MAX_LOADED_MODELS=1`,
`OLLAMA_NUM_PARALLEL=1`, `OLLAMA_CONTEXT_LENGTH=4096`, `OLLAMA_FLASH_ATTENTION=1`,
`OLLAMA_KV_CACHE_TYPE=q8_0`.

| Installed model (all 4-bit) | VRAM @4096 | VRAM @8192 | tok/s | one-action JSON turn | cold load |
|---|---|---|---|---|---|
| **`llama3.2:3b`** — configured | 2.3 GB | 2.7 GB | 85 | 0.3 s | 16–22 s |
| `llama3:8b` | 4.8 GB | 5.2 GB | 51 | 0.55 s | 28–33 s |
| `qwen2.5-coder:latest` | 4.6 GB | — | 47 | 1.1 s | 24 s |
| `llava:latest` (vision) | not measured | | | | |

All three text models gave the right action on 4/4 one-step commands. The 3B is
chosen because the 8B's cold load is longer than `JARVIS_LOCAL_TIMEOUT` (30 s):
its first turn after every idle unload would trip the local breaker. No pull needed.

**`JARVIS_BRAIN_MODE` = `cloud` | `hybrid` | `local`** (`modules/brain_mode.py`,
`modules/config.py`; `.env` now says `hybrid`). It supersedes `JARVIS_LLM_MODE`.
- Tier 0 `fast_path.py`: unchanged, no model.
- Tier 1 local: a light turn, **only** while the model is loaded and the prompt fits.
- Tier 2 cloud cascade: code/debugging, screen or error analysis, research, long
  reasoning, `complexity="heavy"`, a prompt that does not fit, Ollama down or cold.
- `local`: Ollama only; nothing is sent to a cloud, and a turn fails if it cannot answer.

**Three things that decide how local it really is — read these:**
- **The brain prompt does not fit 4096.** Logged payloads are 13–24k chars
  (~3.7–6.6k tokens). Ollama does not refuse an oversized prompt, it drops the
  START — the persona and the action catalogue. So the router sends a prompt
  that does not fit to the cloud, and at 4096 that is every main brain turn.
  `.env` therefore sets **`JARVIS_LOCAL_NUM_CTX=8192`** for JARVIS's own requests
  (2.7 GB, 100% GPU, measured); the server default stays 4096 as asked. **His to
  overturn:** set it to 4096 and hybrid becomes cloud for everything but the
  small helper prompts.
- **`OLLAMA_KEEP_ALIVE=2m` means a 16–22 s reload after two idle minutes.** The
  router does not make him wait for it: that turn goes to the cloud and the model
  is loaded in the background, so the next one is local. Cost: one cloud call per
  idle gap. `JARVIS_LOCAL_COLD_WAIT=1` waits instead.
- **`localhost` cost 2.04 s per request** on this machine (IPv6 first, Ollama
  listens on IPv4); `127.0.0.1` is 2 ms. Every Ollama URL default is now
  `127.0.0.1` — router, local vision, RAM budget, boot preflight.

**Live, router level** (real Ollama, 17.7k-char prompt): cold turn → cloud + warm-up,
model warm 16 s later; then 2.5 s, 0.32 s, 0.41 s local with correct JSON; a
"debug this traceback" turn → cloud.

**Not done, not hidden:**
- The agent tool loop (`universal_tool_call`) is still cloud-only, by the standing
  decision recorded in `llm_router.py`. One-step actions go local through the
  brain's JSON path, not through it.
- **Benglish.** Gemini was made primary on 2026-08-15 because it handles romanised
  Bengali better than a small llama. Hybrid now gives light turns to a 3B model and
  nothing detects the language. Unmeasured; likely worse. `JARVIS_BRAIN_MODE=cloud`
  restores the old behaviour.
- The tier keywords are a first guess with no live traffic behind them.
- Local vision still needs Ollama running; llava and the text model swap in VRAM
  (`MAX_LOADED_MODELS=1`), so a vision turn evicts the text model.

### WP-4.8 automated pre-gate — the first live boot, and the half that needs no hands (2026-11-15)

The backend was booted live for the first time since Phase 1 (watchdog, no HUD,
no Ollama) at `57a16a1` and probed from outside. **These are measurements, not
targets.** The four physical checks are still owed and nothing below stands in
for them. The full suite was **not** re-run in this pass; the five harnesses the
changes touch were (`test_watchdog_policy`, `test_launcher`, `test_boot_preflight`,
`test_lockdown_exits`, `test_tracker_html`).

| Check | Limit | Measured | Verdict |
|---|---|---|---|
| Boot to `/health` 200 | 90 s (launcher) | **37 s** | ok |
| Daemons `running` | all | **11/11**, 0 restarts | pass |
| `loop_lag_ms` (15 samples, 1 s apart) | < 50 | max **1.44**, median **0.97** | pass |
| RSS | — | 302 MB at first answer, **311 MB** settled | recorded |
| Bus | — | `dropped` 0, `handler_errors` 0 | recorded |
| `/ws` first frame | `sys.hello` | `sys.hello`, 32 ms after connect | pass |
| `hud.command` ping round-trip (60 pings) | < 20 ms | median **0.45 ms**, p95 0.69, max 0.96 | pass |
| `screen.context` after a real focus change (6 flips) | < 2000 ms | **242 – 994 ms**; exe and title correct | pass |
| `hud.command` stop | clean | reached the bus, socket alive, ping answered after | **idle only** |

- **Stop was measured while he was silent.** Nothing can make him speak without
  the microphone, so stop-to-silence latency is unmeasured and stays with the
  physical barge-in check. `wp48_pregate.py` times it if he happens to be speaking.
- The ~1 s on five of six focus flips is the daemon's idle tick, not a stall.
- Re-run either probe against a live backend:
  `venv\Scripts\python.exe tools\wp48_pregate.py` (all four; `--no-focus` skips
  the one that takes keyboard focus) and `tools\sc_latency.py`. Both live in
  `jarvis-backend/tools/`; neither prints a window title.

**Changed in this pass:**
- **Ollama is opt-in.** `start_jarvis.ps1 -WithOllama`, `watchdog.py --with-ollama`
  or `JARVIS_ENSURE_OLLAMA=1`. The default starts nothing: on this 16 GB box an
  unconditional Ollama cost gigabytes while reasoning runs on cloud models. This
  supersedes "`tools/ensure_ollama.ps1` runs before every spawn" in the Phase 4
  section below. **The cost:** without it the boot preflight reports Ollama
  `NOT RUNNING`, and local llava vision and the local reasoning fallback do not work.
- **The soft lock has a panic chord: Ctrl+Alt+Shift+U** closes the overlay at
  once, with no code and no camera, and is printed on the lock screen. The lock is
  a deterrent, not security, so a fixed chord gives nothing away.
  `test_lockdown_exits.py`. Not pressed on a real overlay yet.
- `.env` (not in git): `WATCHDOG_TOKEN` was present but **empty**, so every boot
  minted a session token and printed it into the desk log; it now holds a stable
  random value. `JARVIS_AUTO_LOCK=0` was already set.

**Found by booting, not fixed:**
- **The Google token is dead**: `[GOOGLE AUTH] Token refresh failed: invalid_grant`
  three times at boot. Gmail and Calendar will fail until re-auth — see "Google
  auth — read this before touching it" below.

**Still owed, with him at the desk** (`.\start_jarvis.ps1 -Dev`): face login;
voice wake from 3 m and barge-in over the speaker; the open-palm stop; the HUD
reticle pinch.

### MCU sprint, Phase 4 pre-flight polish — before the first `start_jarvis.ps1` (2026-11-14)

**150/150 harnesses, 5707 checks, 0 failed**; the frontend builds. Committed
locally, **not pushed**, nothing run live. This pass supersedes four items in the
Phase 3 and Phase 4 lists below (the lazy-DeepFace decision, the task-done gap,
the `ScheduleDaemon` gap, the unconfirmed stimulus-to-HUD path) and the 30 s
alert threshold.

- **The login scan is on ONNX.** `vision.scan_for_faces` matches with `face_gate`
  (YuNet + SFace); `vision.py` has no DeepFace reference and writes no temp file.
  Stricter than before: the same name on **two consecutive** recognition passes
  (DeepFace accepted on one), largest face only, score never below 0.363, any
  fault refuses. `test_login_scan.py`, `test_vision_lazy.py`.
  - On disk: `models/owner_embeddings.npz` (12 embeddings, KAUSTAV) and both ONNX
    models. `models/identities/` does not exist; `known_faces/` holds only
    `kaustav.jpg`. **MOUSUMI has no enrolment** and cannot log in by face — as
    before. `venv\Scripts\python.exe enroll_face.py --name MOUSUMI` adds her.
  - There is no liveness check: a photo of him would pass, as it would have with
    DeepFace.
  - DeepFace and TensorFlow are still in `requirements.txt`;
    `modules/emotion_detector.py` still imports DeepFace lazily.
- **Task-done has a source.** `modules/worker_loop.py` publishes one `TOOL_RESULT
  {kind: "task_done"}` per finished task; with a bus the Orchestrator owns the
  desk line and the worker does not speak it twice. The stimulus has a 60 s ttl:
  a completion that lands during a long conversation shows on the HUD but may
  never be spoken, and the task is still marked reported.
- **Calendar reminders go through `STIMULUS`** (TASK priority, 120 s ttl, one per
  event id). The boot Morning Briefing is unchanged.
- **Stimulus → HUD traced and fixed.** A shown stimulus used to produce two toasts
  (the `brain.stimulus` frame and the re-emitted `sys.alert` shared no id); the
  re-emit now carries the stimulus id and the reducer de-dups in both orders.
  Still true: a stimulus with a HUD payload toasts when published, even if the
  Orchestrator then drops or defers the spoken line.
- **CPU/RAM alert:** ≥ 95 % sustained **60 s**. CPU does not count while the voice
  state is `THINKING` or `EXECUTING`, and needs a full 60 s outside them. RAM is
  never suppressed.

**Still owed live, added by this pass:** a KAUSTAV face scan returns `KAUSTAV` in
the desk's real lighting, on the first wake after boot, without the old 5 s stall;
a stranger is refused; a queued task's completion is spoken once.

### MCU sprint, Phase 4 — code complete through WP-4.7; WP-4.8 (the live gate) is next (2026-11-14)

`JARVIS_BLUEPRINT.md` Phase 4 (Proactive Autonomy & Living HUD), WP-4.1 … WP-4.7,
is on disk: **149/149 harnesses, 5616 checks, 0 failed** (was 146/5395); the
frontend builds. Committed locally, **not pushed**. **Nothing in this phase has
been run: not the launcher, not the watchdog loop, not the HUD in a browser.**
WP-4.8 — the ten-step MCU script on the real hardware — is not started; it needs
him at the desk.

| WP | What | Harness |
|---|---|---|
| 4.1 | `ProactiveAgent` + Overwatch publish `STIMULUS`; the Orchestrator decides. Greeting on owner arrival, HUD wake while `OFFLINE`, CPU/RAM alert, task-done | `test_proactive_rules.py` |
| 4.2 | `jarvis-frontend/src/hudStore.js`; fake idle chatter removed; three dead files deleted | `test_hud_source_states.py` |
| 4.3 | `Visualizer` on `speech.level` / `voice.level` (no browser microphone); `TelemetryGauges`, `ToolActivity` | `test_hud_source_states.py` |
| 4.4 | `AlertToasts`; `CameraFeedWidget` draws from `vision.detections`, no polling; `GestureChip` pulses | `test_hud_source_states.py` |
| 4.5 | `/health` adds `voice_state`, `bus`, `commit`, `rss_mb`; watchdog probes it every 5 s after 30 s and restarts on 3 failures or sustained loop lag; `--with-hud` | `test_watchdog_policy.py` |
| 4.6 | `start_jarvis.ps1` / `.bat`; Electron shows a "core offline" splash until `/health` answers | `test_launcher.py` |
| 4.7 | `tools/measure_latency.py`, `tools/soak_probe.py`; `voice.latency` and `speech.interrupted` now reach the JSONL log | `test_latency_soak.py` |

**Decisions taken in this phase that are his to overturn:**
- **Watchdog lag restart needs two consecutive probes over 2000 ms**, not one. One
  reading is a spike (a model load, the first face scan's import); killing the
  server mid-login is worse than the stall.
- "Critical" for the CPU/RAM alert is ≥ 95 % for 30 s — a guess, since nothing
  sets a CRITICAL status in telemetry. On this CPU-only box a local model run may
  reach it routinely. The phone push has the same 600 s cooldown as the spoken line.
- The Orchestrator SHOWS rather than speaks TASK and PROACTIVE lines while
  `OFFLINE`, `AUTH` or `BOOTING`.
- Latency targets in `measure_latency.py` are cumulative from the endpoint
  (wake 300, stt 400, first token 900, first sentence 900, first audio 1250 ms),
  judged at p95. §2.5 gives per-stage budgets only.
- Electron in dev opens without waiting for the backend, as before.

**Known gaps, not hidden:**
- **`npm run lint` does not pass**: 48 problems (41 errors, 7 warnings), all
  older than this phase (49 before it). Every file this phase created is clean.
- The task-done rule has no source: `worker_loop.py` publishes nothing to the bus.
- Still on `speak_callback`: the morning-briefing `RoutineEngine` and the calendar
  `ScheduleDaemon`.
- The HUD's main `status` is still driven by the legacy frame handler; the store's
  voice state feeds one data attribute.
- Whether `brain.stimulus` reaches the HUD over the socket is unconfirmed
  (`sys.alert` does).
- The watchdog's main-loop wiring and `--with-hud` are covered by no harness; only
  the decision logic is. `--with-hud` runs `npm run electron:dev`, a guess.
- The camera widget's EMOTION stat is gone.
- Overlay placement (gauges bottom-left, tool cards top-right, toasts) was never
  seen in a browser.

**WP-4.8 — CLOSED 2026-12-27, run 010607 above.** As written in November: owed,
with him at the desk, the ten-step script in
`JARVIS_BLUEPRINT.md` §5 (WP-4.8), then every "still owed" list below it in this
section. Measured numbers go here, not targets; a flag whose check fails stays off.

### MCU sprint, Phase 3 — code complete, hardware owed (2026-11-14)

`JARVIS_BLUEPRINT.md` Phase 3 (The Eyes & The Hands), WP-3.1 … WP-3.6, plus the
Phase 2 latency stamp (PIN D), is on disk with a harness per package:
**146/146 harnesses, 5395 checks, 0 failed** (was 140/5036); `npm run build`
passes. Committed locally, **not pushed**. Code and harness only — **nothing in
this phase has been run on the camera, the TV or a HUD.**

| WP | What | Harness |
|---|---|---|
| 3.1 | `modules/shm_frame.py` — seqlock frame segment; `frame_bus.attach_reader`. A restarted writer continues the sequence, so a reader that outlived it still sees new frames | `test_shm_frame.py` |
| 3.2 | `perception_worker.py` + `PerceptionProxy` — gestures/presence in a child process behind `jarvis_perception_proc` (**default off**). One P1 dispatcher for every side effect. Three crashes → falls back to the in-thread daemon + one `SYS_ALERT`. Voice toggles and the soft-lock exit reach the child | `test_perception_proc.py` |
| 3.3 | Command gestures (palm-stop, swipes, dismiss, summon), `GESTURE_CURSOR` ≤ 30 Hz, `target="hud"`; `GestureCursor.jsx` | `test_gesture_engine.py` |
| 3.4 | `ambient_vision.py` is a `SensorDaemon` on ONNX `face_gate.identify`; named gallery `models/identities/<NAME>.npz`; `enroll_face.py --name`. DeepFace, temp files and the emotion model are gone from that file | `test_ambient_presence.py`, `test_face_gate.py`, `test_enroll_face.py` |
| 3.5 | `modules/screen_context.py` — foreground window + one in-memory JPEG while he is talking; `ACTIVE WINDOW:` prompt line; wired in lifespan | `test_screen_context.py` |
| 3.6 | `modules/controllers.py` (`EngineController`, nothing calls it yet); TV address from `jarvis_tv_ip` then mDNS, honest failure otherwise | `test_controllers.py` |
| PIN D | `VOICE_LATENCY.first_audio_ms`, stamped when the first clip starts playing | `test_speech_engine.py`, `test_stream_turn.py` |

**Decisions taken in this phase that are his to overturn:**
- **`vision.py` DeepFace is lazy again.** It was lazy once, measured 2026-07-26 and
  reverted with "do not re-try this": every wake scans, so the RAM is saved only
  until the first wake, and the 5.35 s import lands on that first face scan. Done
  on his instruction; the comment in `vision.py` keeps the history. What actually
  removes TensorFlow is moving `scan_for_faces` onto `face_gate` — a change to the
  login match that needs his sign-off.
- A private window hides its exe name and pid as well as its title.
- TV power commands are never `verified`: the key is a toggle, so an "on" readback
  says nothing about which way it went.
- `first_audio_ms` is measured from the moment `listen_to_mic` returns, so it does
  not include transcription time.
- Swipe / dismiss / summon fire only while NOT engaged (engaged, a fist is a grab);
  palm-stop works in both states.

**Known gaps, not hidden:**
- The window title goes into the LLM prompt on every turn unless it matches
  `jarvis_screen_exclude`.
- `dominant_emotion` is always `"neutral"` now.
- Nothing on the HUD consumes `jarvis:gesture-swipe` / `jarvis:gesture-summon` yet.
- In process mode the child decides `target="hud"` from the settings flag only.
- DeepFace and TensorFlow are still in `requirements.txt`.

**Still owed — live, at the desk (none run):**
1. `JARVIS_PERCEPTION_PROC=1`: hands track at camera rate with `/health.loop_lag_ms` p99 ≤ 50; `taskkill` the child → restored ≤ 10 s; GUI automation still suspends gestures; **a soft-locked desk unlocks by voice**.
2. Open palm while he speaks → silence and HUD `INTERRUPTED` < 100 ms after the hold; pointing hand moves the HUD reticle; pinch over a close button closes it.
3. Walk out and back in → exactly one `left` and one `arrived`, no intruder alert for the owner.
4. Terminal with a traceback in focus, "Jarvis, fix this error" → names the window, quotes the error; a window titled "Bitwarden" → he says he cannot see it.
5. "Mute the TV" → `TOOL_RESULT.verified=true`; TV off → he says it did not respond.
6. First wake after boot: time the face scan and watch the overlay (the DeepFace import now lands here).
7. `VOICE_LATENCY.first_audio_ms` on a simple question ≤ 1200.

These are NOT gate rows and do not count toward §0.5.

### MCU sprint, Phase 2 — code complete, hardware owed (2026-11-14)

`JARVIS_BLUEPRINT.md` Phase 2 (The Voice & The Mind), WP-2.1 … WP-2.10, is on disk
with a harness per package: **140/140 harnesses, 5036 checks, 0 failed**
(was 130/4525). Committed locally, **not pushed**. Code and harness only —
**nothing in this phase has been run on the microphone, speakers or a HUD.**

| WP | What | Harness |
|---|---|---|
| 2.1 | `modules/audio_hub.py` — one microphone owner, 30 s ring, taps | `test_audio_hub.py` |
| 2.2 | `modules/wake_kws.py` — vosk keyword spotter, wake/stop grammars; `wakeword.py` waits on it | `test_wake_kws.py` |
| 2.3 | `recorder.py` hub capture; `stt_route.transcribe_pcm` | `test_capture.py` |
| 2.4 | `speaker.py` SpeechEngine — generation counter, in-memory MP3, `speak_stream` | `test_speech_engine.py` |
| 2.5 | `modules/barge_in.py` — voice / gesture / HUD stop; self-echo guard; pre-roll hand-off. One `SPEECH_INTERRUPTED` per utterance (the speaker publishes it, the controller never does) | `test_barge_in.py` |
| 2.6 | `brain.process_command_stream` + `main._stream_voice_turn`; filler openers dropped, two-sentence cap unless detail was asked for; inventoried in `test_claims_guard.py` | `test_stream_turn.py` |
| 2.7 | `modules/voice_session.py` — the voice loop is a supervised lifespan task, not a socket. The loop body is ONE function (`main._voice_turn_loop`) run by the session and by the legacy socket door, so F-23 / F-27 / F-35 / F-43 exist once | `test_voice_session.py`, `test_voice_loop_owner.py` |
| 2.8 | `modules/speculative.py` — text-only pre-think on a provisional partial; holds actions, dispatches nothing | `test_speculative.py` |
| 2.9 | `memory_manager.to_entry` / `iter_entries` / `recall_live_entries` (read-only view, no schema change); `MEMORY_WRITE {tier, role, chars}` | `test_memory_entry.py` |
| 2.10 | `ToolEntry.parallel_safe` + one `asyncio.gather` in `agent_core.flush` — `tavily_search` only | `test_agent_parallel.py` |

**New flags** (`modules/config.py`): `jarvis_voice_session=True`,
`jarvis_stream_turn=True`, `jarvis_tts_legacy=False`; `jarvis_speculative` stays
`False`. Each `True` one has its old path intact behind `=0`.

**Decisions taken in this phase that are his to overturn:**
- The two LEGACY raw-microphone loops (`recorder._listen_legacy`, the window loop in
  `wakeword.wait_for_wake_word`) still deafen while he speaks whatever
  `jarvis_barge_in` says — no hub, no AEC, no stop grammar there. Only the hub paths
  are flag-gated.
- Only `tavily_search` is `parallel_safe`. `web_browse` drives one shared page and the
  email tools share "last listing" state.
- Time-bound memory expiry (location 6 h, mood 2 h, availability 4 h) is the
  implementer's guess, lives in the adapter only, and matches no stored row today
  (the table allows only Preference / Correction / Fact).
- Two older pins were re-pointed, not weakened: `test_intent_fallback` (three
  prompt-building paths now) and `test_reference_compliance` (exactly one gather,
  inside `flush`, fed only by `parallel_safe` calls).

**Known gaps, not hidden:**
- `VOICE_LATENCY.first_audio_ms` is never stamped — only `first_sentence_ms`. The
  ≤ 1.2 s first-audio target cannot be read from the log until the speaker stamps it.
- Turns that look like actions, or run while locked, are delegated whole to
  `process_command` and do not stream. `/api/backdoor` stays on `process_command`.
- A crash in the loop body now restarts the session through the supervisor, where it
  used to end the socket handler.
- `websocket_endpoint` keeps the weather/telemetry bootstrap (`test_ws_reader.py`
  pins it there), so it is not literally the four-step handler the blueprint draws.

**Still owed — live, at the desk (none run):**
1. Unplug and replug the microphone → `[AUDIO] WARN: input lost` then `input restored` ≤ 5 s, no restart.
2. "Hey Jarvis" from 3 m → `[KWS] wake … ms=<300`; 10 minutes of music/TV → zero wakes.
3. A sentence with a deliberate 2 s pause arrives as one command; no "Adjusting for background noise" between turns.
4. A three-sentence answer plays without gaps; `tools/gate_ask.py "stop"` mid-answer silences him < 150 ms.
5. **On speakers, not headphones:** "Jarvis, stop" mid-answer halts audio ≤ 150 ms and the HUD shows `INTERRUPTED`; a paragraph containing "stop" is read to the end. This is also the check that he does not transcribe his own voice now that the hub capture no longer deafens.
6. "What's the time and how's the weather" → no filler opener, addresses him as "Sir".
7. Backend with **no HUD open**, "wake up" → face scan and greeting; open a HUD → current state at once; a second HUD mirrors; close both → he still answers.
8. `JARVIS_SPECULATIVE=1` → `VOICE_LATENCY.speculative_hit=true` on a simple question.
9. `tools/verify_a9.py` still passes.

These are NOT gate rows and do not count toward §0.5.

### MCU sprint, Phase 1 — code complete, hardware owed (2026-11-14)

`JARVIS_BLUEPRINT.md` Phase 1 (Core Nervous System), WP-1.1 … WP-1.9, is on disk
with a harness per package: **130/130 harnesses, 4525 checks, 0 failed**
(was 121/4136). Committed locally, **not pushed** — a push touching
`jarvis-backend/` redeploys Render; read `/health` after it.

| WP | What | Harness |
|---|---|---|
| 1.1 | `modules/contracts.py` (+3 fixes: restart resets errors; `expired`/`live` accept `now=0.0`) | `test_contracts.py` |
| 1.2 | `modules/config.py`, `modules/jlog.py` | `test_config_log.py` |
| 1.3 | `modules/event_bus.py` | `test_event_bus.py` |
| 1.4 | `socket_manager.py` — per-client writer, `cseq` (gap-free per connection) | `test_ws_hub.py` |
| 1.5 | two-way `/ws`, `modules/ws_commands.py`, HUD `src/bus.js` | `test_ws_reader.py` |
| 1.6 | `modules/governor.py`, non-blocking `sensors.get_system_telemetry` | `test_governor.py` |
| 1.7 | heartbeat supervisor, one `ActionEngine`, bounded §2.8 shutdown | `test_daemon_supervisor.py` |
| 1.8 | loop hygiene; **lifespan `import threading` shadowing — clock + model-liveness preflight had never run** | `test_loop_hygiene.py` |
| 1.9 | `modules/orchestrator.py`; `owner_notify` desk leg → STIMULUS | `test_orchestrator.py` |

**Still owed — live, at the desk (none run):**
1. HUD console `jarvisBus.send("ping")` → rtt < 20 ms; HUD reload restores from `sys.hello`.
2. `jarvisBus.send("stop")` silences speech.
3. Ctrl+C exits ≤ 5 s, no "Task was destroyed but it is pending"; `id(engine)` logged once.
4. CPU burner → `[GOVERNOR] WARN: throttling vision`, HUD gauges move.

These are NOT gate rows and do not count toward §0.5; they are the sprint's own
MCU checks.

**Stamped 2026-09-05, evening. Everything below is measured, not remembered** —
every claim in this section was re-checked against the machine at the moment it
was written, not carried over from earlier in the day.

Head is **`f5b818e`**, tree clean, everything pushed.

```powershell
cd F:\work\JARVIS-Project
git log --oneline -1        # f5b818e or later
cd jarvis-backend
venv\Scripts\python.exe run_harnesses.py   # expect 121/121, 4136 checks, 0 failed
```

### The desk is locked down while he is away, deliberately

`JARVIS_NEVER_LOCK=1`, `JARVIS_AUTO_LOCK=0`, `JARVIS_GESTURE=0`,
`JARVIS_AMBIENT_VISION=0` in `.env`, after he was locked out of his own desk and
pulled the power (F-83…F-86). **Camera never opens, no lock path can fire** —
re-checked while stamping this: all four values as above, desk answering `200`,
and `G3 daemon started`, `camera auto-select`, `soft-locked`, `LockWorkStation`
each appearing **zero** times in the live boot log.

The interlock is code, not just configuration: `modules/lock_policy.py` is
consulted at all three paths that can lock this machine — `lock_workstation`,
the gesture soft lock, and monitor-off — so clearing one env var does not quietly
re-arm it. Windows' own screensaver lock is untouched and should stay on; that
is his security, and it never locked anyone out of a session they can sign back
into.

**Turn these back on when he is at the desk**, and gate the four lock checks in
§4.5's table before trusting the feature again.

### What closed today

| Goal | State |
|---|---|
| **1 · never claims what he did not do** | CLOSED. `A11` **re-verified 2026-09-05** on restored Google auth — 66,551 unread and 98 steps each matched their source in the same minute |
| **3 · reaches for the right tool** | **MEASURED at 88%** (§4.7). `run_evals.py --dry` gets the live number with nothing executed. F-93 fixed |
| **8 · remembers, survives a restart** | `A9` all six (§4.6-adjacent). **`A10` PARKED on his instruction** — K2 renames his memory key aside and he is away |
| **2 · up before you are** | one row short: `18.5` needs a camera |

### Run these two; they are the durable part

```powershell
venv\Scripts\python.exe tools\verify_a11.py    # 9 rows vs Gmail/Calendar/Fit
venv\Scripts\python.exe tools\verify_a9.py     # 6 rows vs the DECRYPTED store
venv\Scripts\python.exe run_evals.py --dry      # tool choice, nothing executed
```

**One calibration item:** `verify_a11.py` waits 900 s per turn. With Gemini's
daily breaker open that is sometimes not enough, and a row answering at minute
sixteen reports REVIEW. Refusing to call that silence is right; the window should
follow provider health rather than be a constant.

### Google auth — read this before touching it

Re-authorised 2026-09-05 after five lost sign-ins. **Use
`tools/google_reauth_manual.py` in an INCOGNITO window.** His signed-in Chrome
profile returns a bare 401 at the consent endpoint for *any* scope; incognito
works. The manual tool keeps no listener to lose — `run_local_server` lost the
authorisation four separate ways in one afternoon (F-94).

**If Gmail goes dark around 2026-09-12**, the app is in Testing publishing status
and the refresh token expired again. Fix: **Publish app** on the OAuth consent
screen, project `jarvis-494505`.

### Next

1. **`18.5`** and the four lock rows — one hardware session, camera on, him present.
2. **`A10` K1–K4** — needs his clearance; K5 needs the printed recovery code.
3. **`2.1`'s third miss** — `github_commit`'s description tells the model to look
   at `github_status` first, and it obeys. A wording fix, not a model problem.
4. **`3.3`, the soak** — still the only item whose cost is elapsed time.

### Still his

1. **`GEMINI_API_KEY`** — the legacy singular key is `400 API_KEY_INVALID`. Delete it.
2. **F-70** — are the four Gemini keys four separate Google **projects**? The
   20/day quota is per project, and all four are exhausted daily.
3. **F-68** — declare `LLM_PROVIDER_VISION` in `render.yaml`, or drop the override.
4. **`WATCHDOG_TOKEN=`** is empty, so the shutdown token regenerates every boot.
5. **Row 0.1** — say the override phrase into the microphone once.


### If the next session is a CODE session — NOT the other repo, as of 2026-08-29

**Read §0.5 first: the app REPO is frozen, gateway work is not.**

The desk ladder has **nothing machine-only left**, which is why sessions had been
going to `jarvis-mobile`'s `docs/brain-dependencies.md` — that laptop has no
Python at all (`python`/`python3` are the Microsoft Store stub), so this machine
is the only place any of it is testable. It was 9 queue items; **13, 24, 25, 22
and 12's gateway half are now written.** Four remain:

* **still open, gateway work** — `6` (the transcribe prompt overcorrects on plain
  English), `14` (the situation on the persona envelope), `15`'s gateway half (a
  per-message id; `delivered` and `read` are things only the gateway can say);
* **parked with the app repo** — `11` (the notification listener), plus the app
  halves of `15` and `12`.

The gate rows below outrank all of it: the goals in §0 are what "100%" is measured
against, and every one of them is a desk row.

**25 and 22 landed on 2026-08-29 and NEITHER IS LIVE.** Both are gateway commits
on a branch Render has not taken, and 25's other half is an app commit that has
not been published. What they are owed is a deploy and an OTA publish, then the
device repro that found each — not more code:

* **25** (`2301ad7` here, `6d8be2d` in jarvis-mobile) — the transcript `emit()`
  result is read rather than discarded, and a transcript that met a dead socket
  rides on the reply's push as `data.transcript`. The app writes his turn from
  that field, because a transcript pushed as its own notification would be filed
  as the machine speaking. **Both halves had to land together:** an unknown field
  on a push is dropped in silence, so the gateway change alone would have looked
  like it did nothing. `test_app_link.py` 42 → 46.
* **22** — the briefing's wording rotates now, ported from the phone's
  `briefingVoice.ts` line for line: a pool per slot, one cursor shared across
  departures, figures never varied, the actionable word in every variant. The
  cursor is spent only on a briefing that actually went out — `_push_all` returns
  whether anything left, and a push that reached nobody leaves the day OPEN
  instead of marking it done, which is the rule the failed-forecast path already
  had. `test_commute_briefing.py` 15 → 26.

**Read `/health` after the deploy that carries these**, and then look at the
`briefing_voice` row surviving the one after it — a cursor a deploy resets
restarts the rotation at the same line every time, which is indistinguishable
from never having rotated.

### The security goal, taken end to end — 2026-08-29

`jarvis-mobile`'s ledger groups its rows by goal, and **"a compromised token does
not expose a life"** had four open. Three are closed in code and the fourth is
unblocked; none of them is proved, and every one of them is a deploy away from
being provable.

| Row | What changed | What is owed |
|---|---|---|
| `token-split` | `POST /app-tokens` derives one short-lived token per capability from `APP_TOKEN` — `link`, `push`, `state`, `memory`, `say`. `j1.<cap>.<exp>.<mac>`, the mac keyed by the master itself, so **nothing is stored**, any instance verifies any token, and **rotating the master revokes every derived one at once**. Minting is master-only, so a leaked token cannot renew itself | a deploy and an OTA publish, then `/health.app_auth.master_calls` going quiet |
| `token-expiry` | every derived token expires (`APP_TOKEN_TTL_DAYS`, 30, declared in `render.yaml`). `401 token_expired` is typed so the phone re-mints and retries **once**; `403 wrong_capability` is the other case, and is not retried | the same deploy |
| `desk-key` | `has_desk_key: false` was the ordinary state, not a broken desk: the key lived on a disk every deploy throws away, and `queue_fact` DROPS what it cannot seal — eighteen turns in a week. The desk's public half and the sealed queue mirror into `gateway_state` now, injected as a hook so `fact_outbox` keeps its stdlib-only discipline. Ciphertext and one public key are all that cross | the deploy, the desk on once, then `has_desk_key` still true after the deploy AFTER that |
| `bridge-secret` | not rotated — that is his — but the ordering problem that deferred it for weeks is gone. `BRIDGE_SECRET_OLD` is accepted for one window, every connect on it is logged and counted at `/health.bridge_rotation`, so the leaked value is deleted on evidence rather than on a guess | his four steps, written out in `CLOUD_GATEWAY.md` |

**The master still opens every route, on purpose.** His installed app presents
it, and an auth change that locks him out of his own assistant to prove a point
about tokens would be worse than the leak it prevents. The migration is a number
on `/health`, not a hope.

**Live, 2026-08-29, on the deploy that carried it (`445c3a9`).** `/health` read
back `app_auth` with all five capabilities, `fact_outbox.durable: true`, and
`commute` + `push_targets` intact across the deploy for the second time running.
The desk bridge was then connected for twelve seconds by
`tools/bridge_handshake_check.py` — which answers no commands on purpose, since
the cloud believes the desk is up while it is attached — and the cloud went
`has_desk_key: false` -> `true` with the real desk's public half.

**And the deploy AFTER that one proved the point.** `fded484` is a new
container with the desk not connected, and it read `has_desk_key: true` — out of
Postgres, where nothing had ever been able to put it before. Every deploy until
today returned that flag to false, and `queue_fact` DROPS what it cannot seal.

Two operational facts fell out of doing this, both worth keeping:

* **a docs-only commit does not redeploy the gateway.** The Blueprint sets
  `rootDir: jarvis-backend`, so a push touching only root files was still on the
  old commit twelve minutes later. If a deploy is what you are testing, the
  commit has to touch that folder.
* **the desk's `.env` cannot open `/app-tokens`.** `APP_TOKEN` is unset there and
  `BRIDGE_SECRET` is refused, which is the right answer: the phone's pairing
  secret lives in the Render dashboard and in SecureStore, and the desk has no
  business holding it. It also means the live token-split proof needs his phone,
  not this machine.

**And `/health` now names the commit it is running** (`RENDER_GIT_COMMIT`,
short-form). Every rule above is a claim about the code that is *running*, and
until this field existed "read /health after every deploy" could confirm the
service was up but never that it was the service you just pushed — a fix
deployed, a symptom unchanged, and no way to tell which of the two did not
happen.

**Its line numbers are stale** — written from a checkout 42 commits behind. Verified
here on 2026-08-29: item 25's transcript `emit()` is at `cloud_gateway.py:3979` and
`deliver()`, the pattern to copy, is at `:3817`. Item 25 also has an app half in
`src/lib/notify.ts`; `replyFromData` returns `{text, at}` and nothing else, so a new
push field is dropped in silence and the gateway change looks like it did nothing.
**Land both halves together.**

### For a hardware session

Set the two secrets, launch with `JARVIS_AUTO_LOCK=0`, and **capture stdout to a
file**. That one habit has opened findings in four consecutive sessions without a
line of code being touched.

```powershell
venv\Scripts\python.exe watchdog.py *> gate-session-5.log
```

**And read `/health` after every deploy.** Both of 2026-08-29's live findings came
from one HTTP GET, and no harness can reach a deployed service:
`test_boot_preflight.py` has 104 checks about Gemini keys and every one reads the
DESK's environment, because that is where a harness runs.

```powershell
curl.exe https://jarvis-cloud-gateway.onrender.com/health
```

### Four things that will not be obvious from the code

* **The agent has a door.** Say *"work through this: …"* or *"figure out …"* and the
  request goes through the 56-tool agent loop. Anything else routes exactly as it
  always did. **Every A22 row needs that prefix.**
* **Vision has three legs**, Gemini then Groq then local llava. A vision answer
  taking 90 seconds means the first two failed and llava is loading under memory
  pressure — designed, not a hang.
* **An ambiguous patch is refused, and that is correct.** A search string matching
  more than once writes nothing. Prefix the path with `*all*` to change every
  occurrence, or send a longer string — `def add(`, not `add`. The refusal now says
  so out loud, and the CONFIRM read-back states scope before he authorises it.
* **The cloud refuses to store a fact that is only true for a while.** "currently",
  "today", "right now" and *"he asked about X"* are rejected at the sink when the
  MODEL proposes them. Typing one into the Memory screen still works — that door
  passes `source="operator"` on purpose, and the harness pins the asymmetry.

---

## 8 · The dashboard

`tracker.html` — open it in a browser for the same state as a page. **It opens on
the goals in §0**, each with its members and a completion bar, then the ladder, the
sealed evidence, the open loops, the gate batches, open findings and the ship gates.

Goals first is deliberate: a tier and a batch describe how the work is *organised*,
which is not the question somebody opens a dashboard to ask. The generator
**refuses to build** unless every ladder item and every gate batch belongs to
exactly one goal — because a row belonging to none vanishes from the view while
still counting in the totals, so the page's percentage and the page's list disagree
and it reads as complete *because* something is missing from it. That is
unobservable from the page, so the build is where it has to be caught. All three
refusals — an orphan, a member in two goals, a typo'd member — are driven in
`test_tracker_html.py` against a temp tree, not merely asserted.

It is **generated from this file**, not maintained beside it:

```powershell
jarvis-backend\venv\Scripts\python.exe tools\build_tracker_html.py
```

Self-contained — no script, no external asset, no network — so it opens straight
from disk. `test_tracker_html.py` asserts that regenerating it changes nothing, so
a stale page fails the suite rather than quietly misinforming you. If a number
there looks wrong, fix it *here*; the page has no figures of its own.

---

## What moved where

Seven documents were retired into this one on 2026-08-22. Every word of every one
of them is still in `git log` — nothing was lost, only de-duplicated.

| Retired | Why | Where its content is now |
|---|---|---|
| `RESUME.md` | it was this document, under another name | §1, §4, §7 |
| `TEST_PLAN.md` | `LIVE_GATE_CHECKLIST.md` was **generated from it** and said "tick here, then mark TEST_PLAN when the day is done" — two-place bookkeeping guarantees drift. Its PART A is now just `run_harnesses.py` | §1 (the suite), §3 (the rows), and the checklist is now the single row source |
| `FEATURE_CENSUS.md` | its central claim, "zero code findings open", was disproved the same day by 16 findings. A census of what EXISTS cannot tell you what WORKS | §1, §3 |
| `GATE_SESSION_4.md` | a session record whose findings already live in the ledger | §3 verdicts; findings in `LIVE_GATE_FINDINGS.md` |
| `REVIEW.md` | the review is finished; the taxonomy is what outlives it | §5 |
| `review-findings.json` | 46 findings, all fixed and harnessed | git history |
| `MOBILE_CONNECT.md` | operational how-to, not a plan | appended to `JARVIS_MANUAL.md` |

**Kept, because each answers a question nothing else does:** `README.md` (front
door) · `JARVIS_MANUAL.md` (how to use it) · `CHANGELOG.md` (history) ·
`JARVIS_MASTER_ROADMAP.md` (the build plan) · `LIVE_GATE_CHECKLIST.md` (the 192
rows, in running order) · `LIVE_GATE_FINDINGS.md` (the findings ledger, with the
reasoning) · `AGENT-TOOLING-REFERENCE.md` (the tool layer) ·
`ELECTRON_SHIP_PLAN.md` (live and unexecuted — delete it when the `.exe` ships).
