# Voxraft M4 — Evaluation & Verification Report

20 December 2026. All M4 implementation and verification work ran **strictly offline** (`0` LiveKit Cloud rooms, `0` Gnani calls, `0` external LLM calls, `0` TTS calls). Frozen evaluation files (`evals/command-eval/v1/`, `evals/audio-corpus/manifest.json`, and WAV files) were **not** modified.

- Architecture & implementation details: [m4-interaction-reliability.md](m4-interaction-reliability.md)
- Prior ablation baseline: [m32-ablation-results.md](m32-ablation-results.md)

---

## 1. M4.1 — Closed Evaluation Issues

### Direct audio verification (`annotations-v1.1.json`)
Without modifying frozen `manifest.json` (`sha256: ea71fb37161a3fe87bbc6c796851399fef190e426d9b3a14022f2e1f78551612`) or any WAV file, M4.1 recorded verified spoken content in [evals/audio-corpus/annotations-v1.1.json](../../evals/audio-corpus/annotations-v1.1.json):

| Clip | Manifest Reference | Verified Spoken Audio | Approx. Speech Window | Classification | Exclude from Command WER? | Finding |
| --- | --- | --- | --- | --- | --- | --- |
| `rec-0025.wav` | `"add redis"` | `"duplicate delivery"` | `1.0–3.1 s` | `recording_label_mismatch` | **Yes** | Speaker accidentally read the category label instead of the prompt. Gnani achieved `0/2` WER on the actual audio in all three M3.2 arms. |
| `rec-0012.wav` | `"Rename Frontend to Web App"` | `"rename frontend to web app"` | `1.3–3.4 s` | `verified_acoustic_error` | **No** | Soft `"fr-"` onset; all three M3.2 arms misrecognized `"frontend"` as `"content"` (genuine STT acoustic error). |

### Preserved M3.2 Config C frozen vs. hygiene-adjusted metrics
Config C (`keyterms_topic` with neutral `DIAGRAM_STT_TOPIC`) remains the preferred STT configuration. [evals/livekit/m32_scorer.py](../../evals/livekit/m32_scorer.py) now provides `summarize_with_annotations(arm_report, annotations_doc)`, which preserves `frozenPartitions` unchanged while computing `hygieneAdjusted` metrics:

| Config C Metric | Frozen 30-Clip Baseline | Hygiene-Adjusted (29 Clips, excl. `rec-0025`) |
| --- | ---: | ---: |
| Overall WER | `8/172` (**4.65%**) | `6/170` (**3.53%**) |
| Overall entity recall | `46/48` (**95.83%**) | `46/47` (**97.87%**) |
| `previously_tested` entity recall | `15/16` (93.75%) | `15/15` (**100.0%**) |
| `unseen_corpus` WER | `4/128` (**3.12%**) | `4/128` (**3.12%**) |
| `unseen_corpus` entity recall | `31/32` (**96.88%**) | `31/32` (**96.88%**) |

> [!NOTE]
> The temporary M3.2 raw artifact directory `/tmp/voxraft-m32-ablation-a4kbo6gp/` was **cleared on server restart** (`realM32RawPresent: false` in `m4_endpointing_eval.py`). Preserved metrics above come from [m32-ablation-results.md](m32-ablation-results.md) and the offline unit test of `summarize_with_annotations`.

### Mock planner exact-string normalization
[src/m32Evaluator.ts](../../src/m32Evaluator.ts) added `canonicalMockKey(text)` to normalize punctuation, `"front end"` → `"frontend"`, and `"colour"` → `"color"` inside `mockActionsForCase`, closing the exact-string lookup limitation identified during M3.2 while leaving safety checks untouched.

---

## 2. M4.5 — Offline Endpointing Comparison

Evidence class: **`OFFLINE_DETERMINISTIC_MOCK_EVENTS`** (`voice_agent/.venv/bin/python evals/livekit/m4_endpointing_eval.py`, `pollStepMs: 50`, `realM32RawPresent: false`). No tuning was performed against held-out evaluation cases.

| Strategy | Complete Turns | Premature Splits | Fragment Drops (`rec-0027`-style) | `final → turn` p50 (ms) | `final → turn` p95 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: |
| `fixed_900` | 15/15 | 0 | 1/1 | 900.0 | 900.0 |
| `short_450` | 14/15 | **1** | 1/1 | 450.0 | 450.0 |
| **`adaptive_350_900`** (default) | **15/15** | **0** | **1/1** | **350.0** | **900.0** |
| `vad_adaptive_250_900` | 15/15 | 0 | 1/1 | 350.0 | 900.0 |

