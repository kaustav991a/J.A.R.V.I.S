# JARVIS_BLUEPRINT.md — MCU-grade target architecture and work packages

Audited 2026-11-13 from `repomix-output.xml` (390 text files) and the live tree at `feat/cloud-gateway` @ `17bce9d` (422 tracked files). Every defect below was read at the cited `file:line`; nothing is inferred from file names.

---

## 1. Codebase Audit vs. MCU J.A.R.V.I.S. Target

**Legend.** `[WORKING]` wired into the production import graph and covered by a harness or a recorded live gate · `[PARTIAL]` wired, with a verified defect or a gap against the six pillars · `[STUB]` placeholder · `[DEAD]` no production importer, never started, or import fails in this venv.
Paths are relative to `jarvis-backend/` unless prefixed. `pN/tM` = N production importers / M harness importers (AST import graph).

**Measured baseline, suite:** `run_harnesses.py` on the venv interpreter, 2026-11-13 — **121/121 harnesses green, 4136 checks, 0 failed, 458 s**. Every package below must leave that line green and only ever raise the counts.

**Measured baseline, static (AST pass over 275 `.py` files):** 0 syntax errors · 0 unresolved local imports · 0 secret literals in source · **0 direct blocking calls inside `async def`** (`time.sleep`, `requests.*`, `subprocess.run`, `cv2.*`, `pyautogui.*` are all behind `asyncio.to_thread`: 54 uses in `main.py`, 57 in `action_engine.py`). The event loop is not the problem; tracker row 18.2 measured a worst stall of 0.66 s across a 143 s action. **The gaps are architectural**: where the voice loop lives, how audio is captured and played, and what never reaches the HUD.

### 1.1 The twelve defects that decide the MCU gap (fix these, the rest follows)

| # | Pillar | Defect | Evidence |
|---|---|---|---|
| D1 | Voice | The whole wake → auth → converse state machine runs **inside the WebSocket handler**. No HUD socket connected = no wake word, no voice. "Always-on" is false by construction. | `main.py:3209-4100` (`websocket_endpoint`), ownership token per socket in `modules/voice_loop.py` |
| D2 | Voice | Wake "word" is a 5 s (boot) / 3 s (standby) recording window → Silero VAD on the finished clip → **cloud STT round-trip** → substring match. Worst-case wake latency ≈ window + network. Not a keyword spotter. | `wakeword.py:143,151,158` and `:227,235,251`; `modules/wake_engine.py:22-48` |
| D3 | Voice | Barge-in is **disabled**: both mic loops deafen while TTS plays, so the spoken `stop/quiet/enough` branch can never see input during speech. | `wakeword.py:129-132,206-209`; `recorder.py:96-98`; unreachable branch `main.py:3773-3780` |
| D4 | Voice | Full-duplex scaffolding is dead: `speaker.push_reference_pcm` has **zero callers** (AEC reference is always silence), `wakeword.set_pending_utterance` has zero callers, `streaming_daemon.py` is started by nothing, `JARVIS_FULL_DUPLEX_PIPELINE` defaults off and, when on, opens a **second** mic (PyAudio) beside `sr.Microphone` and kills TTS on any single 20 ms frame with RMS ≥ 500. | `speaker.py:76`; `wakeword.py:26`; `modules/audio_pipeline.py:37-42,117-119`; `main.py:1143-1176` |
| D5 | Voice | TTS is file-per-sentence: `edge_tts.Communicate.save()` to a temp MP3 → `pygame.mixer.music` → delete with retry. Every sentence also pays a hard-coded `", "` lead-in (~200 ms) **and** `await asyncio.sleep(0.5)` under `speech_lock`, so a sentence-streamed answer has ≥ 0.7 s dead air between sentences. Stop is polled at 10 Hz (100 ms). | `speaker.py:279,329-340,212,351` |
| D6 | Voice | `stop_audio()` does not flush: the next waiter on `speech_lock` runs `stop_speaking_flag.clear()` and speaks. Queued/fire-and-forget utterances survive a barge-in. | `speaker.py:152-162,195` |
| D7 | Mind | Conversational turns are two serial, non-streamed LLM round-trips (`classify_intent` then the reply) executed in a thread, fully buffered before the first TTS byte. A token-streaming path exists (`process_stream`) and is consumed only by dead code. | `brain.py:1360,1431,1767`; `main.py:2073,2775,4031` |
| D8 | Mind | Proactivity is polling: `ProactiveAgent` wakes every 60 s and returns after one event per cycle; `AmbientVisionDaemon` samples every 6–10 s. Presence greeting latency is 6–70 s and there is no arbitration between proactive speech and a user turn beyond `speaker.is_system_speaking`. | `background_monitor.py:89,98,108-116`; `ambient_vision.py:96,249` |
| D9 | Eyes | All vision runs as **threads inside the API process**: MediaPipe hands (≤30 fps), YuNet/SFace, YOLOv8n, and DeepFace/TensorFlow share one GIL with the event loop, the WS fan-out and TTS. Identity matching writes a face crop to disk and runs `DeepFace.verify` once per enrolled identity per person per pass. | `gesture_daemon.py:246,558-749`; `ambient_vision.py:194,271,316-340` |
| D10 | Eyes | Gestures move the **OS cursor only** (`click/double/right/drag/scroll`). No palm-stop, no swipe, no gesture → TTS interrupt, and the HUD receives a state chip (change + 2 s heartbeat), never coordinates. | `gesture_daemon.py:107-110,309-340,742` |
| D11 | Context | Screen awareness is on-demand only: screenshot → VLM, grounded by the OS window list (F-61). No foreground-window tracking, no cached frame, no OCR engine installed. | `modules/screen_reader.py:11-105` |
| D12 | Face | `/ws` is one-way and unversioned. The server reads the socket only to detect disconnect; frames are ad-hoc dicts keyed by `status` *or* `type`, with no id/seq/timestamp; fan-out is a serial `await ws.send_json` per client with no queue or timeout. The backend sends `telemetry` and `weather` frames at connect and **the HUD has no handler for either**. The HUD's "idle chatter" is random canned strings ("Running background diagnostics on local subnet…") describing work that is not happening. | `main.py:3180-3206,3234-3241`; `socket_manager.py:30-46`; `jarvis-frontend/src/App.jsx:282-303,339-520` (no `telemetry`/`weather` reference anywhere in `src/`) |

**Verified concurrency / correctness bugs outside the pillars (cheap, fix in Phase 1):**

| Bug | Evidence |
|---|---|
| `t.join(timeout=3.0)` called synchronously inside an `async def`; after a barge-in `break` the producer thread is still streaming, so the **event loop freezes for up to 3 s** exactly when the user interrupted. | `main.py:868,970` |
| Two `ActionEngine` instances: the lifespan creates a local one for `RoutineEngine` + `OvernightWorker`, the request paths use the module-level one. `COMMAND_LOCK` documents a single shared engine (GUI focus state, pending-decision slots). | `main.py:1090` vs `main.py:1259`; `modules/session_manager.py:23-27,41` |
| `stt_route.transcribe` wraps the cloud call in `with ThreadPoolExecutor() as pool: future.result(timeout=…)`. `__exit__` calls `shutdown(wait=True)`, so the timeout is raised and then the block **waits for the hung request anyway**. | `modules/stt_route.py:67-69` |
| Offline STT fallback is non-functional: `modules/local_stt.py:6` imports `faster_whisper`, absent from the venv and from `requirements.txt`. `stt_route._local_transcribe` swallows the ImportError and logs "the microphone is working, the network is not". | `modules/stt_route.py:37-52,83-89` |
| `sensors.get_weather_data` calls `requests.get` with **no timeout**, and `/ws` awaits it before anything else, so a hung weather API stalls every new HUD connection and pins a pool thread. | `sensors.py:23`; `main.py:3234` |
| `global_speak` fires `asyncio.create_task(speaker.speak_text(text))` and drops the handle (task may be collected mid-flight; exceptions unobserved). | `main.py:1017-1018` |
| `DaemonSupervisor` detects only `task.done()`. A daemon that is alive but wedged is invisible, and the five thread daemons (ambient, gesture, presence, scheduler, full-duplex) are not supervised at all. | `modules/daemon_supervisor.py:77-93`; `main.py:1054-1086,1173` |
| Shutdown stops telegram/bridge/ambient/gesture/presence but never the `ScheduleDaemon` thread, the routines/overwatch tasks, or the full-duplex engine. | `main.py:1178-1206` |
| `emotion_detector.py:1` imports `librosa` (not installed). `ambient_vision.py:348-356` swallows the ImportError, so `dominant_emotion` is permanently `"neutral"` while the prompt builder treats it as an observation. | as cited |
| Two OpenCV distributions pinned and installed (`opencv-python==4.13.0.92`, `opencv-contrib-python==5.0.0.93`); both own `site-packages/cv2/`, so the active build is whichever installed last. | `requirements.txt:119,249` |
| Private ADB key and an enrolment photo are **tracked in git**: `jarvis-backend/adbkey`, `jarvis-backend/known_faces/kaustav.jpg`. `KEys.txt` (ignored) sits in the repo root in plaintext. `repomix-output.xml` (9 MB) is untracked and not ignored. | `git ls-files` |
| Stale hard-coded environment: camera default `http://192.168.0.106:8080/video` (`ambient_vision.py:29`, noted stale in its own comment), TV `192.168.0.108` (`action_engine.py:235`, `modules/tv_agent.py:52`), city `"Ichhapur"` (`sensors.py:9`), disk `C:\\` (`sensors.py:49`, `modules/telemetry_agent.py:236`), repo root `G:/work` while the repo lives on `F:` (`modules/github_agent.py:51`, `run_phase1_regression.py:77-132`). | as cited |

### 1.2 Backend — runtime core

| File Path | State | Gap to MCU target & concurrency bugs |
|---|---|---|
| `main.py` (4358 LOC, 44 async, 5 threads) | [PARTIAL] | D1, D7, D12; `t.join` loop freeze `:868,970`; duplicate engine `:1090`; dropped task `:1018`; incomplete shutdown `:1178-1206`; globals `active_user`/`SYSTEM_ONLINE` (`:80-81`) written by the socket handler and read by every daemon through lambdas. God-module: FSM, REST, remote pipeline and brevity filter in one file. |
| `brain.py` (3619 LOC, sync) | [WORKING] | D7. Owns persona, intent classifier and the claims strippers (`test_claims_guard.py` inventories every LLM-text function here — a new one without an entry fails the suite). `process_stream:1767` is the streaming path to promote. |
| `action_engine.py` (3253 LOC) | [WORKING] | Returns strings with sentinel prefixes (`GOVERNANCE_BLOCKED:` …) instead of a typed result; hard-coded TV IP `:235`, Chrome path `:3160`. One action at a time under `COMMAND_LOCK` (correct; a long action blocks all channels). |
| `governance_manager.py`, `governance.json` | [WORKING] | AUTO / CONFIRM / BLOCK tiers. The only gate; nothing in this blueprint may bypass it. |
| `memory.py` | [WORKING] | Working memory list under `RLock`; Chroma + session digest. `consolidate_working_memory` is an LLM call on every sleep (`main.py:3288`). |
| `memory_manager.py` | [WORKING] | Encrypted Memory OS (SQLite). Sync — call through `to_thread`. No expiry on time-bound facts. |
| `speaker.py` | [PARTIAL] | D5, D6; `is_system_speaking` is a bare module bool read from mic threads; `USE_LOCAL_TTS=False` and the Piper leg cannot import. |
| `wakeword.py` | [PARTIAL] | D2, D3; each stage opens its own `sr.Microphone()`; `FULL_DUPLEX` flag and pending-utterance slot unused. |
| `recorder.py` | [PARTIAL] | D3; re-opens the mic and re-calibrates 0.5 s on **every** turn (`:112-119`). `PAUSE_THRESHOLD_S=2.5` / `PHRASE_LIMIT_S=30` / `START_TIMEOUT_S=12` are **accessibility requirements (F-33: the owner stutters) and must not be lowered.** |
| `vision.py` | [WORKING] | Face-auth scan reads the frame bus; blocking 10 s scan correctly in a thread. Identity strings hard-coded in `main.py:3373-3440`. |
| `ambient_vision.py` | [PARTIAL] | D8, D9; `shared_optical_cache` is mutated field-by-field from the thread and read by the loop (torn multi-field reads); emotion leg dead; stale default camera IP. |
| `gesture_daemon.py` | [PARTIAL] | Solid tiered pacing (2 / 9 / 30 fps `:560-563`) and camera ownership, but D9, D10. Imports `telegram_bot` for stranger alerts — must become an event before it can leave the process. |
| `background_monitor.py` | [PARTIAL] | D8. `ProactiveAgent` speaks through callbacks with private cooldowns; `ScheduleDaemon` is an unsupervised thread. Keep the F-19 streak/grace logic verbatim. |
| `sensors.py` | [PARTIAL] | No-timeout weather call; hard-coded city and drive; telemetry computed on request (`/api/telemetry`) and once at socket connect, never pushed. |
| `socket_manager.py` | [PARTIAL] | D12: serial fan-out, swallowed exceptions, no backpressure, no envelope. |
| `watchdog.py` | [WORKING] | Supervises uvicorn only (`_server_command:182`). HUD, ollama and overlays are outside it; no single launcher exists (only `tools/ensure_ollama.ps1`). |
| `cursor_overlay.py`, `lock_overlay.py` | [WORKING] | Click-through tkinter subprocesses fed JSONL on stdin by the gesture daemon. Keep as-is. |
| `cloud_gateway.py` (4954 LOC), `CLOUD_GATEWAY.md`, `requirements-cloud.txt`, `../render.yaml` | [WORKING] | Separate Render deployment. **Out of weekend scope.** Any commit under `jarvis-backend/` redeploys it (`rootDir`); read `/health` after pushing. |
| `streaming_daemon.py` | [DEAD] | Nothing starts it. Posts UI state over HTTP to `127.0.0.1:8000`, hard-codes the user, calls the engine synchronously. Delete after WP-2.6. |
| `gesture_spike.py` | [DEAD] | G2 spike, superseded by the daemon. |
| `find_mic.py` (6 LOC), `list_models.py` (10 LOC) | [STUB] | One-off debug snippets. |
| `auto_connect_tv.py` | [DEAD] | Standalone ADB discovery script; no importer. Fold discovery into `tv_agent` or delete. |
| `run_harnesses.py`, `run_evals.py`, `agent_tier_fixture.py`, `pytest.ini`, `evals/agent_tasks.jsonl` | [WORKING] | Suite runner (discovers `test_*.py`, 600 s per-harness ceiling) and the 40-task tool-selection eval. |
| `run_phase1_regression.py` | [PARTIAL] | Hard-coded `G:/work` paths. |
| `enroll_face.py`, `calibrate_gesture.py` | [WORKING] | Owner-only enrolment; no named identities. |
| `backup_memory.py`, `manage_keys.py`, `migrate_chroma_encryption.py`, `migrate_memory_encryption.py`, `migrate_memory_source.py`, `retire_jarvis_memory_db.py` | [WORKING] | One-shot key/migration tooling. Do not modify. |
| `tools/verify_a9.py`, `verify_a11.py`, `verify_a17.py`, `verify_a24.py`, `gate_ask.py`, `catch_block.py`, `bridge_handshake_check.py`, `google_reauth.py`, `google_reauth_fixed.py`, `google_reauth_manual.py` | [WORKING] | Live-gate drivers. `catch_block.py` is the loop-stall probe — reuse it in WP-4.7. |
| `requirements.txt` | [PARTIAL] | Duplicate OpenCV; TensorFlow 2.21 + torch 2.12 + mediapipe + ultralytics + deepface in one process on a 17 GB CPU-only box; `faster-whisper`, `piper`, `librosa` referenced by code and absent. `protobuf` must stay `6.33.6`. |
| `adbkey`, `adbkey.pub`, `.a9-nonce`, `known_faces/kaustav.jpg` | [PARTIAL] | Secrets/biometrics tracked in git — see §1.1. |
| `models/*.onnx`, `models/hand_landmarker.task`, `assets/sounds/*.wav`, `tv_config.json`, `MODEL_CARD`, `skills/*.md` (6), `frontend_standards.md` | [WORKING] | Assets. `models/vosk/` (untracked) holds a complete model — the streaming recogniser is usable today. |
| `PyAudio-…whl`, `dlib-…whl`, `screen_output.txt`, `gate-session-8.err`, `gate-session-9.err` | [DEAD] | Binary wheels and log artefacts committed to the tree. |

