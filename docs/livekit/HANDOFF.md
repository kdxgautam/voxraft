# Voxraft LiveKit handoff

**Current status (26 December 2026):** **M7 production deployment preparation complete (M0–M5 at `492a5a5`, M6 at `8b93c15`, M7 ready for review).** All offline, live PostgreSQL 16 (`5/5`), Docker image builds (`app: 729 MB / 68.96 MiB RSS`, `worker: 561 MB / 132.5 MiB RSS`), security (`0` xfails, `C9` clean), N6, live planner (`gpt-5.4-mini`), Proposal A, and Proposal B gates pass. **No live deployment, no `git push`, and no paid calls performed.** See [deployment.md](../deployment.md), [runbook.md](runbook.md), [readiness.md](readiness.md), and [m6-hardening.md](m6-hardening.md).

## December 26 M7 deployment preparation update

- **Audit & security closures:** `SEC-07` (`MAX_SESSIONS_PER_USER=10` cap pruning oldest sessions), `SEC-08` (share-link IP rate limit `120/300 s`, `Cache-Control: private, no-store`, `X-Robots-Tag: noindex, nofollow`), `SEC-09` (production removes `localhost:5173` CORS/Origin & strengthens CSP to `base-uri 'self'; object-src 'none'; form-action 'self'; frame-ancestors 'none'`), `REL-03` (`VOXRAFT_ARGON2_CONCURRENCY=4` bounded semaphore), `REL-05` (PostgreSQL `pg_advisory_xact_lock` on `init_db`/`init_sessions` + incremental legacy `projects` migration), `REL-07` (reconciled `docs/deployment.md`, `backend/.env.example`, `voice_agent/.env.example`, `voice_agent/README.md`), `REL-08` (`.github/dependabot.yml`, repo secret scan, worker Docker build in CI, `.neon`/`tmp` in `.dockerignore`), and `GET /api/ready` (`503` on DB outage).
- **Containerization & runbook:** added `voice_agent/Dockerfile` + `voice_agent/.dockerignore`, wrote `docs/livekit/runbook.md` (staged cutover, instant `VOXRAFT_VOICE_TRANSPORT=legacy` rollback, drain behavior, secret rotation, incident triage), and verified both images locally (non-root UID `10001`):
  - `voxraft-app:m7-local`: **`729 MB`** image, **`68.96 MiB`** idle RSS, `/api/health` & `/api/ready` green.
  - `voxraft-worker:m7-local`: **`561 MB`** image, **`132.5 MiB`** idle RSS, defaults `adaptive` + `keyterms_topic`, fail-closed `validate_config()`.
- **Verification:** `npm run typecheck && npx vitest run && npm run build` (**35/36 files, 293/294 tests, 12.35 s**), `commandEval` (**106/106**), `test_m3_mutation_smoke.mjs` (**5/5**), `backend/tests evals/livekit/` (**250 passed, 5 skipped, 0 xfailed**), Docker `postgres:16-alpine` (**5/5 passed**, `4.30 s`, container removed), `voice_agent/tests` (**55 passed**), `eval_baseline.py run --split all` (`70` pass, `3` `knownGapFixed`, `2` `knownGap`, `21` skipped, `0` failures), `freeze.py`, `validate`, `audio-check`, and `verify_dispatch.py` all green.
- **Next steps (user action):** commit M7, then provision Google Cloud Run + LiveKit Cloud Agents following [runbook.md](runbook.md). Optional later: Proposal C challenge audio, `dev`-only live planner re-check, and SLM `dev`-split benchmark.

---

## December 26 M6 hardening update