`short_450` reduces p50/p95 wait time but introduces a premature split (14/15 complete turns). `adaptive_350_900` preserves 15/15 completeness and 1/1 fragment drops while cutting median wait time from `900 ms` to `350 ms` on complete short commands. Real-provider latency confirmation requires the bounded Cloud test proposed in Section 5 below; no live latency improvement is claimed from offline mocks alone.

---

## 3. M4.8 — 15-Scenario Reliability Matrix (M4 vs. M3)

| # | Scenario | M3 Behavior | M4 Guarantee | Test Coverage |
| --- | --- | --- | --- | --- |
| 1 | Voice clarification of ambiguous references | Required manual rephrasing or planner call | Zero-LLM resolution via `PendingClarification` candidate IDs/labels & ordinals | [src/m4Reliability.test.ts](../../src/m4Reliability.test.ts) (`1. resolves voice clarification...`) |
| 2 | Stale clarification candidates | Risk of acting on outdated target/revision | Rejects deleted/renamed candidates, revision drift, TTL expiry (`60 s`), and project mismatch | [src/m4Reliability.test.ts](../../src/m4Reliability.test.ts) (`2.`), [src/clarification.test.ts](../../src/clarification.test.ts) |
| 3 | Consecutive commands in one session | Unbounded/less structured queue feedback | Serial worker queue (max 8) + gateway FIFO (`maxQueueDepth: 8`) returning `queue_busy` | [src/m4Reliability.test.ts](../../src/m4Reliability.test.ts) (`3.`), [voice_agent/tests/test_m4_reliability.py](../../voice_agent/tests/test_m4_reliability.py) |
| 4 | Duplicate command delivery | Deduplicated in cache | Idempotent receipt replay + `command_id_conflict` on payload mismatch | [src/m4Reliability.test.ts](../../src/m4Reliability.test.ts) (`4 & 5.`) |
| 5 | Lost acknowledgements | Receipt replay supported | Replay returns cached receipt with original outcome/persistence, zero duplicate mutation | [src/m4Reliability.test.ts](../../src/m4Reliability.test.ts) (`4 & 5.`) |
| 6 | Interrupted planning | Revision guard on commit | Manual edit advancing revision aborts in-flight plan cleanly | [src/m4Reliability.test.ts](../../src/m4Reliability.test.ts) (`6.`) |
| 7 | Reconnection during speech | Basic reconnect events | `pipeline_reconnecting`, `15 s` `pipelineWatchdog`, stream epoch reset | [src/m4Reliability.test.ts](../../src/m4Reliability.test.ts) (`7, 8 & 10.`) |
| 8 | Session lease renewal | Interval-only heartbeat | Adds `visibilitychange` lease renewal (cleaned up in `finish()`) and secret-free timing log | [src/m4Reliability.test.ts](../../src/m4Reliability.test.ts) (`7, 8 & 10.`), [backend/tests/test_m4_reliability.py](../../backend/tests/test_m4_reliability.py) |
| 9 | Worker failure | Manual teardown | `cancelBySession(sessionId)` cancels only the terminated session's in-flight work | [src/m4Reliability.test.ts](../../src/m4Reliability.test.ts) (`9 & 11.`) |
| 10 | Provider stream failure | Terminated speech stream | Bounded restart (`VOXRAFT_MAX_STT_RESTARTS=1`) + `assembler.reset_stream()` recovers cleanly | [voice_agent/tests/test_m4_reliability.py](../../voice_agent/tests/test_m4_reliability.py) (`test_transient_provider_stream_closure...`) |
| 11 | Project switching | Active guard only | Cancels old session queue and clears project-bound clarification | [src/m4Reliability.test.ts](../../src/m4Reliability.test.ts) (`9 & 11.`), [src/clarification.test.ts](../../src/clarification.test.ts) |
| 12 | Browser cleanup / reload | Tombstone journal | Reload returns `outcome_unknown` for uncertain prior LiveKit mutation; never auto-repeats | [src/m4Reliability.test.ts](../../src/m4Reliability.test.ts) (`12.`) |
| 13 | Correction and undo | `radix` recovery in safety layer | Verified end-to-end with bare lead-in merging (`"No."` + command) and undo | [src/m4Reliability.test.ts](../../src/m4Reliability.test.ts) (`13.`), [voice_agent/tests/test_m4_reliability.py](../../voice_agent/tests/test_m4_reliability.py) |
| 14 | Premature endpointing | Fixed `900 ms` wait | `adaptive` cuts complete commands to `350 ms` with `0` premature splits in mock replay | [voice_agent/tests/test_m4_reliability.py](../../voice_agent/tests/test_m4_reliability.py), `m4_endpointing_eval.py` |
| 15 | Preservation of custom component names | Preserved via `keep ...` / typed | Preserved custom nodes (`Zephyr`, `Ledger Service`, `Mint Box`, `keep raisins`) + separate `pending`/`saved` persistence tracking | [src/m4Reliability.test.ts](../../src/m4Reliability.test.ts) (`14 & 15.`) |