### 1.3 Backend — `modules/`

| File Path | State | Gap to MCU target & concurrency bugs |
|---|---|---|
| `audio_pipeline.py` | [PARTIAL] | D4. Per-frame core is pure and testable; the capture adapter and the RMS trigger are the problem. No harness. |
| `aec.py` | [PARTIAL] | Numpy FDAF fallback (speexdsp absent). Receives silence as reference (D4). Never run on hardware. |
| `streaming_stt.py` | [PARTIAL] | Vosk wrapper is correct and the model is on disk; only consumer is the disabled pipeline. Becomes the keyword spotter and partial-caption source. |
| `wake_engine.py` | [PARTIAL] | Silero via `torch.hub.load` (`:13`, needs the hub cache or network on first use); runs on finished clips only. |
| `stt_route.py` | [PARTIAL] | Timeout that does not time out; fallback that cannot import (§1.1). |
| `local_stt.py`, `local_tts.py` | [DEAD] | Imports fail (`faster_whisper`, `piper`). |
| `emotion_detector.py` | [DEAD] | Import fails (`librosa`). |
| `voice_loop.py`, `listen_request.py` | [WORKING] | Correct for what they model; the model itself (mic owned by a socket) is D1. |
| `sfx_manager.py` | [WORKING] | Second user of the pygame mixer; route through the speech engine. |
| `frame_bus.py` | [WORKING] | One owner, many readers, copy-on-read. In-process only — cannot cross a process boundary. |
| `gesture_engine.py`, `gesture_pointer.py`, `gesture_roi.py`, `gesture_calibration.py`, `gesture_camera.py` | [WORKING] | Harnessed (4 + 1 + 1 + 2 + 2). Pointer intents only (D10). |
| `gesture_arbiter.py` | [WORKING] | Module-level state under a `threading.Lock` — invisible to a child process. |
| `face_gate.py` | [WORKING] | YuNet + SFace ONNX, owner embeddings only. The right engine for identity; replaces DeepFace. |
| `camera_stream.py`, `auth_status.py` | [WORKING] | MJPEG relay and face-auth frame contract for the HUD. |
| `presence_probe.py` | [WORKING] | Phone-on-LAN presence thread; unsupervised. |
| `context_state.py` | [PARTIAL] | Presence/context FSM polled from the optical cache; no active-window input; no harness. |
| `screen_reader.py` | [PARTIAL] | D11. |
| `daemon_supervisor.py` | [PARTIAL] | §1.1. |
| `overwatch_agent.py`, `routines.py` | [PARTIAL] | Polling loops that speak via callback, outside any arbitration; no harness. |
| `owner_notify.py` | [WORKING] | HUD + TTS + phone fan-out. Becomes an orchestrator output, not a parallel mouth. |
| `session_manager.py` | [WORKING] | `OutputChannel`, `COMMAND_LOCK`. Keep. |
| `llm_router.py` | [WORKING] | Sync cascade (Groq / Gemini / OpenRouter / NVIDIA / ollama). Model ids are single-sourced and checked at boot — **never write a model-id literal** (`test_single_source.py`, `test_model_ids.py`). |
| `groq_key_manager.py`, `boot_preflight.py`, `ram_budget.py`, `reasoning_guard.py`, `answer_provenance.py`, `fast_path.py`, `action_parser.py`, `action_router.py`, `planner.py`, `tool_calls.py` | [WORKING] | `reasoning_guard.guard_spoken` is the mandatory last gate before any audio. `fast_path` is the LLM-free lane to extend for HUD/gesture commands. |
| `agent_core.py` | [WORKING] | Tool calls execute serially by documented decision (`:480-495`: order is information; the confirm layer is a singleton; the box is CPU-bound). Parallelism is allowed only for the subset that comment names. |
| `agent_tools.py`, `agent_runner.py`, `agent_search.py`, `agent_skills.py`, `agent_schema.py`, `agent_errors.py`, `agent_files.py`, `agent_metrics.py`, `agent_subagents.py`, `agent_confirm.py`, `agent_yield.py`, `dry_engine.py` | [WORKING] | 56-tool registry, shelf search, skills, schema validation, confirm/park. `ToolEntry` (`agent_tools.py:73-127`) is the shape `ToolDefinition` must wrap, not replace. |
| `mcp_bridge.py`, `mcp_client.py` | [WORKING] | Stdio MCP behind a CONFIRM rule. |
| `task_queue.py`, `worker_loop.py` | [WORKING] | Durable SQLite queue + overnight worker (driven by the duplicate engine, §1.1). |
| `agent_worker.py`, `figma_parser.py`, `rag_cortex.py`, `self_improve.py` | [PARTIAL] | Niche autopilot paths with no harness. Leave untouched. |
| `os_agent.py`, `macro_agent.py`, `terminal_agent.py`, `file_agent.py`, `workspace_agent.py`, `github_agent.py`, `web_agent.py`, `telemetry_agent.py`, `media_query.py`, `human_gui_agent.py` | [WORKING] | The Hands. Sync, reached through `to_thread`; GUI automation takes `gesture_arbiter.hold`. Hard-coded paths per §1.1. |
| `tv_agent.py` | [WORKING] | Pure-Python ADB. Hard-coded default IP. |
| `android_tv_agent.py` | [DEAD] | 0 production importers; superseded by `tv_agent`; keeps a 6-check harness alive. |
| `gui_agent.py` | [DEAD] | 0 importers of any kind; superseded by `human_gui_agent`. |
| `gmail_agent.py`, `calendar_agent.py`, `health_agent.py`, `google_auth.py`, `local_day.py` | [WORKING] | Verified against the live sources by `tools/verify_a11.py`. |
| `memory_crypto.py`, `chroma_crypto.py`, `episodic_memory.py`, `personal_rag.py`, `fact_seal.py`, `fact_outbox.py`, `fact_drain.py`, `fact_sink.py` | [WORKING] | Encrypted-at-rest memory and the cloud→desk fact queue. Do not touch. |
| `memory_engine.py` | [PARTIAL] | 63-LOC legacy semantic shim imported by `action_engine`; a third memory path with no harness. Confirm overlap before extending. |
| `telegram_bot.py`, `cloud_bridge.py`, `partner_registry.py`, `partner_messaging.py`, `partner_contact.py`, `partner_log.py`, `contact_events.py` | [WORKING] | Remote channels and governed partner messaging. Out of scope. |
| `protected_paths.py`, `shell_safety.py`, `url_safety.py`, `backdoor_gate.py`, `local_origin.py`, `lock_policy.py`, `utf8_stdout.py`, `__init__.py` | [WORKING] | Safety rails. Every new process entrypoint imports `modules.utf8_stdout` first. |

### 1.4 Tests (125 files, 39 926 LOC)

| File Path | State | Notes |
|---|---|---|
| `test_*.py` — voice/audio: `voice_loop_owner speaker_errors listen_request admin_override identity_challenge` | [WORKING] | Pin today's deafen/ownership behaviour; WP-2.x must update them in the same commit, never delete. |
| vision/gesture: `gesture_engine gesture_camera gesture_roi gesture_arbiter gesture_calibration calibrate_gesture cursor_overlay frame_bus camera_stream ambient_camera face_gate enroll_face auth_status presence_probe vision_markers soft_lock_exit lockdown_exits` | [WORKING] | |
| brain/claims: `claims_guard conversational_truthfulness briefing_truthfulness briefing_sources schedule_claims reasoning_leak answer_provenance intent_fallback action_parser truncated_actions distance_question web_freshness unread_count nudge_subject romanise_nudge session_digest_quality single_source model_ids llm_failover nvidia_provider cloud_breaker` | [WORKING] | `claims_guard` and `single_source` are structural pins — read before adding any LLM-text function or model id. |
| agent: `agent_core agent_errors agent_files agent_governed agent_metrics agent_runner agent_schema agent_search agent_skills agent_subagents agent_tools agent_trigger agent_wave1..6 agent_yield tool_call shelf_preload dry_engine mcp_bridge confirm_path reference_compliance` | [WORKING] | |
| memory/security/ops: `memory_crypto memory_store_encryption memory_source memory_extraction_guard chroma_crypto shared_memory store_paths store_retirement state_durable working_memory_lock fact_seal fact_transport fact_governance governance backdoor_gate protected_paths shell_safety url_precondition app_tokens app_link boot_preflight clock_sanity ram_budget watchdog_policy failure_detection log_encoding local_day gate_row_43 live_gate_session2 live_gate_session4 review_batch1..5 (+2 medium) harness_collection harness_integrity hud_assets hud_source_states frontend_api_base tracker_html commute_briefing owner_notify partner_contact partner_messaging partner_send_gate mail_target github_agent gmail_agent android_tv_agent google_auth_door` | [WORKING] | |
| `test_ping.py`, `test_ui_bridge_e2e.py`, `test_screen_reader.py`, `test_mcp_server_fake.py` | [PARTIAL] | Excluded from the runner by design (need a live backend / VLM, or are fixtures). |

### 1.5 Frontend (`jarvis-frontend/`)

| File Path | State | Gap to MCU target |
|---|---|---|
| `src/App.jsx` (1152 LOC) | [PARTIAL] | D12. ~30 `useState` hooks fed by one `onmessage` cascade; never sends on the socket; fake idle chatter `:282-303`; `sync` frames carrying telemetry/weather fall through to `setStatus("sync")` and the data is dropped. |
| `src/components/Visualizer.jsx` (485 LOC) | [PARTIAL] | Reactivity comes from the **browser's** `getUserMedia` analyser (`:24-58`), i.e. the room, not JARVIS's voice or the server mic; state set has no `interrupted`. |
| `src/components/CameraFeedWidget.jsx` (+scss) | [PARTIAL] | Polls `/api/vision/state` on a timer (`:57-65`) and overlays boxes; should be event-driven. |
| `src/components/TaskHud.jsx` (+scss), `HealthWidget.jsx`, `EmailWidget.jsx`, `CalendarWidget.jsx`, `src/useSource.js` | [WORKING] | REST polling with explicit source states. Acceptable; not on the latency path. |
| `src/components/GestureChip.jsx`, `GestureGuide.jsx` (+scss) | [PARTIAL] | Show gesture state; no cursor, no landmark overlay (D10). |
| `src/components/AgentTrace.jsx` (+scss) | [WORKING] | Live ReAct trace + approve/deny via `POST /api/agent/confirm`. |
| `src/components/MicIndicator.jsx` (+scss) | [WORKING] | Click-to-talk via `POST /api/listen` (exists because the socket is one-way). |
| `src/components/FaceAuthOverlay.jsx` (+scss), `BootSequence.jsx`, `FirstBootSequence.jsx`, `IntroductionCeremony.jsx`, `IdentityPrompt.jsx`, `LockdownOverlay.jsx`, `ScanlineTransition.jsx`, `ScreenScanOverlay.jsx`, `UplinkOverlay.jsx`, `HudReticle.jsx`, `TypewriterText.jsx`, `ChatPanel.jsx`, `DataOverlay.jsx`, `ClockWidget.jsx`, `MapWidget.jsx`, `NotepadWidget.jsx`, `CalculatorWidget.jsx`, `BrowserWidget.jsx` (+ their `.scss`, `_loginTokens.scss`) | [WORKING] | Overlays and widgets, live-gated through the mock-WS browser gate. |
| `src/components/FaceScanOverlay.jsx` (+scss) | [PARTIAL] | Self-timed legacy overlay kept as fallback for the old frame; remove once `auth_face_*` is the only contract. |
| `src/components/StatusDisplay.jsx` | [DEAD] | Empty file, not imported. |
| `src/App.css`, `src/App.css.map` | [DEAD] | Compiled artefacts; `App.jsx` imports `App.scss`. |
| `src/NotchView.jsx`, `SidecarView.jsx` (+scss), `src/main.jsx`, `src/api.js`, `src/App.scss`, `src/index.css`, `src/fonts.css`, `src/assets/*` | [WORKING] | Electron secondary views, hash router, API base. |
| `electron/main.js`, `electron/preload.js`, `package.json`, `vite.config.js`, `eslint.config.js`, `index.html`, `build/icon.ico`, `public/**` | [PARTIAL] | Electron shell builds; no script starts backend + HUD together and the shell does not wait for the backend. |

### 1.6 Repo root

| File Path | State | Notes |
|---|---|---|
| `JARVIS_TRACKER.md`, `tracker.html`, `tools/build_tracker_html.py` | [WORKING] | The one status document; the generator refuses to build if a gate row belongs to no goal. Update in the same commit as the work. |
| `LIVE_GATE_CHECKLIST.md`, `LIVE_GATE_FINDINGS.md`, `JARVIS_MASTER_ROADMAP.md`, `JARVIS_MANUAL.md`, `AGENT-TOOLING-REFERENCE.md`, `CHANGELOG.md`, `ELECTRON_SHIP_PLAN.md`, `README.md` | [WORKING] | 192 hardware gate rows, ~137 never run. Code written this weekend does not tick them. |
| `tools/ensure_ollama.ps1`, `tools/install_ollama_task.ps1` | [WORKING] | Idempotent ollama bring-up; reuse from the launcher. |
| `.gitignore`, `.gitattributes`, `.cursorrules`, `.vscode/settings.json`, `.claude/settings.local.json` | [WORKING] | Add `repomix-output.xml` to `.gitignore`. |

---

## 2. Real-Time Multimodal Architecture & Event Bus

### 2.1 Process / thread / async boundaries

| ID | Process | Entrypoint | Owns | Threads inside |
|---|---|---|---|---|
| P0 | Supervisor | `watchdog.py` | Spawns/respawns P1, health-probes `/health`, ensures ollama, optional HUD child | 1 + control HTTP server |
| P1 | Core | `uvicorn main:app` (one worker, one asyncio loop) | EventBus, Orchestrator, VoiceSession FSM, Brain, ActionEngine, WS hub, REST, memory, governor | `audio-in` (PortAudio callback) · `kws` (vosk + AEC + VAD) · `tts-play` · default executor (LLM/STT/tool I/O) · `p2-bridge` (drains the perception queue) · `presence-probe` · `scheduler` |
| P2 | Perception | `perception_worker.py` via `multiprocessing.get_context("spawn")` | The camera, MediaPipe hands, YuNet/SFace, motion, gesture engine, pointer `SendInput`, YOLO presence; children P4 | capture reader + main loop |
| P3 | HUD | Electron (`electron/main.js`) or Vite dev | React/SCSS render, one WS client | — |
| P4 | Overlays | `cursor_overlay.py`, `lock_overlay.py` | Click-through halo/toasts, soft-lock barrier | tkinter loop |
| X | External | ollama (logon task), Render cloud gateway, Telegram | — | — |