- **M0–M5 local git checkpoint:** committed cleanly at `492a5a5` (`163` files; zero secrets/artifacts/audio).
- **Dev-split planner prompt & eval harness (zero held-out tuning):** added `'before'→'left'` / `'after'→'right'` and `'connect A to B'` direction/arrowhead guidance in `backend/main.py`; added 2-step `intent_suggestion` re-plan and `sceneEquivalent` reporting in `evals/livekit/m5_planner_eval.py`.
- **Security & reliability hardening:** `SEC-03` (`sign-in-account:{email}:{ip}` + global-first quota ordering across auth/AI/transcribe/LiveKit/legacy WS), `SEC-10` residual (production rejects `GNANI_MOCK_TRANSCRIPT`), `REL-06` (`BIGINT` timestamps + PostgreSQL `SELECT ... FOR UPDATE` on `create_project`), `REL-11` (`X-Request-Id` + redacted structured JSON error logs on `401/403/413/429/5xx`), `REL-08` CI updates (`postgres:16-alpine` job + evals + dataset freeze check), `C9` sentinel secret scan, and offline `R5` 200-command concurrent load test. Full details in [m6-hardening.md](m6-hardening.md).
- **Verification:** `npm run typecheck && npx vitest run && npm run build` (**35/36 files, 293/294 tests, 13.45 s**), `commandEval` (**106/106**), `test_m3_mutation_smoke.mjs` (**5/5**), `backend/tests evals/livekit/` (**244 passed, 4 skipped, 0 xfailed**), Docker `postgres:16-alpine` (**4/4 passed**, `4.76 s`, container removed), `voice_agent/tests` (**55 passed**), `eval_baseline.py run --split all` (`70` pass, `3` `knownGapFixed`, `2` `knownGap`, `21` skipped, `0` failures), `freeze.py`, `validate`, `audio-check`, and `verify_dispatch.py` all green.

---

## December 23 M5 external validation update

Completed strictly within approved caps (`0` deployment, M6 unstarted, frozen dataset & corpus untouched, deterministic fast path preserved):
- **M5.5 Live planner (`gpt-5.4-mini-2026-03-17`, MLflow `1a61a83918c54da6a306273d45add2a9`):** hardened `evals/livekit/m5_planner_eval.py` (immediate `AuthenticationError` on HTTP `401`/`403`, `backend_plan_for()` correction payloads, `match_actions` scoring). `24/36` requests, **`$0.020592 / $0.50`**, `0` fast-path LLM calls, `0` invalid actions. **`heldout` (`n=4`):** `4/4` (`100%`), `0` incorrect mutations, p50/p95 `1,581.1 / 1,842.6 ms`, `$0.003153`. **`dev` (`n=22`):** `16/22` (`72.73%`) exact / `18/22` type match, `21/22` clarification accuracy (`1` unnecessary `intent_suggestion`), `5/22` strict incorrect mutations (`2` semantically equivalent encodings, `3` genuine misses), p50/p95 `1,639.4 / 2,457.4 ms`, `$0.017439`.
- **Proposal A — Startup & cleanup ABBA (`4` `connection`-mode rooms, `0 s` Gnani, MLflow `160bac5118bd4d07a4b3e7ba3ed0db9c`):** `48.967 / 120.0 s` room time, `97.934 / 240.0` participant-s, **`4/4` clean (`ended`, `leases: 0`, `cloud: false`, `emergency: false`)**. `roomProvisionMs`: baseline `8,374.0 / 7,682.0 ms` → optimized cold `2,773.3 ms` (`−65.5%`) → warm reused pool `1,726.1 ms` (`−78.5%`). `disconnectToEndedPollMs`: baseline `6.03 / 9.80 s` vs optimized `4.02 / 4.01 s`, live `cleanup_deduplicated` observed on `3` rooms.
- **Proposal B — 4-room ABBA endpointing (`fixed, adaptive, adaptive, fixed`, `networkMode=optimized`, MLflow `31523c7a04ed4438bfe4b956c6e0b24a`):** reconciled caps (`≤ 75 s/room`, `≤ 300 s` room, `≤ 600` part-s, `≤ 120 s` audio) before execution. Actual: **`4/4` accepted**, **`129.524 s`** room (also `< 150 s` historical table figure), **`105.44 s`** audio, **`16/16` actions**, **`0.0%` premature/merge**, **`4/4` clean without emergency delete**. `final → turn` p50 **`458.9 ms` vs `1,025.4 ms` (`−566.5 ms` / `−55.2%`)**; `speechEnd → canvasPaint` p50 **`2,650.9 ms` vs `2,923.6 ms` (`−272.7 ms`)** (p95 `4,466.8 ms` due to one Gnani `s2f = 3,169.5 ms` spike on `r3-adaptive` correction clip). Retain `adaptive` as default.
- **Remaining gate:** **Proposal C** (8-prompt unseen-entity challenge set & multi-speaker audio) pending user-provided consented recordings.