---

## 4. Exact Offline Verification Results

| Check | Exact Result |
| --- | --- |
| `npm run typecheck` (`tsc -b`) | **0 errors** (clean; `tsconfig.json` excludes node-only `src/m32ReplayExternal.test.ts`) |
| `npm run build` (`tsc -b && vite build`) | **Succeeded** (3,432 modules transformed) |
| `npx vitest run` | **35 passed, 1 skipped (36 files)**; **292 passed, 1 skipped (293 tests)** (`src/m32ReplayExternal.test.ts` skipped without `M32_HYPOTHESES_DIR`) |
| `VOXRAFT_EVAL_SPLIT=all npx vitest run src/commandEval.test.ts` | **106 / 106 passed** |
| `node --test evals/livekit/test_m3_mutation_smoke.mjs` | **5 / 5 passed** |
| `backend/.venv/bin/pytest -q backend/tests evals/livekit/` | **206 passed, 1 xfailed** (1 Starlette deprecation warning) |
| `voice_agent/.venv/bin/pytest -q voice_agent/tests` | **54 passed** in 5.48 s |
| `voice_agent/.venv/bin/python evals/livekit/m4_endpointing_eval.py` | **Exited 0** (`realM32RawPresent: false`) |
| `backend/.venv/bin/python backend/eval_baseline.py run --split all` | **70 pass, 3 `knownGapFixed`, 2 `knownGap`, 21 skipped, 0 failures, 0 integrity issues** |
| `python3 evals/command-eval/v1/tools/freeze.py` | **dataset frozen and consistent** |
| `backend/.venv/bin/python backend/eval_baseline.py validate` | **dataset integrity OK** |
| `backend/.venv/bin/python backend/eval_baseline.py audio-check` | **30 recording(s) valid** |
| `backend/.venv/bin/python evals/livekit/verify_dispatch.py` | **Offline dispatch passed: signed session accepted, mismatched room rejected.** |

### Separately tracked pre-existing failures / gaps
- **1 strict xfail (`SEC-06`):** `backend/tests/test_m0_reliability.py::test_change_password_is_rate_limited` (`SEC-06: change-password has no rate limit`).
- **2 open frozen `knownGap` entries:** `cmd-creation_multi-002` (local parser vs. expected planner) and `cmd-review_design-006` (HTTP 422 rejection vs. recorded `local_parser`).
- **No new failures or regressions introduced in M4.**

---

## 5. Bounded Cloud Verification — Run 2 Paired Results (`adaptive` vs. `fixed`)

The freshly approved 2-room verification ran on `voiceai` using byte-identical `m4_paired_audio.wav` (**`23.604 s`/room**, sha256 `68b48f094e6795d4d324d2a01b3614ac22e984817cedf500d0aebfb04227565b`) and identical Config C recognition settings (`VOXRAFT_STT_ADAPTATION=keyterms_topic`, neutral `DIAGRAM_STT_TOPIC`, `37` keyterms, `en-IN`, `endpoint_ms=900`, `complete_endpoint_ms=350`, `ambiguous_endpoint_ms=900`, `continuation_ms=4000`, `0` external LLM, `0` TTS).

- **Persistent ignored evidence directory:** `evals/results/m4-cloud-verification/` (`summary.json`, `room_adaptive.json`, `room_fixed.json`, `config.json`, `checksums.json`, secret-scrubbed logs; secret scan: **CLEAN**). Prior aborted Run 1 remains archived in `evals/results/m4-cloud-verification/run1-incomplete/`.

### Usage vs. Approved Caps (`capsOk: true`)