Rules that hold everywhere:

1. **The loop never blocks.** Anything that can take > 5 ms off-loop goes through `asyncio.to_thread` or a dedicated thread. No `Thread.join`, `Queue.get`, `requests`, `cv2`, `pyautogui`, file or SQLite call directly in a coroutine.
2. **One owner per device.** Microphone → `AudioHub`. Speakers → `SpeechEngine` (SFX included). Camera → P2. OS cursor → `gesture_arbiter` (P2 gestures vs. P1 GUI automation). `ActionEngine` → one instance under `COMMAND_LOCK`.
3. **One mouth.** Only the Orchestrator grants the speech floor. `ProactiveAgent`, `OverwatchDaemon`, `RoutineEngine`, `owner_notify` and the worker publish stimuli; they do not call `speak_text`.
4. **Threads and P2 never touch asyncio objects.** They call `bus.publish_threadsafe(evt)` (thread) or put a dict on the `mp.Queue` (process).
5. **High-rate signals are state, not messages.** Cursor, audio level, detections and telemetry are *coalesced* (latest wins per `(type, source)`), flushed at ≤ 30 Hz. They never enter a FIFO.
6. **Stale beats wrong.** Every sensor reading carries a timestamp and readers apply a freshness bound (`vision_is_fresh` is the pattern). An absent reading is reported as absent.
7. **Every spoken line** passes `reasoning_guard.guard_spoken` and, if LLM-authored, the claims strippers in `brain.py`.

### 2.2 Data-flow diagram

```
 INPUTS                                 P1 CORE (asyncio loop)                               OUTPUTS
┌────────────────────┐   frames 20ms  ┌───────────────────────────────────────────────┐
│ Mic (PortAudio cb) ├───────────────►│ AudioHub ring ─► KWS(vosk grammar)+AEC+VAD    │
└────────────────────┘                │        │            │wake / stop / partial    │
                                      │        ▼            ▼                         │
┌────────────────────┐  shm frame     │  Utterance capture ─► stt_route ─► voice.final│
│ P2 PERCEPTION      ├───(seqlock)───►│  frame_bus (shm reader) ─► /api/camera/stream │
│  camera owner      │  mp.Queue evts │                                               │
│  MediaPipe hands   ├───────────────►│  p2-bridge ──► bus.publish_threadsafe         │
│  YuNet/SFace gate  │◄───────────────┤  control queue: demand / throttle / toggles   │
│  YOLO presence     │  mp.Value      │  arbiter.suspend_until (GUI automation)       │
│  gesture → SendInput (OS cursor)    │                                               │
└────────────────────┘                │   ┌───────────── EVENT BUS ──────────────┐    │
┌────────────────────┐ 1 Hz title/exe │   │ stimulus PriorityQueue (pri, seq)    │    │
│ ScreenContext      ├───────────────►│   │ coalesce table (latest-wins, 30 Hz)  │    │
│  fg window + frame │                │   │ subscriber queues (bounded)          │    │
└────────────────────┘                │   └───┬──────────────┬───────────────┬───┘    │
┌────────────────────┐ hud.command    │       ▼              ▼               ▼        │
│ HUD (WS client→srv)├───────────────►│  ORCHESTRATOR    WS HUB          JSONL log    │
└────────────────────┘                │  floor + policy  per-client queue             │
┌────────────────────┐ stimuli        │       │              │                        │
│ Governor 1 Hz      ├───────────────►│       ▼              └──────────────────────► HUD (P3)
│ Proactive rules    │                │  VoiceSession FSM                              state, levels,
│ Task queue/worker  │                │  OFFLINE→AUTH→STANDBY→LISTENING→THINKING       cursor, tools,
│ Telegram / bridge  │                │      →SPEAKING⇄INTERRUPTED→…                   gauges, alerts
└────────────────────┘                │       │                                        │
                                      │       ▼ (to_thread)                            │
                                      │  BRAIN: fast_path │ classify │ stream reply    │
                                      │        │ agent loop (tools, governed)          │
                                      │        ▼                                       │
                                      │  ActionEngine (COMMAND_LOCK) ─► controllers ──► OS · apps · files · TV/ADB
                                      │        │ ActionResult(verified, evidence)      │
                                      │        ▼                                       │
                                      │  SpeechEngine: sentence queue ► synth prefetch ► tts-play ─► speakers
                                      │        └─ reference PCM ─► AEC (closes the barge-in loop)
                                      └───────────────────────────────────────────────┘
        P0 watchdog ── spawn/respawn P1 ── GET /health (daemons, loop_lag_ms) ── ensure ollama
```

### 2.3 Event bus semantics (`modules/event_bus.py`)

| Aspect | Contract |
|---|---|
| Publish | `bus.publish(evt)` on the loop; `bus.publish_threadsafe(evt)` from any thread (wraps `loop.call_soon_threadsafe`). Both assign a process-wide monotonic `seq`. Never awaits a subscriber. |
| Subscribe | `bus.subscribe(pattern, handler, *, maxsize=256, overflow="drop_oldest")`; pattern is an exact type or a prefix (`"gesture.*"`). Each subscriber has its own bounded `asyncio.Queue` and worker task; a slow or raising subscriber cannot stall publishers or peers. Handler exceptions are logged and counted. |
| Coalesced types | `gesture.cursor`, `voice.level`, `speech.level`, `vision.detections`, `sys.telemetry`. Stored in a `{(type, source): evt}` slot; a 33 ms ticker delivers the latest. |
| Stimulus queue | Events with `priority ≤ PROACTIVE` that require a decision are also put on one `asyncio.PriorityQueue[(priority, seq, evt)]`. **The Orchestrator is its only consumer**, so all cross-modal decisions are serialised without locks. |
| TTL | `ttl_s` on the event; the Orchestrator drops expired stimuli (a "welcome back" that waited 40 s is not spoken). |
| Dedup | `dedup_key` + per-key cooldown held by the Orchestrator (replaces the private cooldown fields in `ProactiveAgent`). |

### 2.4 Proactive event loop — the Orchestrator

One coroutine, one decision at a time:

```
evt = await stimulus.get()
if expired(evt) or cooled_down(evt): continue
match policy(evt, voice_state, floor):
    PREEMPT -> speech.cancel_all(reason); floor.grant(evt)      # SAFETY, or USER over lower
    SPEAK   -> floor.grant(evt)                                 # floor free
    DEFER   -> requeue with (priority, seq); wait floor.released # within ttl
    SHOW    -> HUD only (toast/log), no speech
    DROP
```

| Priority | Examples | While user is LISTENING/THINKING | While JARVIS is SPEAKING | Floor free |
|---|---|---|---|---|
| 0 SAFETY | intruder confirmed, soft-lock, `stop` (voice/gesture/HUD) | PREEMPT | PREEMPT | SPEAK |
| 1 USER | `voice.final`, `hud.command`, remote command | — | PREEMPT if barge-in, else queue | handle |
| 2 CONFIRM | CONFIRM-tier tool read-back, re-ask | SPEAK (it is the turn) | DEFER | SPEAK |
| 3 TASK | tool/worker completion | SHOW | DEFER (ttl 60 s) | SPEAK |
| 4 PROACTIVE | presence greeting, calendar reminder, CPU/RAM threshold | SHOW | DEFER (ttl 30 s) | SPEAK |
| 5 AMBIENT | telemetry, levels, cursor | — (coalesced, HUD only) | — | — |

`VoiceSession` states and their legacy HUD `status` (kept on the wire during migration):

| State | Legacy `status` | Entered on | Sensor demand it sets |
|---|---|---|---|
| `OFFLINE` | `offline` | boot, session timeout | KWS on; vision `IDLE`; screen `OFF` |
| `AUTH` | `security_locked`, `auth_face_*`, `security_listening` | wake phrase | vision `ACTIVE` |
| `BOOTING` | `booting`, `waking` | identity resolved | — |
| `STANDBY` | `online` | briefing done / turn finished | KWS on; vision `WATCH`; screen `IDLE` |
| `LISTENING` | `listening` | name called, follow-up window, click-to-talk | capture + partial STT |
| `THINKING` | `processing_llm`, `searching` | `voice.final` | screen `WATCH` |
| `EXECUTING` | `executing` | tool dispatched | gestures suspended if GUI automation |
| `SPEAKING` | `speaking` | first audio chunk queued | KWS in stop-phrase mode, AEC on |
| `INTERRUPTED` | `interrupted` (new) | barge-in | → `LISTENING` within 100 ms |
| `LOCKDOWN` | `security_override` | SAFETY stimulus | vision `ACTIVE` |

### 2.5 Latency budget (targets to **measure**, not assume)

The owner's speech pattern fixes end-of-utterance silence at 2.5 s (F-33). "Voice-to-voice" is therefore defined as **endpoint decision → first audible sample**, and the budget is won by doing work *during* the pause, not by shortening it.

| Stage | Today | Target | Mechanism |
|---|---|---|---|
| Wake phrase end → `voice.wake` | 3–5 s window + cloud STT | ≤ 300 ms | Vosk grammar KWS on the hub stream |
| Mic open + calibration per turn | ≥ 0.5 s | 0 | Mic never closes; noise floor tracked continuously |
| Endpoint → transcript | 0.5–7 s cloud | ≤ 400 ms | STT started on the provisional endpoint (700 ms silence), kept if no speech resumes |
| Transcript → first sentence text | two serial LLM calls, unstreamed | ≤ 500 ms | `fast_path` first; classify + reply speculatively on the provisional transcript; token streaming |
| Sentence text → first audio | full-file synth + file I/O | ≤ 350 ms | in-memory synth, first clause split, prefetch N+1 |
| Inter-sentence gap | ≥ 700 ms | ≤ 80 ms | no per-sentence lead-in or tail sleep |
| Stop phrase / palm → silence | impossible | ≤ 150 ms | KWS during playback + 10 ms stop poll + generation counter |
| Barge-in → HUD `INTERRUPTED` | — | ≤ 100 ms | `speech.interrupted` on the bus |
| Gesture frame → HUD cursor | — | ≤ 50 ms | coalesced `gesture.cursor` at 30 Hz |
| Event-loop lag p99 | 0.66 s worst (measured) | ≤ 50 ms | vision out of process; no sync joins |

Speculative work is text-only: **no tool executes and nothing is spoken until the endpoint is confirmed.**

### 2.6 Hardware throttling (17 GB, CPU-only)

| Daemon | OFF | IDLE | WATCH | ACTIVE |
|---|---|---|---|---|
| Hands (MediaPipe) | 0 | 2 fps (locked) | 9 fps scan | camera rate (≤ 30) |
| Face gate (SFace) | 0 | every 1.0 s | every 1.0 s | 0.5 s (locked) / 1.5 s (engaged) |
| Presence (YOLOv8n @320) | 0 | every 15 s | every 6 s | every 2 s (AUTH / LOCKDOWN) |
| Screen context | 0 | title only, 1 Hz | title + cached frame on change | frame every 2 s |
| KWS (vosk) | 0 | always (≈ 1 core-% on 16 kHz) | — | stop-phrase grammar during SPEAKING |

Governor (1 Hz, `psutil`): CPU ≥ 85 % or loop lag ≥ 100 ms for 3 samples → `throttle(0.5)` on vision daemons and screen `OFF`; RAM available < `ram_budget` floor → refuse local model load (existing rule); recovery after 10 clean samples. Decisions are published as `sys.alert` so the HUD shows *why* a sensor slowed.

### 2.7 IPC contracts

| Link | Transport | Payload |
|---|---|---|
| P1 → HUD | WS `/ws`, JSON text | `JarvisEvent.to_wire()` (§3). Server sends `sys.hello` with a state snapshot first, then events. Client detects gaps by `seq` and re-requests a snapshot. |
| HUD → P1 | same socket | `{"ev":"hud.command","p":{"cmd":…,"args":{…}}}`; `cmd ∈ {stop, listen, text, confirm, deny, set_gestures, set_auto_lock, open_widget, close_widget, snapshot, ping}`. Origin-checked like the REST POSTs (`modules/local_origin.py`). |
| P1 ↔ HUD | REST (unchanged) | `/api/listen`, `/api/backdoor`, `/api/agent/confirm`, `/api/tasks*`, `/api/vision/state`, `/api/gesture/state`, `/api/camera/stream`, `/api/telemetry`, `/health` |
| P2 → P1 frames | `multiprocessing.shared_memory`, name `jarvis_frame_v1` | 32-byte header `struct "<QdIIII"` = `seq, mono_ts, w, h, c, nbytes`, then BGR `uint8` (capacity 1280×720×3). Seqlock: writer makes `seq` odd, copies, makes it even; reader retries (≤ 3) unless `seq` is equal and even before and after its copy. |
| P2 → P1 events | `mp.Queue(maxsize=256)` | `JarvisEvent.model_dump()` dicts; on `queue.Full` P2 drops coalescable types and counts the drop. |
| P1 → P2 control | `mp.Queue(maxsize=32)` | `{"cmd": "set_demand"\|"throttle"\|"set_gestures"\|"set_auto_lock"\|"shutdown", "value": …}` |
| P1 → P2 arbiter | `mp.Value('d')` | `suspend_until` as `time.monotonic()` seconds (system-wide on Windows) + `mp.Value('i')` reason code |
| P2 → P4 | stdin JSONL (unchanged) | gesture frame dict (`gesture_daemon._feed_cursor_overlay`) |
| P0 → P1 | process spawn + `GET /health` every 5 s | restart after 3 consecutive failures or `loop_lag_ms > 2000` |

### 2.8 Lifecycle

**Startup (P1 lifespan, in order):** `utf8_stdout` → settings → logger → `boot_preflight` (existing, off-loop) → EventBus → WS hub → governor → AudioHub → SpeechEngine → supervisor → Orchestrator → perception (process or thread fallback) → screen context → proactive rules → routines / worker (sharing the **single** engine) → remote door (bridge **or** Telegram, never both) → VoiceSession → publish `sys.hello`.
**Shutdown (reverse, each step bounded to 3 s):** set `is_shutting_down` → stop VoiceSession → cancel speech → remote doors → supervisor stops restarting → `shutdown` to P2 then `join(3)` then `terminate()` → stop thread daemons and `join` → cancel and gather adopted tasks → close AudioHub → unlink shared memory.
**Failure:** every daemon heartbeats; supervisor restarts on crash **or** stale heartbeat with capped exponential backoff and the existing restart-credit decay; after the cap it publishes `sys.alert` and notifies the owner (existing behaviour). P2 death falls back to thread mode after 3 respawns.

---

## 3. Strict Shared Schemas & IPC Contracts (copy-ready Python)

Create exactly these three files. `pydantic 2.13` and `pydantic-settings 2.14` are already pinned; **add no dependency**.

### 3.1 `jarvis-backend/modules/contracts.py`