---

## December 21 M5 update

Completed strictly offline (`0` LiveKit Cloud rooms, `0` Gnani calls, `0` OpenAI/LLM calls, `0` TTS calls, no deployment; frozen dataset and corpus untouched):
- **M5.1 Startup pooling & signaling controls:** added shared pooled `aiohttp.ClientSession` per event loop (`ttl_dns_cache=300`, `keepalive_timeout=60`, optional `VOXRAFT_LIVEKIT_FORCE_IPV4=1`) in `backend/livekit_sessions.py`, closed cleanly on shutdown; added configurable `VOXRAFT_WORKER_SINGLE_PEER_CONNECTION` (`auto|true|false`) in `voice_agent/worker.py`.
- **M5.2 Cleanup & session reconciliation:** replaced the hardcoded `6 s` `_remove(sid)` timeout with configurable timeout (`12 s`), bounded retries (`3`) with exponential backoff (`250 ms`), external `list_rooms` absence verification, concurrent-cleanup deduplication (`_active_cleanups`), orphaned-lease cleanup in `_due()`, and `reconcile_startup()` on API boot. Full regression tests in `backend/tests/test_m5_reliability.py`.
- **M5.3–M5.5 Evaluation harnesses (approval-gated, not run externally):** built `evals/livekit/m5_speech_endpointing_runner.py` (partition-separated M5.3 scorer + M5.4 ABBA/BAAB counterbalanced scheduler/aggregator with `speechEnd → canvasPaint`) and `evals/livekit/m5_planner_eval.py` (`--mock` dev baseline: `18/19` actionCorrect, `0` invalid, `18` deterministic fast-path preserved; live OpenAI gated behind `VOXRAFT_M5_PLANNER_APPROVED=1` with `36` req / `$0.50` cap).
- **M5.6 N6 resolved (`PASS`):** 4-pair alternated matched browser benchmark (`evals/browser-e2e/m5-n6-alternated.mjs`, 108 commands/arm, 0 failures): `control` (`legacy`) **`46.7 / 63.9 ms`**, `candidate` (`livekit`) **`45.2 / 61.3 ms`** (**`−1.5 / −2.6 ms`**), both passing unmodified historical N6 (`48.3 / 67.1 ms`).
- **M5.7 Local MLflow tracking:** `evals/tracking/mlflow_tracker.py` (zero-server MLflow FileStore v1 under gitignored `evals/results/mlflow/` with strict secret/audio/transcript sanitizer). 4 runs logged; secret/media scan `CLEAN`.
- **M5.8 Security & readiness:** resolved **`SEC-06`** (added per-IP `20/300 s` and per-user `10/300 s` rate limits before password verification on `/api/auth/change-password`; removed xfail → **`0` xfails** across suite). Reviewed both frozen `knownGap` entries (`cmd-creation_multi-002`, `cmd-review_design-006`). AST-audited PostgreSQL compatibility of `livekit_sessions.py`. Readiness & cost comparison in [readiness.md](readiness.md).
- **Verification (updated after M5 release-validation gates):** `npm run typecheck` (0 errors), `npm run build` (succeeded), `npx vitest run` (**35 passed / 1 skipped files; 293 passed / 1 skipped tests**), `src/livekitSession.test.ts` deflaked (**20/20 parallel runs**), `backend/tests evals/livekit/` (**236 passed, 3 skipped, 0 xfailed**), isolated Docker `postgres:16-alpine` integration (**3/3 passed**, `7.27 s`), `voice_agent/tests` (**55 passed**), `src/commandEval.test.ts` (**106/106**), `test_m3_mutation_smoke.mjs` (**5/5**), `eval_baseline.py run --split all` (70 pass, 3 `knownGapFixed`, 2 `knownGap`, 21 skipped, 0 failures), **6 sanitized MLflow runs** (`CLEAN`).
- **Remaining external gates (do not start M6 or deploy automatically):** **Proposal C** (record & approve 8-prompt challenge set + multi-speaker audio). Live planner (`gpt-5.4-mini`), Proposal A, and Proposal B are complete (see December 23 update above). See [m5-evaluation.md](m5-evaluation.md) and [readiness.md](readiness.md).