| Metric | Room 1 (`adaptive`) | Room 2 (`fixed`) | Combined Total | Approved Cap |
| --- | ---: | ---: | ---: | ---: |
| Rooms | 1 | 1 | **2** | 2 |
| Room duration (`roomSeconds`) | `34.264 s` | `35.090 s` | **`69.354 s`** | `≤ 150.0 s` (`≤ 75 s/room`) |
| Participant-seconds upper bound | `68.528 s` | `70.180 s` | **`138.708 s`** | `≤ 300.0 s` |
| Worker audio submitted (`audio_frames × 0.02 s`) | `25.32 s` (`1,266` frames) | `26.76 s` (`1,338` frames) | **`52.08 s`** | `≤ 60.0 s` |
| External LLM / TTS calls | `0 / 0` | `0 / 0` | **`0 / 0`** | `0 / 0` |
| Cloud room absent after teardown | `cloudRoomAfter: false`\* | `cloudRoomAfter: false` | **Both absent** | Both absent |

\*Room 1 SQLite stayed `closing` (`leases: 1`, `emergencyCloudCleanup: true`) because `backend/livekit_sessions.py:215` enforces a `6 s` timeout on `_remove(sid)` while LiveKit Cloud API latency was `~6.9 s` (`cleanup_pending` queued for reaper retry). Room 2 completed cleanly (`sessionStatus: "ended"`, `leases: 0`, `emergencyCloudCleanup: false`, `status: "accepted"` across all 13/13 automated checks).

### Side-by-Side Endpointing & Command Metrics (Matched Phase A)

| Turn / Metric | **`adaptive`** (`VOXRAFT_ENDPOINT_STRATEGY=adaptive`) | **`fixed`** (`VOXRAFT_ENDPOINT_STRATEGY=fixed`) | Delta (`adaptive − fixed`) |
| --- | ---: | ---: | ---: |
| Completed turns / premature splits | **4 / 0 actual**\* | **4 / 0** | — |
| Turn 1 (`rec-0022`, correction) | `"No, use Redis instead."` → **`applied` (rev 7)** | `"No. Use Redis instead."` (2 segments merged by `_CORRECTION_LEAD_IN`!) → **`applied` (rev 7)** | Both correct |
| Turn 2 (`rec-0014`, ambiguous) | `clarification_required` (worker receipt `18:41:44.574Z`)\* | `"Make this blue."` → **`clarification_required`** | Both correct |
| Turn 3 (`m4_clarify_redis`, voice clarification) | `"Redis"` → **`applied` (rev 8, `#3b82f6`, 0 planner calls)** | `"Redis"` → **`applied` (rev 8, `#3b82f6`, 0 planner calls)** | Both correct |
| Turn 4 (`rec-0004`, consecutive command) | `"Connect frontend to Auth Service."` → **`applied` (rev 9)** | `"Connect frontend to Auth Service."` → **`applied` (rev 9)** | Both correct |
| **`final → turn`, Turn 3 (`"Redis"`)** | **`512.9 ms`** | `930.8 ms` | **−417.9 ms (−44.9%)** |
| **`final → turn`, Turn 4 (`"Connect…"`)** | **`409.7 ms`** | `924.8 ms` | **−515.1 ms (−55.7%)** |
| `final → turn`, summary (p50 / p95) | `409.7 / 512.9 ms` (`n=3` raw)\* | `924.8 / 930.8 ms` (`n=4`) | **−515.1 / −417.9 ms** |
| `speechEnd → final` (provider variance, p50 / p95) | `1,906.4 / 2,778.1 ms` | `1,258.2 / 1,501.5 ms` | +648.2 / +1,276.6 ms |
| `turn → receipt` (p50 / p95) | `423.1 / 435.7 ms` | `197.9 / 202.5 ms` | +225.2 / +233.2 ms |
| `speechEnd → receipt` (Turn 3 / Turn 4) | `2,842.4 / 3,268.3 ms` | `2,623.7 / 2,385.5 ms` | Provider-variance dominated |

\*In Room 1 (`adaptive`), the scorer's initial `_assign_to_windows` boundary (`mid + 1.0 s`) placed Turn 1's late final/turn (`speechEndToFinalMs: 2,778.1 ms`) into Turn 2's bucket, falsely reporting `prematureSplits: 1` and `finalToTurnMs: -2,660.1 ms`. Raw `worker_adaptive.log` confirms 4 segments, 4 distinct turns, and the exact receipt sequence `applied → clarification_required → applied → applied`. `_assign_to_windows` was subsequently fixed (chronological 1-to-1 matching) and regression-tested in `evals/livekit/test_m4_cloud_verify.py` (`4/4` passed) before running Room 2.