```python
"""contracts.py — the only data shapes that cross a module, thread, process or socket."""
from __future__ import annotations

import abc
import threading
import time
import uuid
from enum import Enum, IntEnum
from typing import Any, Callable, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

SCHEMA_VERSION = 1


# ── Envelope ────────────────────────────────────────────────────────────────
class Priority(IntEnum):
    SAFETY = 0      # intruder, lock, stop / barge-in
    USER = 1        # speech, HUD command, remote command
    CONFIRM = 2     # CONFIRM-tier read-back
    TASK = 3        # tool / worker completion
    PROACTIVE = 4   # greeting, reminder, threshold
    AMBIENT = 5     # telemetry, levels, cursor (coalesced, never spoken)


class Source(str, Enum):
    VOICE = "voice"; VISION = "vision"; GESTURE = "gesture"; SCREEN = "screen"
    HUD = "hud"; BRAIN = "brain"; TOOL = "tool"; MEMORY = "memory"
    SYSTEM = "system"; REMOTE = "remote"


class Ev(str, Enum):
    # voice in
    VOICE_STATE = "voice.state"; VOICE_WAKE = "voice.wake"
    VOICE_PARTIAL = "voice.partial"; VOICE_FINAL = "voice.final"
    VOICE_LEVEL = "voice.level"; VOICE_LATENCY = "voice.latency"
    # speech out
    SPEECH_START = "speech.start"; SPEECH_SENTENCE = "speech.sentence"
    SPEECH_LEVEL = "speech.level"; SPEECH_END = "speech.end"
    SPEECH_INTERRUPTED = "speech.interrupted"
    # eyes
    GESTURE_STATE = "gesture.state"; GESTURE_CURSOR = "gesture.cursor"
    GESTURE_INTENT = "gesture.intent"
    VISION_PRESENCE = "vision.presence"; VISION_DETECTIONS = "vision.detections"
    VISION_AUTH = "vision.auth"; VISION_STRANGER = "vision.stranger"
    SCREEN_CONTEXT = "screen.context"
    # mind / hands
    TOOL_START = "tool.start"; TOOL_RESULT = "tool.result"
    AGENT_STEP = "agent.step"; AGENT_CONFIRM = "agent.confirm"; AGENT_PARKED = "agent.parked"
    MEMORY_WRITE = "memory.write"; STIMULUS = "brain.stimulus"
    # face
    HUD_STATE = "hud.state"; HUD_COMMAND = "hud.command"
    # system
    SYS_HELLO = "sys.hello"; SYS_TELEMETRY = "sys.telemetry"
    SYS_DAEMON = "sys.daemon"; SYS_ALERT = "sys.alert"


COALESCED: frozenset[Ev] = frozenset({
    Ev.GESTURE_CURSOR, Ev.VOICE_LEVEL, Ev.SPEECH_LEVEL,
    Ev.VISION_DETECTIONS, Ev.SYS_TELEMETRY,
})

#: New event type -> the `type` value the pre-bus HUD already switches on.
LEGACY_TYPE: dict[Ev, str] = {
    Ev.GESTURE_STATE: "gesture_state", Ev.AGENT_STEP: "agent_step",
    Ev.AGENT_CONFIRM: "agent_confirm", Ev.AGENT_PARKED: "agent_parked",
    Ev.HUD_STATE: "ui_state",
}


class JarvisEvent(BaseModel):
    """The one packet on the bus, the perception queue and the WebSocket."""
    model_config = ConfigDict(frozen=True, extra="forbid")

    v: int = SCHEMA_VERSION
    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])
    seq: int = 0                       # assigned by EventBus.publish, monotonic per process
    ts: float = Field(default_factory=time.time)        # wall clock, display only
    mono: float = Field(default_factory=time.monotonic)  # ordering and latency maths
    type: Ev
    source: Source
    priority: Priority = Priority.AMBIENT
    corr: Optional[str] = None         # utterance / turn / trace id that ties events together
    ttl_s: Optional[float] = None      # stimulus is dropped when older than this
    dedup_key: Optional[str] = None
    payload: dict[str, Any] = Field(default_factory=dict)

    def expired(self, now: Optional[float] = None) -> bool:
        if self.ttl_s is None:
            return False
        now = time.monotonic() if now is None else now
        return (now - self.mono) > self.ttl_s

    def to_wire(self) -> dict[str, Any]:
        """Envelope under short keys plus flattened legacy keys, so the old HUD
        handler (`data.type` / `data.status` / `data.message`) keeps working."""
        wire: dict[str, Any] = {
            "v": self.v, "ev": self.type.value, "id": self.id, "seq": self.seq,
            "ts": self.ts, "src": self.source.value, "pri": int(self.priority),
            "corr": self.corr, "p": self.payload,
        }
        legacy = dict(self.payload.get("legacy") or {})
        if self.type in LEGACY_TYPE:
            legacy.setdefault("type", LEGACY_TYPE[self.type])
            for key, value in self.payload.items():
                if key != "legacy":
                    legacy.setdefault(key, value)
        for key, value in legacy.items():
            wire.setdefault(key, value)
        return wire


def make_event(type: Ev, source: Source, payload: BaseModel | dict[str, Any] | None = None, *,
               priority: Priority = Priority.AMBIENT, corr: str | None = None,
               ttl_s: float | None = None, dedup_key: str | None = None) -> JarvisEvent:
    body = payload.model_dump(mode="json") if isinstance(payload, BaseModel) else dict(payload or {})
    return JarvisEvent(type=type, source=source, payload=body, priority=priority,
                       corr=corr, ttl_s=ttl_s, dedup_key=dedup_key)


# ── Payloads (validate with these before make_event) ────────────────────────
class VoiceState(str, Enum):
    OFFLINE = "OFFLINE"; AUTH = "AUTH"; BOOTING = "BOOTING"; STANDBY = "STANDBY"
    LISTENING = "LISTENING"; THINKING = "THINKING"; EXECUTING = "EXECUTING"
    SPEAKING = "SPEAKING"; INTERRUPTED = "INTERRUPTED"; LOCKDOWN = "LOCKDOWN"


class VoiceStatePayload(BaseModel):
    state: VoiceState
    prev: Optional[VoiceState] = None
    user: Optional[str] = None
    reason: str = ""
    legacy: dict[str, Any] = Field(default_factory=dict)   # {"status": "...", "message": "..."}


class TranscriptPayload(BaseModel):
    text: str
    final: bool
    engine: Literal["vosk", "cloud", "local", "text"] = "cloud"
    confidence: Optional[float] = None
    provisional: bool = False          # produced before the accessibility pause elapsed


class LevelPayload(BaseModel):
    rms: float = Field(ge=0.0, le=1.0)
    peak: float = Field(ge=0.0, le=1.0)
    bands: list[float] = Field(default_factory=list, max_length=16)   # 0..1, low -> high


class SpeechPayload(BaseModel):
    utterance_id: str
    text: str = ""
    index: int = 0                     # sentence index inside the utterance
    reason: Optional[Literal["voice", "gesture", "hud", "preempt", "shutdown", "error"]] = None
    spoken_chars: int = 0              # for speech.interrupted: how far playback got


class LatencyPayload(BaseModel):
    """All values in ms from the endpoint decision; None = stage not reached."""
    wake_ms: Optional[float] = None
    stt_ms: Optional[float] = None
    first_token_ms: Optional[float] = None
    first_sentence_ms: Optional[float] = None
    first_audio_ms: Optional[float] = None
    speculative_hit: bool = False


class GesturePose(str, Enum):
    NONE = "none"; POINT = "point"; PINCH = "pinch"; OPEN_PALM = "open_palm"
    FIST = "fist"; TWO_FINGER = "two_finger"


class GestureStatePayload(BaseModel):
    """Superset of the existing `gesture_state` dict (gesture_daemon.py:82-103)."""
    model_config = ConfigDict(extra="allow")
    state: Literal["starting", "locked", "idle", "active", "disabled",
                   "suspended", "denied", "camera_error"]
    pose: str = "none"
    engaged: bool = False
    owner: bool = False
    stranger: bool = False
    denied: bool = False
    locked: bool = False
    suspended: bool = False
    enabled: bool = True
    auto_lock: bool = True
    last_action: Optional[str] = None
    last_action_ts: float = 0.0


class GestureCursorPayload(BaseModel):
    x: float = Field(ge=0.0, le=1.0)   # normalised, mirrored to the user's view, origin top-left
    y: float = Field(ge=0.0, le=1.0)
    z: float = 0.0                     # relative depth, negative = towards the camera
    pose: GesturePose = GesturePose.NONE
    pinch: float = Field(default=0.0, ge=0.0, le=1.0)
    engaged: bool = False
    hand: Literal["Left", "Right"] = "Right"
    landmarks: Optional[list[tuple[float, float]]] = None   # 21 points, only in practice mode


class GestureIntentPayload(BaseModel):
    intent: Literal["click", "double_click", "right_click", "drag_start", "drag_end",
                    "scroll", "stop", "swipe_left", "swipe_right", "swipe_up",
                    "swipe_down", "dismiss", "summon"]
    target: Literal["os", "hud"] = "os"
    value: float = 0.0                 # scroll delta / swipe speed
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)


class Detection(BaseModel):
    label: str
    box: tuple[float, float, float, float]   # x, y, w, h normalised 0..1
    conf: float = Field(ge=0.0, le=1.0)
    identity: Optional[str] = None           # enrolled name, or None when unknown


class VisionDetectionsPayload(BaseModel):
    detections: list[Detection] = Field(default_factory=list)
    frame_w: int = 0
    frame_h: int = 0
    camera: Optional[str] = None


class VisionPresencePayload(BaseModel):
    event: Literal["arrived", "left", "identified", "unknown", "lost_camera"]
    identity: Optional[str] = None
    people: int = 0
    away_s: float = 0.0                # how long the desk was empty before `arrived`
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)


class ScreenContextPayload(BaseModel):
    title: str
    exe: str
    pid: int = 0
    dwell_s: float = 0.0
    frame_age_s: Optional[float] = None      # None = no cached frame (excluded / cold)
    frame_hash: Optional[str] = None
    excluded: bool = False                   # privacy list matched; nothing was captured


class HudCommandPayload(BaseModel):
    cmd: Literal["stop", "listen", "text", "confirm", "deny", "set_gestures",
                 "set_auto_lock", "open_widget", "close_widget", "snapshot", "ping"]
    args: dict[str, Any] = Field(default_factory=dict)


class AlertPayload(BaseModel):
    level: Literal["info", "warn", "critical"]
    title: str
    message: str = ""
    speak: bool = False
    dismiss_after_s: Optional[float] = 8.0


class StimulusPayload(BaseModel):
    """What a proactive source hands the Orchestrator instead of speaking."""
    kind: str                          # "greeting" | "reminder" | "threshold" | "task_done" | ...
    say: Optional[str] = None          # ready-to-speak line, already persona-correct
    prompt: Optional[str] = None       # or: ask the brain to phrase it
    hud: Optional[AlertPayload] = None
    cooldown_s: float = 300.0


# ── Tools and actions ───────────────────────────────────────────────────────
Tier = Literal["AUTO", "CONFIRM", "BLOCK"]


class ToolDefinition(BaseModel):
    """Serializable view of `agent_tools.ToolEntry`. The registry stays the owner;
    this is what crosses the bus, the HUD and the MCP boundary."""
    model_config = ConfigDict(frozen=True)
    name: str
    description: str
    input_schema: dict[str, Any] = Field(default_factory=lambda: {"type": "object", "properties": {}})
    action_type: str
    tier: Tier
    aliases: tuple[str, ...] = ()
    category: Literal["os", "files", "web", "mail", "calendar", "tv", "memory",
                      "hud", "git", "media", "system", "partner", "mcp", "misc"] = "misc"
    read_only: bool = False
    parallel_safe: bool = False        # AUTO + read_only + network-bound + no shared state
    timeout_s: float = 30.0

    @property
    def definition(self) -> dict[str, Any]:
        return {"name": self.name, "description": self.description,
                "input_schema": self.input_schema}


Sentinel = Literal["GOVERNANCE_BLOCKED", "GOVERNANCE_CONFIRM", "TIER_BLOCKED",
                   "VALIDATION_ERROR", "ACCESS_DENIED"]
_SENTINEL_PREFIX: dict[str, Sentinel] = {
    "GOVERNANCE_BLOCKED:": "GOVERNANCE_BLOCKED", "GOVERNANCE_CONFIRM:": "GOVERNANCE_CONFIRM",
    "TIER_BLOCKED:": "TIER_BLOCKED", "Validation Error:": "VALIDATION_ERROR",
    "Access denied": "ACCESS_DENIED",
}


class ActionResult(BaseModel):
    ok: bool
    tool: str
    action_type: str
    output: str = ""                   # what the model / HUD may read
    data: Optional[dict[str, Any]] = None
    error: Optional[str] = None
    sentinel: Optional[Sentinel] = None
    denied: bool = False
    #: True only when the handler OBSERVED the effect (file exists, window focused,
    #: ADB returned state). Nothing unverified may be reported as done.
    verified: bool = False
    evidence: list[str] = Field(default_factory=list)
    spoken: Optional[str] = None       # brevity-filtered line; None = let the brain phrase it
    duration_ms: float = 0.0
    trace_id: Optional[str] = None

    @classmethod
    def from_engine_output(cls, raw: Any, *, tool: str, action_type: str,
                           duration_ms: float = 0.0, trace_id: str | None = None) -> "ActionResult":
        text = "" if raw is None else str(raw)
        for prefix, name in _SENTINEL_PREFIX.items():
            if text.startswith(prefix):
                return cls(ok=False, tool=tool, action_type=action_type, output=text,
                           error=text, sentinel=name, denied=name != "VALIDATION_ERROR",
                           duration_ms=duration_ms, trace_id=trace_id)
        return cls(ok=True, tool=tool, action_type=action_type, output=text,
                   duration_ms=duration_ms, trace_id=trace_id)


class ActionController(abc.ABC):
    """Base for every Hands controller (OS, TV, files, web, HUD)."""
    name: str = "controller"

    @abc.abstractmethod
    def tools(self) -> list[ToolDefinition]: ...

    @abc.abstractmethod
    async def execute(self, tool: str, arguments: dict[str, Any], *,
                      trace_id: str, user: str) -> ActionResult:
        """Never raises. Blocking work goes through asyncio.to_thread. The caller
        (ActionEngine) has already passed governance and holds COMMAND_LOCK."""

    async def health(self) -> "DaemonHealth":
        return DaemonHealth(name=self.name, state="running")


# ── Memory ──────────────────────────────────────────────────────────────────
class MemoryEntry(BaseModel):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    tier: Literal["working", "episodic", "semantic", "fact", "digest"]
    user: str = "KAUSTAV"
    role: Optional[Literal["user", "assistant", "system", "tool"]] = None
    content: str
    category: Optional[str] = None
    source: Literal["desk", "cloud", "agent", "sensor", "migration"] = "desk"
    created_ts: float = Field(default_factory=time.time)
    #: None = permanent. A claim that is only true for a while (location, mood,
    #: "is in a meeting") MUST carry an expiry.
    expires_ts: Optional[float] = None
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    sealed: bool = True                # encrypted at rest (memory_crypto)
    embedding_ref: Optional[str] = None

    def live(self, now: Optional[float] = None) -> bool:
        return self.expires_ts is None or (time.time() if now is None else now) < self.expires_ts


# ── Telemetry and daemon health ─────────────────────────────────────────────
class DemandTier(IntEnum):
    OFF = 0; IDLE = 1; WATCH = 2; ACTIVE = 3


class DaemonHealth(BaseModel):
    name: str
    state: Literal["stopped", "starting", "running", "degraded", "failed"] = "stopped"
    tier: DemandTier = DemandTier.OFF
    fps_target: float = 0.0
    fps_actual: float = 0.0
    throttle: float = 1.0
    last_beat_age_s: Optional[float] = None
    restarts: int = 0
    consecutive_errors: int = 0
    error: Optional[str] = None


class SystemTelemetry(BaseModel):
    """Superset of `sensors.get_system_telemetry()` — existing keys keep their names."""
    cpu_percent: float = 0.0
    cpu_per_core: list[float] = Field(default_factory=list)
    ram_percent: float = 0.0
    ram_used_gb: float = 0.0
    ram_total_gb: float = 0.0
    disk_percent: float = 0.0
    disk_free_gb: float = 0.0
    net_up_kbps: float = 0.0
    net_down_kbps: float = 0.0
    battery_percent: Optional[float] = None
    uptime_hours: float = 0.0
    proc_rss_mb: float = 0.0
    loop_lag_ms: float = 0.0
    status: Literal["NOMINAL", "ELEVATED", "CRITICAL", "OFFLINE"] = "NOMINAL"
    daemons: dict[str, DaemonHealth] = Field(default_factory=dict)
    ts: float = Field(default_factory=time.time)


# ── Sensor daemon base ──────────────────────────────────────────────────────
class SensorDaemon(abc.ABC):
    """Thread-hosted sensor with tiered pacing, throttling, heartbeat and backoff.

    Subclasses implement _setup / _tick / _teardown only. `_tick` does ONE unit of
    work (one frame, one sample) and may raise; the base owns pacing and recovery.
    `publish` must be thread-safe (EventBus.publish_threadsafe, or a queue put).
    """
    name: str = "sensor"
    TIER_FPS: dict[DemandTier, float] = {
        DemandTier.OFF: 0.0, DemandTier.IDLE: 1.0, DemandTier.WATCH: 5.0, DemandTier.ACTIVE: 30.0}
    MAX_CONSECUTIVE_ERRORS = 5
    BACKOFF_S: tuple[float, ...] = (1.0, 2.0, 5.0, 10.0, 30.0)   # per consecutive error; harnesses set (0.0,)
    BEAT_EVERY_S = 2.0

    def __init__(self, publish: Callable[[JarvisEvent], None], *,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._publish = publish
        self._clock = clock
        self._tier = DemandTier.IDLE
        self._throttle = 1.0
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._state = "stopped"
        self._last_beat = 0.0
        self._last_pub_beat = 0.0
        self._errors = 0
        self._restarts = 0
        self._error: Optional[str] = None
        self._ticks = 0
        self._fps_t0 = clock()
        self._fps = 0.0

    # lifecycle -------------------------------------------------------------
    def start(self) -> None:
        """Idempotent. Restarts the thread if a previous one died."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            if self._thread is not None:
                self._restarts += 1
            self._errors = 0
            self._error = None
            self._stop.clear()
            self._state = "starting"
            self._thread = threading.Thread(target=self._run, name=f"sensor:{self.name}", daemon=True)
            self._thread.start()

    def stop(self, timeout: float = 3.0) -> None:
        self._stop.set()
        self._wake.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=timeout)
        self._state = "stopped"

    def set_demand(self, tier: DemandTier, reason: str = "") -> None:
        self._tier = tier
        self._wake.set()               # leave an OFF/IDLE sleep immediately

    def throttle(self, factor: float) -> None:
        """Governor hook: 1.0 = full rate, 0.5 = half, 0.0 = paused."""
        self._throttle = max(0.0, min(1.0, factor))

    def health(self) -> DaemonHealth:
        now = self._clock()
        alive = self._thread is not None and self._thread.is_alive()
        return DaemonHealth(
            name=self.name, state=self._state if alive else ("failed" if self._error else "stopped"),
            tier=self._tier, fps_target=self._target_fps(), fps_actual=round(self._fps, 1),
            throttle=self._throttle,
            last_beat_age_s=(now - self._last_beat) if self._last_beat else None,
            restarts=self._restarts, consecutive_errors=self._errors, error=self._error)

    # subclass surface ------------------------------------------------------
    @abc.abstractmethod
    def _setup(self) -> None: ...
    @abc.abstractmethod
    def _tick(self) -> None: ...
    @abc.abstractmethod
    def _teardown(self) -> None: ...

    # internals -------------------------------------------------------------
    def _target_fps(self) -> float:
        return self.TIER_FPS.get(self._tier, 0.0) * self._throttle

    def _run(self) -> None:
        try:
            self._setup()
            self._state = "running"
            while not self._stop.is_set():
                fps = self._target_fps()
                if fps <= 0.0:
                    self._beat()
                    self._wake.wait(timeout=0.5)
                    self._wake.clear()
                    continue
                started = self._clock()
                try:
                    self._tick()
                    self._errors = 0
                    self._error = None
                    self._state = "running"
                except Exception as exc:              # noqa: BLE001 — the loop must outlive it
                    self._errors += 1
                    self._error = f"{type(exc).__name__}: {exc}"
                    self._state = "degraded"
                    if self._errors >= self.MAX_CONSECUTIVE_ERRORS:
                        self._state = "failed"
                        self._beat(force=True)
                        return                        # supervisor decides whether to restart
                    self._stop.wait(self.BACKOFF_S[min(self._errors, len(self.BACKOFF_S)) - 1])
                self._ticks += 1
                self._beat()
                remaining = (1.0 / fps) - (self._clock() - started)
                if remaining > 0:
                    self._wake.wait(timeout=remaining)
                    self._wake.clear()
        except Exception as exc:                       # noqa: BLE001 — setup failure
            self._error = f"{type(exc).__name__}: {exc}"
            self._state = "failed"
        finally:
            try:
                self._teardown()
            except Exception:                          # noqa: BLE001
                pass
            self._beat(force=True)

    def _beat(self, force: bool = False) -> None:
        now = self._clock()
        self._last_beat = now
        if now - self._fps_t0 >= 1.0:
            self._fps = self._ticks / (now - self._fps_t0)
            self._ticks, self._fps_t0 = 0, now
        if force or now - self._last_pub_beat >= self.BEAT_EVERY_S:
            self._last_pub_beat = now
            self._publish(make_event(Ev.SYS_DAEMON, Source.SYSTEM, self.health()))
```