---

## December 20 M4 update

Completed strictly offline (`0` LiveKit Cloud, Gnani, LLM, or TTS calls; frozen corpus and eval dataset untouched):
- **M4.1 Evaluation closure:** verified `rec-0025.wav` (`"duplicate delivery"`, `recording_label_mismatch`, excluded from command WER) and `rec-0012.wav` (`"rename frontend to web app"`, soft `"fr-"` onset, `verified_acoustic_error`) in `evals/audio-corpus/annotations-v1.1.json`. Retained Config C (`keyterms_topic` + neutral topic); added `summarize_with_annotations` (Config C 29-clip hygiene-adjusted: `6/170 = 3.53%` WER, `46/47 = 97.87%` entity recall, `15/15` previously-tested entity recall) and `canonicalMockKey` normalization in `src/m32Evaluator.ts`.
- **M4.2–M4.7 Interaction, recovery, endpointing, startup & UX:** zero-LLM `PendingClarification` state machine (`src/clarification.ts`, `src/App.tsx`, TTL 60 s, revision/project/candidate guards, replacement detection, TTS disabled in LiveKit mode); bounded serial worker queue & `CommandGateway` FIFO (`maxQueueDepth: 8`, `queue_busy`); 9-mode session recovery (`pipeline_reconnecting`, 15 s `pipelineWatchdog`, `VOXRAFT_MAX_STT_RESTARTS=1`, `visibilitychange` lease renewal, `cancelBySession`, reload `outcome_unknown` tombstones); configurable `VOXRAFT_ENDPOINT_STRATEGY` (`adaptive` default, `350 ms` complete / `900 ms` ambiguous, bare correction lead-in guard); 8-stage secret-free startup instrumentation (`VOXRAFT_WORKER_IDLE_PROCESSES=0` default); 10 explicit receipt-grounded UX states separating canvas commit from persistence and suppressing shadow-mode commit claims.
- **Verification:** `npm run typecheck` (0 errors), `npm run build` (succeeded), `npx vitest run` (35 passed / 1 skipped files, 292 passed / 1 skipped tests), `VOXRAFT_EVAL_SPLIT=all npx vitest run src/commandEval.test.ts` (106/106), `node --test evals/livekit/test_m3_mutation_smoke.mjs` (5/5), `backend/tests evals/livekit/` (206 passed, 1 pre-existing `SEC-06` xfail), `voice_agent/tests` (54 passed), `m4_endpointing_eval.py` (exit 0), `eval_baseline.py run --split all` (70 pass, 3 `knownGapFixed`, 2 `knownGap`, 21 skipped, 0 failures), `freeze.py`, `validate`, `audio-check`, and `verify_dispatch.py` all passed.
- **Next gate (Cloud verification completed 21 Dec 2026):** Bounded 2-room M4 Cloud verification (`adaptive` vs. `fixed`, Config C, `52.08 s / 60.0 s` audio, `69.354 s / 150.0 s` room time, `138.708 / 300.0` participant-s, `0` LLM, `0` TTS) completed and verified 4/4 intended actions in both arms (including voice-only clarification with 0 planner calls, `_CORRECTION_LEAD_IN` segment merge, Undo, persistence, and `visibilitychange` lease renewal). `adaptive` cut `final → turn` endpointing wait by **`−417.9 ms` to `−515.1 ms` (−44.9% to −55.7%)**. Both Cloud rooms confirmed absent (`cloudRoomAfter: false`; Room 2 `ended`/`leases: 0`, Room 1 hit the `6 s` `_remove(sid)` timeout under `~6.9 s` Cloud latency and stayed `closing` until emergency cleanup). Evidence: `evals/results/m4-cloud-verification/`. Full details in [m4-evaluation.md](m4-evaluation.md#5-bounded-cloud-verification--run-2-paired-results-adaptive-vs-fixed). Keep N6, multi-speaker corpus + challenge set, production planner evaluation, and the `6 s` `_remove(sid)` timeout tuning open for M5. Do **not** start M5 automatically.

---

## December 20 M3 update

M3's default-off browser RPC mutation path is implemented offline. `VOXRAFT_LIVEKIT_MUTATIONS=1` must be set on both API and worker in LiveKit Gnani mode. The signed worker claim, scoped browser grant, active lease and caller identity checks, strict versioned RPC schemas, frontend canonical scene revision, serialized typed/legacy/LiveKit gateway, receipt cache, reload uncertainty tombstones, and voice destructive-edit guard are in place. The legacy transport and LiveKit shadow mode remain the defaults. See [M3 RPC execution](m3-rpc-execution.md).

Verification: typecheck and build passed; 260 frontend tests, 187 backend tests with one existing xfail, and 43 worker tests passed. Frozen backend evaluation: 70 pass, 3 repaired known gaps, 2 known gaps open, 21 skipped, zero failures. One offline typed Chromium session completed 27/27 commands and correct undo/redo. Two approved Cloud/Gnani rooms ran: the second captured all five turns, but only two intended actions were correct. No LLM call was made. See [M3 Cloud smoke](m3-cloud-smoke.md) and [offline evaluation](m3-evaluation.md).

The user completed all 30 local recording slots. The new manifest validates 30 prepared WAVs totaling 148.33 seconds including 0.5 seconds of added digital silence at each end; original WAVs total 118.33 seconds and are retained under ignored `evals/audio-corpus/audio/original/`. `rec-0006` was replaced and the speaker confirmed its reference transcript. Its new waveform differs from the M2 historical paired smoke. All 30 are one speaker with unknown device and noise metadata. This is **not** a 30-recording provider evaluation, and the previous instruction forbids starting it automatically. The exact M2 provider transcript artifacts are no longer available from their temporary directories, so offline replay against actual hypotheses is pending. The five-recording M2 report remains historical evidence.

Next gates: improve technical entity recall and offline harness checks before seeking fresh approval for another bounded room; recover or newly capture actual M2 provider transcripts; complete the paired 30-recording speech evaluation under separate approval; verify the shutdown race with a real stream; resolve component-boundary and spatial-overlap gaps. N6 stays open under unchanged thresholds for M6. Do not start M4 automatically.

---

## December 19 M2 update

M2's opt-in Gnani worker path, bounded turn assembly, scoped transcript events, read-only shadow classification and ephemeral editor activity display are implemented offline. M1 connection-only mode and the legacy transport remain available. Final checks: frontend typecheck and build passed, 248 frontend tests passed; backend 180 passed with one existing expected failure; worker 37 passed; frozen development command evaluation had 46 passes, four known gaps, 15 skipped and zero failures. The real-speech corpus is empty, so WER and matched legacy/LiveKit speech results remain pending. No M2 provider or Cloud calls were made. N6 remains open under its original thresholds for M6; M3 has not started. See [M2 speech pipeline](m2-speech-pipeline.md) and [M2 evaluation](m2-evaluation.md).

---

## December 19 M1 update

M1 authenticated rooms, isolated worker and opt-in frontend adapter are implemented. The local suites passed with 245 frontend, 179 backend and 17 worker tests. One existing password rate-limit test remains an expected failure. The API-to-worker signed dispatch check passed. Two capped LiveKit Cloud runs on the approved `voiceai` project verified room connection, worker dispatch and readiness, synthetic microphone publication, disconnection, room removal and lease cleanup. No STT, TTS or LLM provider ran. Billed usage was not available from the local CLI. Matched text editing measurements were 55.1/87.4 ms for control and 55.0/91.2 ms for M1 at p50/p95, 81 commands each. Both exceed the historical N6 absolute thresholds, so the gate remains open for M6 evaluation. See [M1 infrastructure](m1-infrastructure.md) and [M1 evaluation](m1-evaluation.md). M2 is unstarted.

The M1 preview requires explicit VOXRAFT_VOICE_TRANSPORT=livekit with the four LiveKit server settings. Legacy remains default. Drain existing room sessions before switching back, since the reaper runs only while the transport is enabled. The worker does no STT, TTS, LLM or canvas RPC. The short-lived join ticket may remain valid for up to 30 seconds if it was never used. Unused ticket revocation remains to be tested separately.

---

The [index and exact commands](README.md) and [verification](baseline-evaluation.md) supersede the historical notes below. M0 only. M1 remains unstarted. SDK metadata now points to Agents and Gnani 1.9.5. Browser timing exceeded N6. Repeat on matched controls. A $0.50 proposed hard stop may truncate planner evaluation. No provider calls approved or made.

---

# Historical M0 handoff

Date: 2026-12-17. Repo: `/home/hexa/DumbHexa/WebDev/voxraft`, branch `main`, base commit `a5a4831`.
Status: **M0 complete. M1 not started.** Do not start M1 until the decisions below are made.

## State of the working tree

- Nothing is committed. All M0 work is untracked and additive. No tracked file was changed (`git diff` is empty).
- To review: `git status --short`. To keep: commit these paths (do not use `git add -A`; `backend/.env` is git-ignored and must stay out):
  `docs/livekit/`, `evals/`, `backend/eval_baseline.py`, `backend/tests/test_eval_dataset.py`, `backend/tests/test_m0_reliability.py`, `backend/tests/test_activity_parser.py`, `src/commandEval.test.ts`, `src/evalHarness.ts`, `src/m0Reliability.test.ts`.
- `evals/results/` is git-ignored except `.gitkeep`; it holds local run output only.
- Nothing was installed in the repo. Playwright core was installed in `/tmp/pw` for the browser harness (safe to delete).
- No `.env` file was read. No paid or provider call was made.

## Read first

1. `docs/livekit/README.md` (index, evidence labels, reproduce commands)
2. `docs/livekit/integration-design.md` (recommended approach, contracts, spikes)
3. `docs/livekit/acceptance-criteria.md` and `migration-roadmap.md`
4. `docs/livekit/reliability-audit.md`, `architecture-audit.md`, `baseline-evaluation.md` as reference

## Verified baseline (final tree)

| Check | Result |
| --- | --- |
| `npm run typecheck` | clean |
| `npx vitest run` | 232 passed (143 original, 75 command eval, 14 reliability) |
| `npm run build` | succeeds |
| `cd backend && ./.venv/bin/python -m pytest -q` | 151 passed, 5 xfailed |
| `eval_baseline.py run --split all` | 70 pass, 5 knownGap, 21 skipped, 0 failures |
| `python3 evals/command-eval/v1/tools/freeze.py` | frozen and consistent |
| Browser E2E (typed, local parser, n=81) | submit-to-log p50 43.9 ms, p95 53.7 ms; 81/81 ok |

`uv` is not installed here; use `backend/.venv/bin/python`.

## Decisions the next owner must make

1. **Worker hosting:** LiveKit Cloud-hosted (recommended for M1 to M6) versus self-hosted. Cloud-hosted puts the Gnani key in LiveKit secrets and sends audio through LiveKit. Record the decision.
2. **Approve a real planner run?** About 36 requests, estimated $0.16, cap $0.50. Call `plan()` directly, because the per-user daily AI limit over HTTP is 20. Needs `OPENAI_API_KEY` from `backend/.env`.
3. **Accept losing live partial captions?** The Gnani LiveKit plugin returns no interim transcripts.
4. **Triage the findings** in `reliability-audit.md` and the 7 known gaps (`baseline-evaluation.md`, section 7) into milestones or accept them.

## Open blockers for the numeric gates

- **B1:** 30 or more real-voice utterances through the current relay (use `eval_baseline.py activity`).
- **B2:** real planner baseline (decision 2).
- **B3:** consented recordings for WER. The voice quota is 5 sessions per account per day, so use several test accounts or a test-only limit.
- **Spikes S1 to S10** in `integration-design.md`. S1, S2, S4, S5, S6, S8, S9 gate M1 or M2.

## Key facts that affect M1 to M3

- The frontend scene is canonical. The deterministic "local parser" is backend code behind `/api/plan`, not frontend code.
- The scene has no revision, command ID or idempotency key. Staleness is object identity in nine places in `App.tsx`.
- Seams to extract in M3 (behavior-preserving): `applyActions` (tail of `applyCommand`, `App.tsx:399-418`), `getSceneContext` (`App.tsx:383`), `commitScene` with a revision counter.
- `App.tsx` and `SiteApp.tsx` have no tests. Add App-level tests before refactoring.
- `resolvePlannedActions` depends on the user's command text. Forward the transcript, not bare actions.
- RPC payload limit is 15 KiB, so the scene cannot travel over RPC.
- Cloud Run: a service is CPU-throttled outside requests and gets a 10 second SIGTERM window; worker pools exist but have the same window.
- Keep the current relay and REST fallback behind a flag until M7 sign-off.

## Five tracked-by-test defects (strict xfail in `backend/tests/test_m0_reliability.py`)

SEC-01 (body buffered before auth), SEC-02 (spoofable `X-Forwarded-For`), SEC-06 (no `change-password` limit), REL-01 (production boot allows SQLite), REL-12 (voice lease leak). When one is fixed, its strict xfail fails; remove the marker and update the audit entry.

## Known weaknesses of the M0 assets

- Dataset v1.0.0 has no "must not ask" negative clarification cases and no conversational category. Add both in v1.1 (a version bump regenerates the manifest).
- Three held-out cases were observed (connection-009, review_design-005, spatial-006); treat them as seen.
- `src/evalHarness.ts` extracts routing predicates from `App.tsx` source text and fails loudly if they move. Exporting them is the proper fix.
- The `view` timer is a two-frame floor, not paint time. Add a real render measurement.
- Agent summaries reported 84 text and 12 voice cases; the dataset has 87 text and 9 voice. The docs use the dataset counts.

## Suggested first steps for M1

1. Make decisions 1 and 3 above and close spikes S2, S4, S5, S6, S8, S9.
2. Add the `DATABASE_URL` fail-closed check (REL-01) and the anonymous-body guard pattern (SEC-01) before adding the token endpoint.
3. Implement `POST /api/livekit/token` per `integration-design.md` section 4.1, with tests extending `test_m0_reliability.py` for gate C2.
4. Add a worker skeleton that validates identity from job metadata and exits cleanly (gate C7).
5. Re-run the N1 to N6 gates and write the M1 report against this baseline.