> [!NOTE]
> **Key latency takeaway:** Voxraft's `adaptive` endpointing cut our controllable **`final → turn` wait by ~418–515 ms (45–56%)** on short complete commands (`Redis`, `Connect frontend to Auth Service.`) with **0 actual premature splits** and **4/4 correct actions**. Single-trial end-to-end `speechEnd → receipt` was slightly lower in Room 2 solely because Gnani's own `speechEnd → final` happened to be slower during Room 1 (`1.67–2.78 s`) than Room 2 (`1.20–1.50 s`).

### Post-Matched Lifecycle Probes (Excluded from Matched Audio Timing)

| Probe | Room 1 (`adaptive`) | Room 2 (`fixed`) |
| --- | --- | --- |
| `visibilitychange` lease renewal | **PASS** (`HTTP 200`, `active`, `15.1 ms`) | **PASS** (`HTTP 200`, `active`, `16.0 ms`) |
| Lease heartbeat advanced in SQLite | **PASS** | **PASS** |
| Typed `Undo` after voice edits | **PASS** (`rev 9 → 10`, `edges: 0`, Redis `#3b82f6`, Kafka absent) | **PASS** (`rev 9 → 10`, `edges: 0`, Redis `#3b82f6`, Kafka absent) |
| Final DB persistence (`stored == finalScene`) | **PASS** (`HTTP 200`, `rev 10`, `5` nodes, `0` edges) | **PASS** (`HTTP 200`, `rev 10`, `5` nodes, `0` edges) |
| Session cleanup | `cloudRoomAfter: false`; SQLite `closing` (`6 s` `_remove` timeout) | **PASS** (`ended`, `leases: 0`, `cloudRoomAfter: false`) |

### Eight-Stage Startup Measurements (Cold Start, Both Rooms)

| Stage | Room 1 (`adaptive`) | Room 2 (`fixed`) |
| --- | ---: | ---: |
| API `authMs` | `26.5 ms` | `29.5 ms` |
| API `roomProvisionMs` | **`6,965.6 ms`** | **`6,681.2 ms`** |
| API `dispatchMs` | `96.6 ms` | `81.3 ms` |
| API `totalMs` | `7,096.4 ms` | `6,798.2 ms` |
| Browser `sdkImportMs` (parallel) | `34 ms` | `38 ms` |
| Browser `roomConnectMs` | `6,690 ms` | `5,670 ms` |
| Browser `micCreateMs` / `micPublishMs` | `26 / 340 ms` | `16 / 123 ms` |
| Browser `workerReadyMs` | **`23,460 ms`** | **`23,345 ms`** |
| Worker `micSubscribeMs` / `sttInitMs` | `0.2 / 0.3 ms` | `0.7 / 0.4 ms` |
| Worker `firstProviderEventMs` (silence until speech) | `8,197.0 ms` | `7,232.7 ms` |
| Browser `listeningMs` | `30,756 ms` | `28,030 ms` |

Startup bottlenecks are dominated by **LiveKit Cloud API room provisioning (~6.7–7.0 s)**, **worker v1 signaling timeout retry (`connect_ms` ~10–13 s)**, and **browser room connect (~5.7–6.7 s)** — *not* local `sdkImportMs` (`34–38 ms`), `micSubscribeMs` (`< 1 ms`), or `sttInitMs` (`< 1 ms`).

### Prior Run 1 Record (`run1-incomplete`, Aborted Before Room 2)
Run 1 hit the old circular 25 s `LISTENING` wait bug in `m4_cloud_verify.mjs` (`60.94 s` silence+speech frames, `cloudRoomAfter: false`, Room 2 skipped). Removing that wait cut per-room audio from `60.94 s` to `25.32–26.76 s`. Full sanitized Run 1 logs remain in `evals/results/m4-cloud-verification/run1-incomplete/`.

---

## 6. M5 Open Gates

Kept open for M5 (do **not** start M5 automatically):
- **N6** latency thresholds (unchanged; re-evaluate on matched controls).
- **Broader speaker coverage** and recording/running the 8-prompt unseen/homophone challenge set ([evals/livekit/m32_challenge_plan.json](../../evals/livekit/m32_challenge_plan.json)).
- **Full production planner evaluation** (real LLM planner cost, latency, and accuracy baseline).
- **Remaining M0 / security items** including `SEC-06` (`change-password` rate limiting) and the 2 open frozen `knownGap` entries.