### 3.2 `jarvis-backend/modules/config.py`

```python
"""config.py — one typed view of .env. New code reads settings; it never calls os.getenv."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent      # every path anchors here, never on cwd


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=str(BACKEND_DIR / ".env"), extra="ignore",
                                      case_sensitive=False)

    # server
    jarvis_host: str = "127.0.0.1"
    jarvis_port: int = 8000
    # voice — the three STT timings are accessibility floors (F-33). Do not lower the defaults.
    jarvis_stt_pause_s: float = Field(2.5, ge=1.5)
    jarvis_stt_phrase_limit_s: float = Field(30.0, ge=10.0)
    jarvis_stt_start_timeout_s: float = Field(12.0, ge=5.0)
    jarvis_stt_provisional_s: float = Field(0.7, ge=0.3)   # silence that starts speculative work
    jarvis_kws: bool = True
    jarvis_kws_wake: str = "wake up,hey jarvis,hello jarvis,jarvis"
    jarvis_kws_stop: str = "jarvis stop,stop,quiet,enough,silence,cancel"
    jarvis_barge_in: bool = True
    jarvis_aec: bool = True
    jarvis_speculative: bool = False
    jarvis_tts_voice: str = "en-GB-RyanNeural"
    jarvis_audio_in_device: str = ""                       # empty = system default
    # eyes
    jarvis_cam_sources: str = ""
    jarvis_cam: str = "0"
    jarvis_gesture: bool = True
    jarvis_ambient_vision: bool = True
    jarvis_perception_proc: bool = False                   # True = P2 process, False = thread fallback
    jarvis_gesture_target: str = "os"                      # "os" | "hud"
    jarvis_auto_lock: bool = True
    jarvis_lock_after: float = 60.0
    jarvis_never_lock: bool = False
    # context
    jarvis_screen_context: bool = True
    jarvis_screen_exclude: str = "password,keepass,bitwarden,1password,incognito,inprivate,bank"
    # proactive
    jarvis_greet_after_s: float = 600.0
    jarvis_greet_cooldown_s: float = 1800.0
    # hands
    jarvis_tv_ip: str = ""                                 # no default: an absent TV is absent
    jarvis_city: str = ""
    # governor
    jarvis_cpu_high: float = 85.0
    jarvis_loop_lag_high_ms: float = 100.0
    # logging
    jarvis_log_dir: str = str(BACKEND_DIR / "logs")
    jarvis_log_jsonl: bool = True

    def csv(self, name: str) -> list[str]:
        return [part.strip() for part in str(getattr(self, name)).split(",") if part.strip()]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
```

### 3.3 `jarvis-backend/modules/jlog.py`

```python
"""jlog.py — one logging signature. Keeps the `[TAG] message` stdout format the
live-gate log greps depend on, and adds a JSONL file for latency and soak analysis."""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

import modules.utf8_stdout  # noqa: F401  — a log character must not abort an operation

_lock = threading.Lock()
_file = None
_day = ""


def _sink():
    global _file, _day
    from modules.config import get_settings
    cfg = get_settings()
    if not cfg.jarvis_log_jsonl:
        return None
    day = time.strftime("%Y%m%d")
    if _file is None or day != _day:
        Path(cfg.jarvis_log_dir).mkdir(parents=True, exist_ok=True)
        if _file is not None:
            _file.close()
        _file = open(Path(cfg.jarvis_log_dir) / f"jarvis-{day}.jsonl", "a", encoding="utf-8")
        _day = day
    return _file


class Logger:
    __slots__ = ("tag",)

    def __init__(self, tag: str) -> None:
        self.tag = tag.upper()

    def _emit(self, level: str, msg: str, kv: dict[str, Any]) -> None:
        tail = (" " + " ".join(f"{k}={v}" for k, v in kv.items())) if kv else ""
        mark = "" if level == "info" else f" {level.upper()}:"
        print(f"[{self.tag}]{mark} {msg}{tail}", flush=True)
        try:
            with _lock:
                sink = _sink()
                if sink is not None:
                    sink.write(json.dumps({"t": round(time.time(), 3), "lvl": level, "tag": self.tag,
                                           "msg": msg, **kv}, default=str) + "\n")
                    sink.flush()
        except Exception:                                  # noqa: BLE001 — logging never raises
            pass

    def info(self, msg: str, **kv: Any) -> None: self._emit("info", msg, kv)
    def warn(self, msg: str, **kv: Any) -> None: self._emit("warn", msg, kv)
    def error(self, msg: str, **kv: Any) -> None: self._emit("error", msg, kv)


def get_logger(tag: str) -> Logger:
    return Logger(tag)
```

### 3.4 Interfaces every module must implement against

```python
# modules/event_bus.py
class EventBus:
    def __init__(self, loop: asyncio.AbstractEventLoop) -> None: ...
    def publish(self, evt: JarvisEvent) -> JarvisEvent: ...            # loop thread; returns evt with seq
    def publish_threadsafe(self, evt: JarvisEvent) -> None: ...        # any thread
    def subscribe(self, pattern: str, handler: Callable[[JarvisEvent], Awaitable[None]], *,
                  name: str, maxsize: int = 256,
                  overflow: Literal["drop_oldest", "drop_new"] = "drop_oldest") -> Callable[[], None]: ...
    async def next_stimulus(self) -> JarvisEvent: ...                  # Orchestrator only
    def snapshot(self) -> dict[str, dict]: ...                         # last event per coalesced/state type
    def stats(self) -> dict[str, int]: ...                             # published, dropped, handler_errors
    async def close(self) -> None: ...
def get_bus() -> EventBus: ...                                         # set once in lifespan

# socket_manager.py — existing names keep their signatures
def set_app_loop(loop) -> None: ...
def register_client(ws) -> None: ...            # creates the client's queue + writer task
def unregister_client(ws) -> None: ...
async def send_ui_update(payload: dict) -> None: ...   # legacy dict -> wrapped as HUD_STATE/voice.state
def schedule_ui_update(payload: dict) -> None: ...     # thread-safe
async def broadcast(evt: JarvisEvent) -> None: ...     # new

# speaker.py — existing public names preserved
async def speak_text(text: str, *, priority: Priority = Priority.USER,
                     utterance_id: str | None = None) -> None: ...
async def speak_stream(sentences: AsyncIterator[str], *, priority: Priority = Priority.USER,
                       utterance_id: str | None = None) -> str: ...   # returns what was actually spoken
def stop_audio(reason: str = "voice") -> None: ...                    # cancel_all, thread-safe, idempotent
is_system_speaking: bool                                              # kept; derived from engine state

# modules/audio_hub.py
class AudioHub:                         # 16 kHz mono int16, 20 ms frames
    def start(self) -> None: ...
    def stop(self) -> None: ...
    def tap(self, name: str, maxframes: int = 500) -> "queue.Queue[np.ndarray]": ...   # bounded, drop-oldest
    def untap(self, name: str) -> None: ...
    def recent(self, seconds: float) -> np.ndarray: ...                # pre-roll from the ring
    def noise_floor(self) -> float: ...

# modules/orchestrator.py
class Orchestrator:
    async def run(self) -> None: ...                                   # the single stimulus consumer
    def voice_state(self) -> VoiceState: ...
    async def set_voice_state(self, state: VoiceState, *, reason: str = "", user: str | None = None,
                              legacy: dict | None = None) -> None: ...
    async def request_floor(self, evt: JarvisEvent) -> bool: ...
    def release_floor(self, utterance_id: str) -> None: ...
```

### 3.5 Conventions that are part of the contract

| Rule | Detail |
|---|---|
| Harness | One self-running `jarvis-backend/test_<name>.py` per WP. No pytest. Last line `N/N passed.`; exit code non-zero on any failure. The runner **discovers** `test_*.py` and parses that line — a harness that prints another shape scores 0 checks and counts as broken. No network, mic, camera or speakers: inject fakes. |
| Suite | `cd jarvis-backend; .\venv\Scripts\python.exe run_harnesses.py` (venv interpreter only; system Python fakes failures). Must be green before every commit. |
| Structural pins | New LLM-text function → add it to the inventory in `test_claims_guard.py`. New model id → resolve through `llm_router`, never a literal. New `os.getenv` in new code → use `get_settings()`. |
| Paths | Anchor on `BACKEND_DIR`; never on the working directory. Camera frames, face crops and screen captures stay in memory. |
| Flags | Every behavioural change ships behind a settings flag with the old path intact until its MCU verification has been run on the hardware. |
| Compatibility | Legacy HUD frames and REST routes stay until WP-4.2 lands; `to_wire()` carries both shapes in one frame. |
| Governance | Tools run only through `ActionEngine` → `governance_manager`. Speculative and proactive paths are text-only. CONFIRM is read back verbatim. |
| Truthfulness | `ActionResult.verified` gates any "done" phrasing. A sensor that is stale or off is reported as off. |
| Tracker | Update `JARVIS_TRACKER.md` in the same commit; rebuild `tracker.html` with `tools/build_tracker_html.py` (it refuses ungrouped rows). |
| Deploy | A push touching `jarvis-backend/` redeploys the Render gateway. Do not edit `cloud_gateway.py`; read `/health` after pushing. |
| Git | Commit messages via `git commit -F <file>`. Never commit `.env`, `KEys.txt`, `repomix-output.xml`, logs or captures. |

---

## 4. Weekend Sprint Roadmap

A weekend delivers the code, its harnesses and one live MCU verification per package. It does **not** tick the 192 hardware gate rows or the 7-day soak in `JARVIS_TRACKER.md` §0.5; those stay owed, and WP-4.8 records exactly which new rows were added.

| Phase | Goal | Packages | Exit criterion |
|---|---|---|---|
| **1 · Core Nervous System** (Sat AM) | One bus, one envelope, a two-way socket, supervised daemons, measured loop | WP-1.1 … WP-1.9 | Suite green; HUD shows live CPU/RAM from `sys.telemetry`; `hud.command{stop}` reaches the backend; no sync join on the loop |
| **2 · The Voice & The Mind** (Sat PM – Sun AM) | Mic never closes, wake in ≤ 300 ms, speech that can be interrupted, streamed replies, voice loop independent of the HUD | WP-2.1 … WP-2.10 | With the HUD closed: "hey Jarvis" wakes him. Mid-sentence "Jarvis, stop" silences him in ≤ 150 ms |
| **3 · The Eyes & The Hands** (Sun AM – PM) | Vision out of the API process, command gestures, HUD cursor, live screen context, typed action results | WP-3.1 … WP-3.6 | Open palm halts TTS; loop lag p99 ≤ 50 ms with hands at 30 fps; "what am I looking at" answers from the cached frame |
| **4 · Proactive Autonomy & Living HUD** (Sun PM) | Event-driven proactivity, reactive HUD, self-healing, one command to boot | WP-4.1 … WP-4.8 | Sit down after 10 min away → "Welcome back, Sir" within 3 s; kill P2 → restored in ≤ 10 s; `start_jarvis.ps1` brings everything up |

Dependency order: `1.1 → 1.2 → 1.3 → {1.4, 1.6, 1.8} → 1.5 → 1.7 → 1.9 → 2.1 → {2.2, 2.3, 2.4} → 2.5 → 2.6 → 2.7 → {2.8, 2.9, 2.10} → 3.1 → 3.2 → {3.3, 3.4} → 3.5 → 3.6 → 4.1 → 4.2 → {4.3, 4.4} → 4.5 → 4.6 → 4.7 → 4.8`. Braced sets are parallelisable across coding models (disjoint files).

Cut line if time runs out: WP-2.8 (speculation), WP-2.9 (memory adapter), WP-3.2 (perception process — thread mode remains), WP-4.4.

---

## 5. Atomic Work Packages

Each package: ≤ 3 source files plus its harness. "Neighbours" are the existing symbols it must call or keep working.

### Phase 1 — Core Nervous System

**WP-1.1 · Shared contracts**
- **Target files:** create `modules/contracts.py` (verbatim §3.1); create `test_contracts.py`.
- **Dependencies:** none.
- **Technical spec:** no imports beyond stdlib + pydantic; must import without cv2/torch/pygame. Harness covers: `to_wire()` for `GESTURE_STATE` yields both `ev:"gesture.state"` and `type:"gesture_state"` with flattened keys; `VoiceStatePayload.legacy` surfaces `status`/`message` at top level; `ActionResult.from_engine_output` maps all five sentinels in `agent_tools.SENTINELS`; `JarvisEvent.expired`; `SensorDaemon` with a fake clock: tier pacing, `throttle(0.5)` halves rate, 5 consecutive `_tick` errors → `failed` + `SYS_DAEMON` published, `start()` after death restarts and increments `restarts`, `stop()` returns within timeout.
- **MCU verification:** `.\venv\Scripts\python.exe test_contracts.py` → `N/N passed.`; `python -c "import modules.contracts"` completes in < 300 ms.

**WP-1.2 · Settings and logger**
- **Target files:** create `modules/config.py`, `modules/jlog.py` (§3.2, §3.3); create `test_config_log.py`.
- **Dependencies:** WP-1.1.
- **Technical spec:** `Settings` loads `.env` anchored on `BACKEND_DIR`; harness builds it with `_env_file=None` and overrides. Validation rejects `JARVIS_STT_PAUSE_S=0.5`. Logger: stdout line is exactly `[TAG] message k=v`; JSONL rotation by day; a failing sink never raises; emoji and `→` survive (cp1252 regression). Do not touch existing `print` call sites.
- **MCU verification:** harness green; `get_logger("VOICE").info("wake", ms=212)` prints `[VOICE] wake ms=212` and appends one JSON line under `logs/`.

**WP-1.3 · Async event bus**
- **Target files:** create `modules/event_bus.py`; create `test_event_bus.py`.
- **Dependencies:** WP-1.1, WP-1.2.
- **Technical spec:** implement §2.3 and the §3.4 signature. `publish` is sync and O(subscribers); seq from `itertools.count`. Subscriber worker tasks are held in a set (no dropped handles) and cancelled in `close()`. Coalescing ticker at 33 ms; state snapshot keeps the last `VOICE_STATE`, `GESTURE_STATE`, `SYS_TELEMETRY`, `SCREEN_CONTEXT`, `VISION_PRESENCE`. Stimulus rule: enqueue when `priority <= PROACTIVE` and type ∈ {`VOICE_FINAL`, `VOICE_WAKE`, `HUD_COMMAND`, `GESTURE_INTENT`, `VISION_PRESENCE`, `VISION_STRANGER`, `STIMULUS`, `SYS_ALERT`, `TOOL_RESULT`}. `publish_threadsafe` after loop close is a silent no-op.
- **MCU verification:** harness proves (a) a subscriber sleeping 1 s does not delay a second subscriber, (b) 10 000 `GESTURE_CURSOR` events in 1 s deliver ≤ 35, the last one intact, (c) stimulus order is `(priority, seq)`, (d) publishing from 8 threads loses nothing and seq is strictly increasing, (e) a raising handler increments `handler_errors` and keeps running.

**WP-1.4 · WebSocket hub with backpressure**
- **Target files:** modify `socket_manager.py`; create `test_ws_hub.py`. Neighbours: `main.websocket_endpoint`, `gesture_daemon._hud`, `macro_agent`, `agent_runner` (all call `schedule_ui_update` / `send_ui_update`).
- **Dependencies:** WP-1.3.
- **Technical spec:** keep the five existing function signatures. `register_client` creates `asyncio.Queue(maxsize=256)` and a writer task per socket; the writer is the **only** coroutine that calls `ws.send_json`. On a full queue drop the oldest coalescable frame, otherwise close the client with code 1013. `send_ui_update(dict)` wraps a legacy dict: `type=="gesture_state"` → `GESTURE_STATE`; `agent_*` → matching `Ev`; `type=="ui_state"` → `HUD_STATE`; a dict with `status` → `VOICE_STATE`-shaped legacy frame (`payload.legacy = dict`). Hub subscribes to the bus with pattern `*` and forwards everything except `VOICE_PARTIAL` when no client asked for captions. Never raises to callers.
- **MCU verification:** harness with fake sockets: one stalled client (never drains) does not delay a healthy one by > 5 ms over 1 000 frames; frames arrive in seq order; legacy dicts round-trip byte-compatible on `type`/`status`/`message`. Existing `test_hud_source_states.py` and `test_auth_status.py` stay green.

**WP-1.5 · Two-way `/ws` and HUD bus client**
- **Target files:** modify `main.py` (`_watch_for_disconnect:3180` → `_ws_reader`); create `jarvis-frontend/src/bus.js`; modify `jarvis-frontend/src/App.jsx` (socket section `:305-520` only).
- **Dependencies:** WP-1.4.
- **Technical spec:** `_ws_reader` keeps its disconnect duty, and additionally parses text frames, validates `HudCommandPayload`, enforces the `local_origin` check on the handshake `Origin`, rate-limits to 20 commands/s, and publishes `HUD_COMMAND` (priority USER; `stop` is SAFETY). On connect send `sys.hello` = `{snapshot: bus.snapshot(), server_seq, schema: 1}` **before** the weather await (move that await into a background task). `bus.js`: singleton with reconnect/backoff (reuse existing logic), `on(evPrefix, fn)`, `send(cmd, args)`, seq-gap detection → `send("snapshot")`. `App.jsx` routes `data.ev` frames to `bus.js` listeners first and falls through to the untouched legacy handler.
- **MCU verification:** with the backend running, in the HUD console `jarvisBus.send("ping")` logs a reply with round-trip < 20 ms; `jarvisBus.send("stop")` while he is speaking silences him (after WP-2.4); reloading the HUD restores state from `sys.hello` without waiting for the next event. `npm run build` passes; `test_frontend_api_base.py`, `test_hud_assets.py` green.

**WP-1.6 · Sensor governor and live telemetry**
- **Target files:** create `modules/governor.py`; modify `sensors.py`; create `test_governor.py`.
- **Dependencies:** WP-1.3.
- **Technical spec:** `sensors.get_system_telemetry()` returns the existing keys plus `SystemTelemetry` extras: non-blocking `psutil.cpu_percent(interval=None)` (prime once), `percpu`, net kbps from `net_io_counters` deltas, battery, process RSS; disk root from `os.environ["SystemDrive"]`; city from settings; `requests.get(..., timeout=5)`. `Governor` is an asyncio task at 1 Hz: samples telemetry in `to_thread`, measures `loop_lag_ms` as the overshoot of `asyncio.sleep(0.1)`, publishes `SYS_TELEMETRY` (coalesced), applies §2.6 rules through a registry of `SensorDaemon`s (`register(daemon)`), publishes `SYS_ALERT` on every throttle transition, and is the source for `/api/telemetry` and `/health.loop_lag_ms`.
- **MCU verification:** harness with fake samples: 3 samples at 90 % CPU → every registered daemon receives `throttle(0.5)` and one `SYS_ALERT`; 10 clean samples → `throttle(1.0)`. Live: run a CPU burner for 10 s and watch `[GOVERNOR] WARN: throttling vision cpu=…` in the log and the gauges move in the HUD (after WP-4.3).

**WP-1.7 · Heartbeat supervisor and lifecycle**
- **Target files:** modify `modules/daemon_supervisor.py`; modify `main.py` (`lifespan:982-1206` only); create `test_daemon_supervisor.py`.
- **Dependencies:** WP-1.3, WP-1.6.
- **Technical spec:** add `adopt_sensor(daemon: SensorDaemon)` and `adopt_thread(name, is_alive, restart, beat_age)`; a daemon is unhealthy when its task is done **or** its heartbeat age exceeds `3 × BEAT_EVERY_S`. Poll every 5 s. Keep cap, credit decay and owner alert. Publish `SYS_DAEMON` on every transition. In `lifespan`: delete the local `engine = ActionEngine()` at `:1090` and use the module-level engine (declare it before `lifespan` or reference via a getter); adopt ambient, gesture, presence, scheduler, governor; keep handles for every `create_task`; implement the §2.8 shutdown order including `ScheduleDaemon`, routines/overwatch tasks and the full-duplex engine.
- **MCU verification:** harness: a fake daemon that stops heartbeating is restarted within one poll; a cancelled task is not restarted; restart cap → exactly one owner alert. Live: `id(engine)` logged once at boot from both the worker and the request path is identical; Ctrl+C exits in ≤ 5 s with no "Task was destroyed but it is pending".

**WP-1.8 · Loop hygiene (verified bugs)**
- **Target files:** modify `main.py` (`:868`, `:970`, `:1017-1018`); modify `modules/stt_route.py` (`:66-69`); create `test_loop_hygiene.py`.
- **Dependencies:** WP-1.2.
- **Technical spec:** replace both `t.join(timeout=3.0)` with `await asyncio.to_thread(t.join, 3.0)` and give each producer a `threading.Event` it checks between sentences so a barge-in stops generation rather than abandoning it. `global_speak` stores its task in a module set with `add_done_callback(discard)` and logs exceptions. `stt_route`: one module-level `ThreadPoolExecutor(max_workers=2, thread_name_prefix="stt")`; on timeout call `future.cancel()` and return without waiting; set `recognizer.operation_timeout = cloud_timeout`.
- **MCU verification:** harness: with a recogniser stub that sleeps 30 s, `transcribe(cloud_timeout=1)` returns in < 1.5 s; an AST check asserts no `.join(` call sits directly in an `async def` in `main.py`. Live: `tools/catch_block.py` during a barge-in reports no stall > 100 ms.

**WP-1.9 · Orchestrator skeleton**
- **Target files:** create `modules/orchestrator.py`; modify `modules/owner_notify.py` (desk leg only); create `test_orchestrator.py`.
- **Dependencies:** WP-1.3, WP-1.7.
- **Technical spec:** implement §2.4 as a pure policy function `decide(evt, voice_state, floor_holder) -> Literal["PREEMPT","SPEAK","DEFER","SHOW","DROP"]` plus the consuming coroutine. Floor is a single holder record `{utterance_id, priority, since}`; released on `SPEECH_END`/`SPEECH_INTERRUPTED` or after a 60 s watchdog. Dedup via `dedup_key` + `cooldown_s`. Deferred stimuli sit in a heap and are re-evaluated on every floor release and every second. `owner_notify`'s desk leg publishes a `STIMULUS` instead of calling the speak callback; the phone leg is unchanged. Speaking goes through an injected `speak` coroutine (today `speaker.speak_text`).
- **MCU verification:** harness walks the whole §2.4 table: every (priority × state) cell returns the listed verdict; an expired stimulus is never spoken; two identical `dedup_key`s inside the cooldown speak once; a SAFETY stimulus during SPEAKING produces `cancel_all` before the new speech.

### Phase 2 — The Voice & The Mind

**WP-2.1 · AudioHub — one microphone owner**
- **Target files:** create `modules/audio_hub.py`; create `test_audio_hub.py`.
- **Dependencies:** WP-1.3.
- **Technical spec:** `sounddevice.InputStream(samplerate=16000, channels=1, dtype="int16", blocksize=320)`; the PortAudio callback only copies into a preallocated 30 s numpy ring and `put_nowait`s to taps (drop-oldest). Noise floor = EMA of RMS over non-speech frames. Publishes `VOICE_LEVEL` (coalesced; 8 log-spaced FFT bands) at 20 Hz. Device loss (`PortAudioError`, callback status) → close, retry with backoff 1→30 s, publish `SYS_ALERT`. Stream factory is injectable for the harness. Never imported by the perception process.
- **MCU verification:** harness with a synthetic stream: taps receive every frame in order; a full tap drops oldest without blocking the callback (< 1 ms); `recent(2.0)` returns exactly 32 000 samples. Live: unplug and replug the microphone → `[AUDIO] WARN: input lost` then `input restored` within 5 s, no restart.

**WP-2.2 · Keyword-spotting wake word**
- **Target files:** create `modules/wake_kws.py`; modify `wakeword.py`; create `test_wake_kws.py`. Neighbours: `modules/streaming_stt.StreamingSTT`, `modules/listen_request.ListenRequest`, `main._wake_word_for`.
- **Dependencies:** WP-2.1.
- **Technical spec:** `KeywordSpotter` runs on a hub tap in its own thread with a vosk `KaldiRecognizer(model, 16000, json.dumps(phrases + ["[unk]"]))`; two grammars (wake set, stop set) swapped by `set_mode("wake"|"stop")`. A hit requires the phrase in a **final or stable partial** (same partial for 2 consecutive results) and RMS above noise floor + 6 dB; refractory 1.5 s. Publishes `VOICE_WAKE {phrase, mode}`. `wakeword.wait_for_wake_word` / `wait_for_jarvis` become, when `settings.jarvis_kws`, a blocking wait on a `threading.Event` fed by the spotter (still honouring `should_abort`, `listen_request.consume()` and `is_shutting_down`) and return the same values as today; the legacy window loop remains for `JARVIS_KWS=0` or a missing model. The admin-override phrase is **not** in the grammar: on a `wake up` hit the caller records one utterance and judges it as before.
- **MCU verification:** harness feeds recorded-shape PCM through a fake recogniser: wake hit → event within one frame; `[unk]` never fires; refractory holds. Live: say "hey Jarvis" from 3 m → `[KWS] wake phrase="hey jarvis" ms=<300` and the HUD leaves standby in under half a second; 10 minutes of music/TV produce zero wakes.

**WP-2.3 · Streaming capture and STT on the hub**
- **Target files:** modify `recorder.py`; modify `modules/stt_route.py`; create `test_capture.py`. Neighbours: `modules/wake_engine.has_human_speech`, `modules/streaming_stt`.
- **Dependencies:** WP-2.1, WP-1.8.
- **Technical spec:** `listen_to_mic(status_callback)` keeps its return contract (`text | "UNKNOWN" | "TIMEOUT" | "ERROR"`) but reads hub frames: start-of-speech = 3 consecutive frames above noise floor + 9 dB (pre-roll 300 ms from the ring); end-of-speech = `jarvis_stt_pause_s` of silence; hard cap `jarvis_stt_phrase_limit_s`; start timeout `jarvis_stt_start_timeout_s`. No `sr.Microphone`, no per-turn calibration. While capturing, feed vosk and publish `VOICE_PARTIAL`; at `jarvis_stt_provisional_s` of silence publish a `provisional=True` partial. `stt_route.transcribe_pcm(pcm: bytes, sample_rate: int, *, tag)` is the new entry: ordered legs from settings; cloud legs resolve model ids through `llm_router`; the offline leg is the vosk final (replacing the unimportable `local_stt`). Returns `(text, engine)`; never raises. Keep the filler filter and every `[EARS]` log line.
- **MCU verification:** harness: a synthetic utterance with a 2.0 s internal gap is returned whole; 2.6 s of silence ends it; network-down stub → vosk leg answers. Live: speak a sentence with a deliberate 2 s pause mid-way — it arrives as one command; back-to-back turns show no "Adjusting for background noise" delay.

**WP-2.4 · SpeechEngine — streamed, cancellable TTS**
- **Target files:** modify `speaker.py`; modify `modules/sfx_manager.py`; create `test_speech_engine.py`. Neighbours: every `speaker.speak_text` caller, `test_speaker_errors.py`, `reasoning_guard.guard_spoken`.
- **Dependencies:** WP-1.3.
- **Technical spec:** keep every public name in `speaker.py`. Internals: a **generation counter**; `stop_audio()` increments it, clears the sentence queue and stops the mixer; anything synthesised or queued under an older generation is discarded, so nothing resurrects after a stop (D6). Pipeline: text → `guard_spoken` → split (first clause split at the first `,;:—` after ≥ 4 words to cut first-audio time) → synth task collects MP3 bytes from `edge_tts.Communicate(...).stream()` **in memory** → `tts-play` thread loads `io.BytesIO(mp3)` via `pygame.mixer.music.load(buf, "mp3")` and polls stop every 10 ms. Sentence N+1 is synthesised while N plays. Remove the `", "` lead-in and the per-sentence `sleep(0.5)`; keep one 250 ms tail at the end of an utterance only when `jarvis_aec` is false. Decode each MP3 once with `pygame.mixer.Sound(file=BytesIO)` → `pygame.sndarray` → 16 kHz mono → `push_reference_pcm`; if this pygame build cannot decode MP3 in `Sound`, log it once and continue without a reference. Publish `SPEECH_START/SENTENCE/END/INTERRUPTED` and `SPEECH_LEVEL` (from the decoded PCM, time-aligned to playback). `speak_stream` consumes an async iterator and returns the text actually spoken. SFX go through the same mixer owner. Control tags `[pause:ms]`, `[pitch:]`, `[rate:]`, `[sigh]` and emotion baselines keep working.
- **MCU verification:** harness with fake synth/player: stop during sentence 2 of 5 → sentences 3–5 never play, a queued second utterance never plays, `SPEECH_INTERRUPTED.spoken_chars` is correct; inter-sentence gap in the fake timeline ≤ 80 ms; no file is created in the working directory. Live: a three-sentence answer plays without audible gaps; `tools/gate_ask.py "stop"` mid-answer silences him in under 150 ms.

**WP-2.5 · Barge-in controller**
- **Target files:** create `modules/barge_in.py`; modify `wakeword.py` and `recorder.py` (deafen guards only); create `test_barge_in.py`. Neighbours: `speaker.stop_audio`, `main.interrupt_flag`, `modules/aec.EchoCanceller`, `KeywordSpotter.set_mode`.
- **Dependencies:** WP-2.2, WP-2.4, WP-1.9.
- **Technical spec:** subscribes to `SPEECH_START/END` (switch the spotter to the stop grammar and back), `VOICE_WAKE{mode:"stop"}`, `GESTURE_INTENT{intent:"stop"}`, `HUD_COMMAND{cmd:"stop"}`. On trigger: `speaker.stop_audio(reason)`, set `interrupt_flag`, publish `SPEECH_INTERRUPTED` (SAFETY), set voice state `INTERRUPTED` → `LISTENING`. **Self-echo guard:** during playback the spotter's input is the AEC output when a reference exists; additionally a stop word is ignored if it occurs in the sentence currently being spoken within ±1.5 s of its playback window; without a reference require the two-word form (`jarvis stop`) only. Audio after the trigger is kept and handed to the next `listen_to_mic` as pre-roll, so "Jarvis stop — open the terminal" yields the command. Deafen loops in `wakeword.py`/`recorder.py` run only when `jarvis_barge_in` is false.
- **MCU verification:** harness: each of the three sources stops speech; a sentence containing "stop" does not interrupt itself; a trigger with no speech active is a no-op. Live (speakers, not headphones): during a long answer say "Jarvis, stop" → audio halts ≤ 150 ms after the phrase and the HUD shows `INTERRUPTED` in ≤ 100 ms; play him reading a paragraph containing the word "stop" → he finishes it.

**WP-2.6 · Streamed conversational turn and spoken persona discipline**
- **Target files:** modify `brain.py`; modify `main.py` (turn handlers at `:2073`, `:2775`, `:4031` and `_stream_synthesize_speak`); modify `test_claims_guard.py` (inventory entry). Neighbours: `brain.process_stream:1767`, `modules/action_parser.parse`, `BrevityManager`.
- **Dependencies:** WP-2.4, WP-1.8.
- **Technical spec:** add `brain.process_command_stream(user_text, active_user, *, cancel: threading.Event) -> Iterator[tuple[Literal["sentence","action","final"], str]]`. `fast_path` first. Otherwise buffer tokens: if the accumulated text parses as an action (`action_parser`, judged on the accumulated reply, never on the first chunk) emit one `action`; else emit each completed sentence after it has passed the same strippers `process_command` applies, plus a spoken-channel filter: drop filler openers (`Certainly`, `Of course`, `Sure`, `As an AI`, `I'd be happy to`), cap at two sentences unless the request asked for detail, keep the honorific rule for the active user, keep the Latin-script rule for Bengali. `main` consumes it with one queue-backed coroutine feeding `speaker.speak_stream`; the remote channels keep `process_command`. Stage stamps are published as `VOICE_LATENCY`.
- **MCU verification:** `test_claims_guard.py`, `test_conversational_truthfulness.py`, `test_reasoning_leak.py`, `test_romanise_nudge.py` green with the new function inventoried. Live: ask "what's the time and how's the weather" → first audio ≤ 1.2 s after the endpoint (read from the `VOICE_LATENCY` log line), the reply opens without filler and addresses him as "Sir".

**WP-2.7 · VoiceSession — the voice loop leaves the socket**
- **Target files:** create `modules/voice_session.py`; modify `main.py` (`websocket_endpoint:3209-…` and lifespan); modify `test_voice_loop_owner.py`. Neighbours: `modules/voice_loop.ownership`, `vision.scan_for_faces`, `auth_status.face_frame`, `_admin_override_granted`, `_identify_from_speech`, `_smart_briefing`, `governance_manager`, `_DESK_PENDING`.
- **Dependencies:** WP-1.5, WP-1.9, WP-2.2, WP-2.3, WP-2.5, WP-2.6.
- **Technical spec:** move STAGE 0 → conversation loop verbatim into `class VoiceSession` with injected collaborators; replace `safe_send(dict)` by `orchestrator.set_voice_state(..., legacy=dict)` (so the HUD receives identical frames, broadcast to **all** clients) and `sync_status_update` by `bus.publish_threadsafe`. `active_user` / `SYSTEM_ONLINE` become properties of the session, with module-level accessors kept for existing readers. Started as a supervised task in lifespan; microphone ownership is the session, not a socket (`voice_loop.ownership` reduced to a process singleton and its socket hand-over removed). `websocket_endpoint` shrinks to: accept → register → `sys.hello` → `_ws_reader` until disconnect. Preserve every security branch exactly (F-23 retry budget, F-27 override judgement, F-35 re-ask, F-43) — move, do not rewrite. Flag: `JARVIS_VOICE_SESSION=1`; `0` keeps the old handler for one release.
- **MCU verification:** suite green (`test_identity_challenge`, `test_admin_override`, `test_confirm_path`, `test_voice_loop_owner`). Live: start the backend with **no HUD open**, say "wake up" → face scan runs and he greets; open the HUD afterwards → it shows the current state immediately; open a second HUD → both mirror the session; close both → he still answers "hey Jarvis".

**WP-2.8 · Speculative pre-think (optional)**
- **Target files:** create `modules/speculative.py`; modify `modules/voice_session.py`; create `test_speculative.py`.
- **Dependencies:** WP-2.7.
- **Technical spec:** on a `provisional` partial start one `process_command_stream` in a thread with a cancel event, buffering output and executing nothing. Speech resumes → cancel and discard. Endpoint confirmed and normalised final transcript equals the provisional one → replay the buffer into the speech engine and execute any action through the normal governed path; otherwise discard and run normally. At most one speculation per utterance; disabled automatically when the key pool reports rate-limit pressure. Off unless `JARVIS_SPECULATIVE=1`.
- **MCU verification:** harness: mismatch discards with zero side effects; an action is never dispatched before confirmation. Live: with the flag on, `VOICE_LATENCY.speculative_hit=true` and `first_audio_ms ≤ 500` on a simple question.

**WP-2.9 · Memory contract adapter**
- **Target files:** modify `memory_manager.py` (additive methods only); modify `memory.py`; create `test_memory_entry.py`.
- **Dependencies:** WP-1.1.
- **Technical spec:** `to_entry(row) -> MemoryEntry` and `iter_entries(user, tier)` over the existing encrypted rows (no schema change, no migration). Working-memory writes publish `MEMORY_WRITE {tier, role, chars}` (never content). A recall helper filters `MemoryEntry.live()`; time-bound categories (location, mood, availability) get `expires_ts` at write time **in the adapter layer only**. Any on-disk change needs the owner's sign-off and `backup_memory.py` first.
- **MCU verification:** harness against a temp store; `test_memory_crypto`, `test_memory_store_encryption`, `test_working_memory_lock` green. Live: `tools/verify_a9.py` still passes.

**WP-2.10 · Parallel execution for the safe tool subset**
- **Target files:** modify `modules/agent_core.py` (tool-call loop from `:495`); modify `modules/agent_tools.py` (`ToolEntry`, registry build); create `test_agent_parallel.py`.
- **Dependencies:** WP-1.1.
- **Technical spec:** add `parallel_safe: bool = False` to `ToolEntry`; set it only for AUTO-tier, read-only, network-bound tools (the search/fetch family the existing comment names). In the loop, a maximal run of **consecutive** `parallel_safe` calls executes with `asyncio.gather(..., return_exceptions=True)` under a per-call `asyncio.wait_for`; results are appended to `messages` in call order. Everything else stays serial, validation/repair logic unchanged, CONFIRM never enters a batch. Keep and extend the rationale comment.
- **MCU verification:** harness: three 1 s fake fetches finish in < 1.5 s with results in order; a CONFIRM call between them splits the batch; one failure does not cancel its siblings. `test_agent_core.py`, `test_agent_governed.py`, `run_evals.py` (offline mode) unchanged.

### Phase 3 — The Eyes & The Hands

**WP-3.1 · Shared-memory frame transport**
- **Target files:** create `modules/shm_frame.py`; modify `modules/frame_bus.py`; create `test_shm_frame.py`.
- **Dependencies:** WP-1.1.
- **Technical spec:** `SharedFrameWriter(name="jarvis_frame_v1", capacity=1280*720*3)` and `SharedFrameReader` implementing the §2.7 header and seqlock; frames larger than capacity are downscaled by the writer. `frame_bus.attach_reader(reader)` makes `latest()/active()/age()` read shared memory when attached and nothing was published in-process; the module's public API and its dependency-free import stay as they are. The creator unlinks on close; a stale segment from a crashed run is reclaimed at start.
- **MCU verification:** harness: writer in a child process at 60 fps, reader in the parent for 5 s → zero torn frames (checksum in the pixel data), `after_seq` semantics hold, staleness after the writer dies. `test_frame_bus.py`, `test_camera_stream.py` green.

**WP-3.2 · Perception process**
- **Target files:** create `perception_worker.py`; modify `gesture_daemon.py`; modify `modules/gesture_arbiter.py`. Neighbours: `GestureDaemon._session`, `_hud`, `_stranger_alert`, `presence_probe.note_desk_presence`, `owner_notify`.
- **Dependencies:** WP-3.1, WP-1.7.
- **Technical spec:** `GestureDaemon` gains `emit: Callable[[dict], None]` and `frame_sink`; `_hud` and the denied toast call `emit` with `GESTURE_STATE` payloads instead of importing `socket_manager`; `_stranger_alert` emits `VISION_STRANGER` with a JPEG in the payload and P1 performs the Telegram/owner-notify leg; `note_desk_presence` becomes a `VISION_PRESENCE` event applied in P1. `perception_worker.main(evt_q, ctl_q, suspend_until, suspend_reason)` runs the session loop in the child (spawn context, `utf8_stdout` first, lowered process priority via `psutil`), writes frames with `SharedFrameWriter`, and applies control messages between frames. `gesture_arbiter` gets a pluggable backend: local (today) or the shared `mp.Value` pair; `human_gui_agent` is unchanged. P1 side: a `PerceptionProxy` exposing the same `start/stop/set_gestures_enabled/set_auto_lock` and mirroring `gesture_state` from events for `/api/gesture/state`. `JARVIS_PERCEPTION_PROC=0` keeps the thread path byte-for-byte.
- **MCU verification:** `test_gesture_*`, `test_soft_lock_exit`, `test_lockdown_exits`, `test_face_gate` green in both modes. Live with the flag on: hands tracking at camera rate while `/health.loop_lag_ms` p99 ≤ 50; `taskkill` the child → supervisor restores it in ≤ 10 s and the HUD chip returns; GUI automation still suspends gestures.

**WP-3.3 · Command gestures and HUD cursor**
- **Target files:** modify `modules/gesture_engine.py`; modify `gesture_daemon.py` (publish only); create `jarvis-frontend/src/components/GestureCursor.jsx` (+ `.scss`). Extend `test_gesture_engine.py`.
- **Dependencies:** WP-3.2 (or thread mode), WP-1.5.
- **Technical spec:** new intents, all owner-gated like the existing ones: **palm-stop** — open palm facing the camera, five fingers extended, held ≥ 350 ms with wrist speed < 0.05 frame-widths/s → `("stop",)`, available even when not engaged; **swipe** — open palm, lateral wrist travel ≥ 0.25 frame-widths within 300 ms → `swipe_left/right` (vertical likewise), 800 ms refractory; **dismiss** — fist close from open palm; **summon** — fist to open palm. Thresholds live in `GestureConfig` and the calibration file. The daemon publishes `GESTURE_INTENT` (stop = SAFETY) and, while engaged or in practice mode, `GESTURE_CURSOR` each frame (coalesced). `target="hud"` when the settings flag is `hud` or the foreground window is the HUD: pointer intents are then published only and `PointerBackend.execute` is skipped. `GestureCursor.jsx` renders a reticle at `(x, y)`, pinch fill, hit-tests `[data-gesture-target]` elements and dispatches clicks; swipes cycle widgets; dismiss closes the top widget.
- **MCU verification:** harness: synthetic landmark sequences fire each intent once and never on a waving hand or during a drag. Live: raise an open palm while he speaks → silence and HUD `INTERRUPTED` in < 100 ms after the hold completes; move a pointing hand → the HUD reticle follows with no visible lag; pinch over the camera widget's close button closes it.

**WP-3.4 · Presence and identity on ONNX**
- **Target files:** modify `ambient_vision.py`; modify `modules/face_gate.py`; modify `enroll_face.py`. Neighbours: `shared_optical_cache` readers (`brain.build_dynamic_prompt`, `background_monitor`, `context_state`, `/api/vision/state`), `vision_is_fresh`.
- **Dependencies:** WP-3.1, WP-1.6.
- **Technical spec:** `face_gate` gains a named gallery (`models/identities/<NAME>.npz`, owner file remains valid) and `identify(frame) -> list[(name|None, box, score)]`. `enroll_face.py --name NAME` writes to the gallery. `AmbientVisionDaemon` becomes a `SensorDaemon` (tiers per §2.6): frame from `frame_bus`, YOLOv8n persons, identity via `face_gate.identify` — delete the temp-file + `DeepFace.verify` path and the `emotion_detector` import. Build the new cache dict and **swap it in one assignment** (no field-by-field mutation); keep every existing key. Emit `VISION_DETECTIONS` (coalesced, normalised boxes) and `VISION_PRESENCE` on transitions only, with debouncing identical to today's streak logic (`intruder_streak ≥ 2`, 3 empty reads to clear, F-19 grace). `arrived` carries `away_s`.
- **MCU verification:** `test_ambient_camera.py`, `test_face_gate.py`, `test_enroll_face.py`, `test_vision_markers.py` green; importing `ambient_vision` still pulls no heavy module. Live: process RSS drops by the TensorFlow footprint (compare `/api/telemetry.proc_rss_mb` before/after); walk out and back in → exactly one `left` and one `arrived` in the log, no intruder alert for the owner.

**WP-3.5 · Active screen context**
- **Target files:** create `modules/screen_context.py`; modify `modules/screen_reader.py`; modify `brain.py` (`build_dynamic_prompt:1061` only). Create `test_screen_context.py`.
- **Dependencies:** WP-1.6.
- **Technical spec:** `ScreenContextDaemon(SensorDaemon)`: each tick read the foreground window via `ctypes` (`GetForegroundWindow`, `GetWindowTextW`, `GetWindowThreadProcessId` + `psutil.Process(pid).name()`), publish `SCREEN_CONTEXT` on change. At `WATCH`, after 1.5 s dwell on a new window, grab the monitor containing it with `PIL.ImageGrab` and keep **one** JPEG (quality 80, long side ≤ 1600) in memory with a 64-bit dHash; skip when the title matches `jarvis_screen_exclude` (`excluded=True`, no capture) or while the soft lock is up. Nothing is written to disk and no model is called in the background. `get_context()` returns payload + bytes. `screen_reader`: use the cached frame when ≤ 3 s old, else capture; keep the F-61 window-list grounding. `build_dynamic_prompt` adds one line `ACTIVE WINDOW: <title> (<exe>), in focus <n>s` only when fresh (< 5 s); absence is stated as absence. Demand rises to `WATCH` on `LISTENING`.
- **MCU verification:** harness with fake Win32 functions: change detection, dwell, exclusion, hash dedupe, zero files written. Live: focus a terminal showing a traceback, say "Jarvis, fix this error" → the answer names the right window and quotes the error, with no "let me take a screenshot" delay; focus a window titled "Bitwarden" → `excluded=true` and he says he cannot see it.

**WP-3.6 · Typed controllers and device configuration**
- **Target files:** create `modules/controllers.py`; modify `action_engine.py` (`:235`, `:3160`, result wrapping at `execute_with_retry`); modify `modules/tv_agent.py` (`:52`). Create `test_controllers.py`.
- **Dependencies:** WP-1.1, WP-1.2.
- **Technical spec:** `EngineController(ActionController)` wraps the existing engine: publishes `TOOL_START`, awaits `engine.execute_with_retry`, converts with `ActionResult.from_engine_output`, sets `verified`/`evidence` where the handler already observes its effect (file write → `os.path.exists`; app launch → `resolve_window`; TV → ADB state readback), publishes `TOOL_RESULT`. Engine string contract and sentinels are unchanged for existing callers. Replace the hard-coded TV IP with `settings.jarvis_tv_ip` and, when empty, mDNS discovery (port the routine from `modules/android_tv_agent.py`); an unreachable TV returns `ok=False` with a plain reason. Chrome path resolves through `os_agent.AppIndexer.resolve`. Mark `android_tv_agent.py` and `gui_agent.py` deprecated in their docstrings; deleting them (and the 6-check harness) needs the owner's sign-off.
- **MCU verification:** harness: every sentinel maps; `verified` is false when the observation fails; events carry one `trace_id`. `test_agent_governed.py`, `test_review_batch1.py` green. Live: "mute the TV" → `TOOL_RESULT.verified=true` with the ADB readback as evidence; with the TV off he says it did not respond instead of "done".

### Phase 4 — Proactive Autonomy & Living HUD

**WP-4.1 · Event-driven proactivity**
- **Target files:** modify `background_monitor.py` (`ProactiveAgent`); modify `modules/overwatch_agent.py`; modify `modules/orchestrator.py` (rules table). Create `test_proactive_rules.py`.
- **Dependencies:** WP-1.9, WP-3.4, WP-1.6.
- **Technical spec:** `ProactiveAgent` subscribes to `VISION_PRESENCE`, `SYS_TELEMETRY`, `TOOL_RESULT` and a 60 s timer for calendar/mail; each rule returns a `StimulusPayload` or nothing and is published as `STIMULUS` — the agent no longer calls `speak_callback`. Keep the F-19 identity guards and the security-first ordering. Rules: **greeting** — `arrived` with `identity == owner`, `away_s ≥ jarvis_greet_after_s`, voice state `STANDBY`, cooldown `jarvis_greet_cooldown_s`, text from a fixed persona list (`"Welcome back, Sir."`, plus one line of what completed while away when the task queue has results), ttl 20 s; **wake-the-HUD** — `arrived` while `OFFLINE` publishes `HUD_STATE {hud_phase: "attentive"}` without unlocking; **threshold** — CPU/RAM `CRITICAL` for 30 s → one alert naming the top process; **task done** — worker completion → priority TASK. Overwatch converts the same way.
- **MCU verification:** harness drives the rules with synthetic events: one greeting per arrival, none inside the cooldown, none for an unknown face, none while `LISTENING`. Live: leave the desk for 10 minutes and sit down → "Welcome back, Sir." within 3 s of sitting; sit down again 2 minutes later → silence.

**WP-4.2 · HUD state store**
- **Target files:** create `jarvis-frontend/src/hudStore.js`; modify `jarvis-frontend/src/App.jsx`; delete `jarvis-frontend/src/components/StatusDisplay.jsx`, `src/App.css`, `src/App.css.map`.
- **Dependencies:** WP-1.5.
- **Technical spec:** `hudStore.js`: a `useSyncExternalStore`-based store with a pure reducer keyed by `ev` (`voice.state`, `gesture.*`, `vision.*`, `screen.context`, `tool.*`, `agent.*`, `sys.*`, `speech.*`); high-rate slices (`cursor`, `levels`) live in refs and notify via `requestAnimationFrame` so React re-renders stay ≤ 60 Hz. `App.jsx` reads voice state, gesture, agent trace and alerts from the store; the legacy handler remains only for frames with no `ev`. Delete the idle-chatter effect (`:282-303`); the system log shows real `sys.*`/`tool.*` events or nothing.
- **MCU verification:** `npm run lint` and `npm run build` pass; `test_hud_assets.py`, `test_hud_source_states.py` green. Live: React profiler shows < 5 commits/s with the cursor moving; no fabricated log lines appear at idle.

**WP-4.3 · Living HUD — reactor, gauges, tool activity**
- **Target files:** modify `jarvis-frontend/src/components/Visualizer.jsx`; create `components/TelemetryGauges.jsx` (+ `.scss`); create `components/ToolActivity.jsx` (+ `.scss`).
- **Dependencies:** WP-4.2, WP-1.6, WP-2.4.
- **Technical spec:** `Visualizer` drops `getUserMedia`; amplitude and bands come from `speech.level` while `SPEAKING` and `voice.level` while `LISTENING`, eased at 60 fps; add `interrupted` (sharp collapse, 150 ms) and `executing` visuals; keep the existing state cases. `TelemetryGauges`: CPU (per-core ring), RAM, disk, network up/down, loop lag, plus a daemon strip (name, tier, fps, state colour) from `sys.telemetry.daemons`. `ToolActivity`: a card per `tool.start` that resolves on `tool.result` (verified → solid tick, unverified → outline, denied → amber, error → red) and fades after 6 s. Respect `prefers-reduced-motion`.
- **MCU verification:** Live: the reactor pulses with his voice and goes still the instant he is interrupted; start a CPU burner → gauge and status change within 2 s and the vision daemon row shows `throttle 0.5`; "open notepad" shows a tool card that ticks only after the window exists.

**WP-4.4 · Alerts and event-driven camera overlay**
- **Target files:** create `jarvis-frontend/src/components/AlertToasts.jsx` (+ `.scss`); modify `components/CameraFeedWidget.jsx`; modify `components/GestureChip.jsx`.
- **Dependencies:** WP-4.2, WP-3.4.
- **Technical spec:** `AlertToasts` renders `sys.alert` and stimulus HUD payloads (stack ≤ 3, critical persists until dismissed, palm-dismiss via `gesture.intent`). `CameraFeedWidget` draws boxes from `vision.detections` (normalised coordinates) and removes its `/api/vision/state` polling; it shows "camera offline" when the last event is older than 20 s rather than a frozen box. `GestureChip` adds pose and intent pulses from the store.
- **MCU verification:** Live: walk into frame → a labelled box appears within one presence tick with no network polling visible in DevTools; cover the lens → the widget reports offline within 20 s.

**WP-4.5 · Self-healing watchdog**
- **Target files:** modify `watchdog.py`; modify `main.py` (`/health:1278`); extend `test_watchdog_policy.py`.
- **Dependencies:** WP-1.6, WP-1.7.
- **Technical spec:** `/health` adds `loop_lag_ms`, `daemons` (from the supervisor), `voice_state`, `bus` stats and the commit hash. Watchdog probes it every 5 s once the child has been up 30 s: 3 consecutive failures or `loop_lag_ms > 2000` → terminate and respawn under the existing `RespawnPolicy` and notify the owner. Before each spawn run `tools/ensure_ollama.ps1`. Optional `--with-hud` supervises the HUD process under the same policy.
- **MCU verification:** harness: probe failure sequences drive the policy as specified. Live: `tools/verify_a24.py` passes; suspend the uvicorn process → the watchdog restarts it within 20 s and the HUD reconnects on its own.

**WP-4.6 · One-command launcher**
- **Target files:** create `start_jarvis.ps1` and `start_jarvis.bat` (repo root); modify `jarvis-frontend/electron/main.js`.
- **Dependencies:** WP-4.5.
- **Technical spec:** `start_jarvis.ps1 [-Dev] [-NoHud]`: verify `jarvis-backend\venv` and `.env`; run `tools\ensure_ollama.ps1`; start `venv\Scripts\python.exe watchdog.py` with stdout/stderr teed to `jarvis-backend\logs\desk-<yyyyMMdd-HHmmss>.log`; poll `/health` up to 90 s; then start the HUD (`npm run electron:dev` with `-Dev`, otherwise the built app, building it if missing); on Ctrl+C or HUD exit call the watchdog's authenticated `/shutdown` and wait. PowerShell 5.1 syntax only (no `&&`, no ternary). `electron/main.js`: wait for `/health` with backoff before creating windows and show a "core offline" splash instead of a blank page.
- **MCU verification:** from a cold machine, `.\start_jarvis.ps1` produces a listening JARVIS and a live HUD in one step; Ctrl+C leaves no `python`, `electron` or overlay process behind (`Get-Process`), and the session log exists.

**WP-4.7 · Latency and soak instrumentation**
- **Target files:** create `jarvis-backend/tools/measure_latency.py`; create `jarvis-backend/tools/soak_probe.py`.
- **Dependencies:** WP-2.6, WP-4.5.
- **Technical spec:** `measure_latency.py` reads `logs/jarvis-*.jsonl`, aggregates `voice.latency` and `speech.interrupted` records and prints p50/p95 per stage against the §2.5 targets, exit code 1 when a target is missed. `soak_probe.py` appends one line per minute (RSS, loop lag, daemon states, restarts, bus drops) and summarises drift; it is the instrumentation for tracker item `3.3`. Both are read-only against the running system.
- **MCU verification:** after a 20-turn session `measure_latency.py` prints the table with real numbers; these numbers, not the targets, are what goes into the tracker.

**WP-4.8 · Integration gate and record**
- **Target files:** modify `JARVIS_TRACKER.md`; modify `LIVE_GATE_CHECKLIST.md`; regenerate `tracker.html`.
- **Dependencies:** all.
- **Technical spec:** run the full suite; run the ten-step MCU script below on the real hardware; record each measured value and each failure as a finding; add gate rows for every new behaviour and assign each to exactly one goal in tracker §0 (the generator refuses otherwise). Flags whose verification failed stay off, and the tracker says so.
- **MCU verification — the ten-step script:**
  1. `.\start_jarvis.ps1` → HUD live, `/health` green, all daemons `running`.
  2. HUD closed: "wake up" → face scan → greeting.
  3. "Hey Jarvis" from 3 m → listening in < 0.5 s.
  4. A sentence with a 2 s mid-pause arrives whole.
  5. Long answer → "Jarvis, stop" → silence ≤ 150 ms, HUD `INTERRUPTED`.
  6. Long answer → open palm → same result.
  7. Point and pinch → HUD reticle tracks and clicks.
  8. Traceback on screen → "fix this error" → correct window and error quoted.
  9. "Mute the TV" with the TV on, then off → verified result, then an honest failure.
  10. Away 10 min → sit down → "Welcome back, Sir." within 3 s; `measure_latency.py` table attached.
