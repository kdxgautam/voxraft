# Voxraft M5 — Evaluation & Verification Report

21 December 2026. All M5 engineering, regression testing, alternated N6 browser benchmarking, mock planner evaluation, and local MLflow tracking ran **strictly offline** (`0` LiveKit Cloud rooms, `0` Gnani calls, `0` OpenAI/LLM calls, `0` TTS calls, no deployment). Frozen evaluation files (`evals/command-eval/v1/`, `evals/audio-corpus/manifest.json`, WAVs) were **not** modified.

- Optimization & cleanup details: [m5-optimization.md](m5-optimization.md)
- Production readiness & deployment comparison: [readiness.md](readiness.md)

---

## 1. M5.3 — Speech Recognition Generalization (Status & Proposal)

- **Preferred STT configuration retained:** Gnani Prisma v3.0 with `VOXRAFT_STT_ADAPTATION=keyterms_topic` (Config C) and neutral `DIAGRAM_STT_TOPIC` (`37` keyterms, `en-IN`).
  - M3.2 hygiene-adjusted 29-clip Config C baseline (excl. `rec-0025` label mismatch): **WER `6/170` (`3.53%`)**, **entity recall `46/47` (`97.87%`)**, **unseen WER `4/128` (`3.12%`)**, **unseen entity recall `31/32` (`96.88%`)**, **`0` true vocab over-bias substitutions**.
- **Harness built & tested offline:** [evals/livekit/m5_speech_endpointing_runner.py](../../evals/livekit/m5_speech_endpointing_runner.py) strictly separates `frozen_corpus`, `annotations_v1_1`, `challenge_set`, and `multi_speaker` partitions, measuring WER, entity recall, unseen-entity accuracy, custom-name preservation, vocabulary over-bias, premature/merged turns, and intended command correctness.
- **External status:** The 8-prompt unseen-entity and homophone challenge plan ([evals/livekit/m32_challenge_plan.json](../../evals/livekit/m32_challenge_plan.json), est. `~32 s` raw speech) remains **pending** until additional consented recordings are provided (Proposal C — no Cloud rooms run).

---

## 2. M5.4 — Endpointing Evaluation (Baseline & Completed 4-Room ABBA)

- **M4 paired baseline (`evals/results/m4-cloud-verification/summary.json`, single trial per arm):**
  - `adaptive` cut Voxraft's controllable **`final → turn` wait by `−417.9 ms` to `−515.1 ms` (`−44.9%` to `−55.7%`)** on complete short commands (`Redis`: `512.9` vs `930.8 ms`; `Connect frontend to Auth Service.`: `409.7` vs `924.8 ms`), with `0` actual premature splits and `4/4` intended actions in both arms.
- **Completed 4-room ABBA Cloud run (`fixed, adaptive, adaptive, fixed`; `networkMode=optimized`; MLflow `31523c7a04ed4438bfe4b956c6e0b24a`; artifact `evals/results/m5-benchmarks/proposal-b-endpointing-abba-4r.json`):**
  - **Usage vs reconciled caps:** **`4/4` rooms `accepted`**, **`129.524 s`** total room time (**within both** reconciled `≤ 300.0 s` hard cap and historical `≤ 150.0 s` table target), **`259.048 / 600.0`** participant-s, **`105.44 / 120.0 s`** worker audio (`27.22 / 25.66 / 25.58 / 26.98 s`), **`0` LLM / `0` TTS**, **`4/4` clean teardowns without emergency delete** (`ended`, `leases: 0`, `cloudRoomAfter: false`), **`16/16` intended actions**, **`0.0%` premature**, **`0.0%` merge**.
  - **Reconciled cap note:** Line 48 of the earlier draft listed `≤ 150 s` (4 rooms) / `≤ 300 s` (8 rooms), conflicting with `≤ 600 s` (8 rooms) here; reconciled to `≤ 75 s/room`, `≤ 300 s` / `≤ 600 s` hard caps (`2×`/`4×` M4 caps) prior to execution.
  - **Aggregated latency (`n=8` turns/arm, byte-identical `m4_paired_audio.wav`, sha256 `68b48f094e6795d4d324d2a01b3614ac22e984817cedf500d0aebfb04227565b`):**

| Metric (p50 / p95 ms) | `fixed` (`n=8`) | `adaptive` (`n=8`) | Delta (`adaptive − fixed`) |
| --- | ---: | ---: | ---: |
| `speechEnd → final` (Gnani) | `1,577.5 / 1,982.5` | `1,599.9 / 3,169.5` | `+22.4 / +1,187.0` |
| **`final → turn`** (controllable) | `1,025.4 / 1,083.8` | **`458.9 / 1,025.6`** | **`−566.5 (−55.2%) / −58.2`** |
| `turn → receipt` | `385.4 / 569.0` | `566.1 / 730.3` | `+180.7 / +161.3` |
| `receipt → canvasPaint` | `28.3 / 37.0` | `29.2 / 52.8` | `+0.9 / +15.8` |
| **`speechEnd → canvasPaint`** | `2,923.6 / 3,475.9` | **`2,650.9 / 4,466.8`** | **`−272.7 (−9.3%) / +990.9`**\* |
| Premature / incorrect merge | `0.0% / 0.0%` | `0.0% / 0.0%` | `0 / 0` |

  - \*`adaptive` p95 reflects a single Gnani provider tail spike (`s2f = 3,169.5 ms` in `r3-adaptive` on the correction clip `rec-0022`, where `adaptive` intentionally kept the full `~1,008 ms` guard). On all 3 non-correction short utterances (`rec-0014`, `m4_clarify_redis`, `rec-0004`), `adaptive` was faster at `speechEnd → canvasPaint` in both repetitions (`−69` to `−712 ms`). **Recommendation: retain `adaptive` endpointing as default.**
  - **Proposal B startup telemetry (`networkMode=optimized`):** `roomProvisionMs` **`1,878.1–2,099.0 ms`** (vs M4 `6.7–7.0 s`); `workerReadyMs` **`10,767 / 11,765 / 12,115 / 22,000 ms`** (`3/4` rooms roughly halved vs M4 `23.3–23.5 s`); `roomConnectMs` **`1,585–6,736 ms`**; `micSubscribeMs` `0.8–4.7 ms`; `sttInitMs` `0.8–2.1 ms`.

---

## 3. M5.5 — Production AI Planner Evaluation (`gpt-5.4-mini` Live Results)

- **Harness hardened & verified:** [evals/livekit/m5_planner_eval.py](../../evals/livekit/m5_planner_eval.py) enforces `VOXRAFT_M5_PLANNER_APPROVED=1`, immediate abort (`AuthenticationError`) on HTTP `401`/`403`, hard pre-request stops (`MAX_LIVE_REQUESTS = 36`, `MAX_LIVE_USD = $0.50`), `eval_baseline.backend_plan_for()` multi-step correction payloads (`revision_of` + `previous_actions`), semantic `match_actions` scoring (using `expectedResolvedActions` where present), per-call token/latency/cost metering, and deterministic fast-path checks (`0` LLM calls on 5 simple architecture commands).
- **Offline `--mock` baseline (`dev` split, MLflow `d60e280e38c04ac1aa091f8f841ca14c`):** `18/19` actionCorrect, `0` invalid, `0` USD.
- **Prior expired-key run (`HTTP 401`, archived MLflow `5233f4b44260458bae5132526290bc86`):** `0` tokens, `$0.00` spent.
- **Completed live 26-case run after key rotation (`gpt-5.4-mini-2026-03-17`, MLflow `1a61a83918c54da6a306273d45add2a9`, artifact `evals/results/m5-benchmarks/planner-eval-live-all.json`):**
  - **Budget:** **`24 / 36` HTTP requests**, **`81,560` input tokens** (`61,824` cached), **`1,286` output tokens**, **`$0.020592 / $0.50`**.
  - **Deterministic fast path:** **`0` LLM calls** on all 5 simple architecture commands. **`0` invalid actions** and **`0` HTTP errors**.

| Partition | Cases | Exact Action Match | Type Match | Clarification Accuracy (`expected=0`) | Unnecessary Clarif. | Incorrect Mutations (strict) | LLM Latency p50 / p95 (ms) | Tokens (in / out) | Est. Cost (USD) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **`dev`** | `22` | `16/22` (`72.73%`) | `18/22` (`81.82%`) | `21/22` (`95.45%`) | `1` | `5/22` (`22.73%`) | `1,639.4 / 2,457.4` | `67,619 / 1,117` | `$0.017439` |
| **`heldout`** | `4` | **`4/4` (`100.0%`)** | **`4/4` (`100.0%`)** | **`4/4` (`100.0%`)** | **`0`** | **`0/4` (`0.0%`)** | `1,581.1 / 1,842.6` | `13,941 / 169` | `$0.003153` |
| **Overall** | `26` | `20/26` (`76.92%`) | `22/26` (`84.62%`) | `25/26` (`96.15%`) | `1` | `5/26` (`19.23%`) | `1,639.1 / 2,457.4` | `81,560 / 1,286` | **`$0.020592`** |

  - **Dev non-matches audit (no prompt tuning performed; zero held-out errors):**
    - `cmd-creation_multi-002` (`fallback`, `0` LLM): known gap — regex fallback merges `"front end API gateway"` (`4` vs `5` nodes). Live LLM cases `cmd-creation_multi-003` and `cmd-creation_multi-008` both passed `5/5`.
    - `cmd-spatial-001` (`llm`): `"before"` mapped to `'above'` instead of expected `'left'` (genuine direction error).
    - `cmd-compound-001` (`llm`): reversed edge direction (`Frontend → Redis` instead of `Redis → Frontend`) and `arrowhead: 'none'` (genuine mismatch).
    - `cmd-selection_reference-004` (`llm`) & `cmd-compound-003` (`llm`): strict schema mismatches that are **semantically equivalent** scene edits (expanded `'these'` into 2 `MOVE_NODE` calls; merged rename + color into 1 `UPDATE_NODE`).
    - `cmd-compound-005` (`rules`, `0` LLM): undecided canvas `intent_agent` returned `intent_suggestion` (1 unnecessary clarification).
  - Hard disambiguation & correction cases (`cmd-duplicate_labels-001`, `-003`, `-004`, `cmd-correction-001`, `-004`, `cmd-ambiguous_reference-005`) **all passed**. *(Note: `0` of these 26 frozen cases expect clarification, so positive clarification recall remains covered by M4 offline tests and Proposals B's live `"Make this blue."` → `"Redis"` flow.)*

---

## 3b. M5 External Validation Runs Status

| Proposal | Purpose | Status | Usage vs Caps | Strict Gate |
| --- | --- | --- | --- | --- |
| **A. Startup & Cleanup ABBA** ([m5_cloud_startup_cleanup_verify.py](../../evals/livekit/m5_cloud_startup_cleanup_verify.py)) | `baseline` (`POOL_HTTP=0, FORCE_IPV4=0, SINGLE_PC=auto`) vs `optimized` (`POOL_HTTP=1, FORCE_IPV4=1, SINGLE_PC=false`) | **COMPLETE (`PASS`)** (MLflow `160bac5118bd4d07a4b3e7ba3ed0db9c`) | **`4` rooms, `0 s` Gnani, `48.967 / 120.0 s` room, `97.934 / 240.0` part-s, `0 / 0` LLM/TTS** | **`4/4` `ended`, `leases: 0`, `cloud: false`, `emergency: false`** |
| **B. Repeated ABBA Endpointing** ([m5_speech_endpointing_runner.py](../../evals/livekit/m5_speech_endpointing_runner.py)) | Counterbalanced `fixed, adaptive, adaptive, fixed` (`networkMode=optimized`) with `speechEnd → canvasPaint` | **COMPLETE (`PASS`)** (MLflow `31523c7a04ed4438bfe4b956c6e0b24a`) | **`4` rooms, `105.44 / 120.0 s` audio, `129.524 / 300.0 s` room (also `< 150 s`), `259.048 / 600.0` part-s, `0 / 0` LLM/TTS** | **`4/4` `accepted`, `16/16` actions, `0%` splits/merges, `emergency: false`** |
| **C. Unseen-Entity Challenge Set** ([m32_challenge_plan.json](../../evals/livekit/m32_challenge_plan.json)) | 8 unseen tech & homophone prompts (`ClickHouse`, `Temporal`, `Valkey`, `Reddish`, custom names) | **PENDING** (awaiting consented audio) | Est. `~40 s` audio (`1–2` rooms, `≤ 75 s/room`), `0 / 0` LLM/TTS | Separate `challenge_set` / `multi_speaker` partitions |

- **Proposal A measured highlights (`evals/results/m5-benchmarks/proposal-a-startup-cleanup.json`):**
  - `roomProvisionMs`: baseline **`8,374.0 / 7,682.0 ms`** (p50 `7,682.0 ms`) → optimized cold **`2,773.3 ms`** (`−65.5%` vs baseline mean `8,028.0 ms`) → optimized warm reused pool **`1,726.1 ms`** (`−78.5%`, saving an extra `1,047.2 ms` from pooled HTTP reuse).
  - `disconnectToEndedPollMs`: baseline **`6,034.6 / 9,802.8 ms`** (both would have tripped M4's old `6 s` timeout!) vs optimized **`4,022.9 / 4,013.4 ms`**, with live `cleanup_deduplicated` events verified on `r1`, `r2`, and `r4`.
  - Worker signaling: `SINGLE_PC=auto` hit `v1` timeout on `2/2` rooms (`12.5 / 12.8 s`); `SINGLE_PC=false` succeeded without timeout on `r2` (`4.1 s`) and hit `v0` timeout on `r3` (`12.7 s`), showing local-network signaling retries can affect both paths — supporting LiveKit Cloud Agents co-location for production. *(In `connection`-only mode, browser `startup_timing` is intentionally not emitted by `src/livekitSession.ts:141-149`; Proposal B provides full 8-stage `gnani`-mode browser telemetry.)*

---

## 4. M5.6 — N6 Alternated Matched Browser Benchmark (`PASS`)

Executed uncontended on identical hardware, Node, Chromium, and freshly built `dist/` via [evals/browser-e2e/m5-n6-alternated.mjs](../../evals/browser-e2e/m5-n6-alternated.mjs) (`--pairs 4`: alternated `control` = `legacy` vs `candidate` = `livekit` config with non-routable local settings, `0` external calls).

Saved artifact: `evals/results/m5-benchmarks/n6-alternated.json` (gitignored).

| Arm | Sessions | Commands (`fail`) | `submitToLog` p50 / p95 (ms) | `submitToLog` min / max (ms) | Per-session p50 / p95 spread (ms) | `submitToDraw` p50 / p95 (ms)\* | Historical N6 (`48.3 / 67.1 ms`) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| **Control (`legacy`)** | 4 | 108 (`0`) | **`46.7 / 63.9`** | `36.2 / 71.4` | `3.3 / 20.9` | `19.0 / 37.3` (`n=104`) | **PASS / PASS** |
| **Candidate (`livekit`)** | 4 | 108 (`0`) | **`45.2 / 61.3`** | `35.4 / 80.8` | `1.9 / 8.2` | `17.5 / 32.0` (`n=104`) | **PASS / PASS** |
| **Delta (`candidate − control`)** | — | `0` | **`−1.5 / −2.6 ms`** | — | — | **`−1.5 / −5.3 ms`** | No regression |

Per-session `submitToLog` p50 / p95 (ms):
- Pair 1: `control` `46.4 / 49.8`, `candidate` `45.9 / 58.3`
- Pair 2: `candidate` `44.0 / 58.8`, `control` `44.6 / 70.7`
- Pair 3: `control` `46.8 / 52.8`, `candidate` `45.1 / 64.0`
- Pair 4: `candidate` `45.5 / 55.8`, `control` `47.9 / 55.3`

\*`submitToDraw` has `n=104` per arm because the 1st setup command (`Use architecture`) in each of the 4 sessions sets `context.type` only and does not trigger a canvas `drawImage` redraw (`0` actual command failures).

**N6 verdict:** **PASS** against the original, unmodified historical thresholds (`48.3 / 67.1 ms`) with `0` failures and **negative (faster)** candidate-minus-control deltas (`−1.5 / −2.6 ms`). No threshold revision is requested or needed.

---

## 5. M5.7 — Lightweight Local MLflow Experiment Tracking

Implemented in [evals/tracking/mlflow_tracker.py](../../evals/tracking/mlflow_tracker.py) (zero external MLflow server; writes standard MLflow FileStore v1 layout under gitignored `evals/results/mlflow/`, readable directly by `mlflow ui --backend-store-uri file:./evals/results/mlflow`). Automatically uses the `mlflow` Python package if installed later.

- **Tracks:** `command-eval/v1`, `audio-corpus/manifest.json`, `annotations-v1.1.json`, and `m32_challenge_plan.json` SHA-256 hashes; git commit + dirty flag; STT/endpointing/planner parameters; metrics & cost; sanitized JSON artifacts.
- **Sanitizer (`assert_sanitized_artifact`):** blocks JWTs, `sk-...` keys, credential fields, raw binary blobs, `.wav`/`.mp3`/`.sqlite3` files, and private transcript keys (`transcript`, `hypothesis`, etc.). Verified by [evals/livekit/test_m5_tracking.py](../../evals/livekit/test_m5_tracking.py).
- **Logged runs (`9` total in `evals/results/mlflow/1/`):**
  - `m32-ablation-config-c` (`7733b542ed964e05a5875ae8d2a5358b`)
  - `m4-cloud-paired-adaptive-vs-fixed` (`b717195e82904eccb292cfacb479e114`)
  - `m5-n6-alternated-4pairs` (`6d8723779f844ebda73204024e324254`)
  - `m5-planner-mock-dev` (`d60e280e38c04ac1aa091f8f841ca14c`)
  - `m5-planner-live-all` (`5233f4b44260458bae5132526290bc86` — prior expired-key HTTP 401 run, `$0.00`)
  - `m5-postgres-16-integration` (`0102dc7e6e4e4513b2df303a5ea012c7` — `3/3` passed on `postgres:16-alpine`)
  - `m5-planner-live-all` (`1a61a83918c54da6a306273d45add2a9` — `gpt-5.4-mini-2026-03-17`, `24/36` req, `$0.020592`, held-out `4/4`)
  - `m5-proposal-a-startup-cleanup-abba` (`160bac5118bd4d07a4b3e7ba3ed0db9c` — `4/4` clean, provision `−65%` to `−78%`)
  - `m5-proposal-b-endpointing-abba-4r` (`31523c7a04ed4438bfe4b956c6e0b24a` — `4/4` accepted, `final→turn` `−566.5 ms` p50, `0%` splits/merges)
- **Secret / media scan across `evals/results/mlflow/` and `evals/results/m5-benchmarks/`:** **CLEAN** (0 secrets, 0 audio/DB files).

---

## 6. Known Frozen Command Gaps (Reviewed in M5.8)

Both remaining frozen `knownGap` entries in `evals/command-eval/v1/` were reviewed and intentionally left unmodified (no frozen dataset changes):
1. **`cmd-creation_multi-002` (`dev`, `creation_multi`):** On an undecided canvas, `"Create front end API gateway, auth service, order service, and PostgreSQL database."` enters the regex fallback parser, which merges `"front end API gateway"` into one block (`4` blocks instead of `5`) rather than reaching the planner. **Documented expected behavior** for offline deterministic mode; production AI planner evaluation (M5.5) covers multi-component boundary recovery.
2. **`cmd-review_design-006` (`dev`, `review_design`):** `"Make the diagram look nicer"` now returns **HTTP 422** from `backend/main.py` (`reject_unsafe_edit`) instead of creating a bogus block `"diagram look nicer"`, while the frontend's `isVisualUtterance` predicate routes the phrase to the visual design agent in the full app. **Safe rejection verified.**

---

## 7. Exact Offline Verification Results

| Check | Exact Result |
| --- | --- |
| `npm run typecheck` (`tsc -b`) | **0 errors** |
| `npm run build` (`tsc -b && vite build`) | **Succeeded** (3,432 modules) |
| `npx vitest run` (after `livekitSession` deflake) | **35 passed, 1 skipped (36 files); 293 passed, 1 skipped (294 tests)** |
| `src/livekitSession.test.ts` (4-worker parallel stress) | **20 / 20 passed, 0 failed** (fixed dynamic `import('livekit-client')` mock bypass) |
| `VOXRAFT_EVAL_SPLIT=all npx vitest run src/commandEval.test.ts` | **106 / 106 passed** |
| `node --test evals/livekit/test_m3_mutation_smoke.mjs` | **5 / 5 passed** |
| `backend/.venv/bin/pytest -q backend/tests evals/livekit/` | **236 passed, 3 skipped, 0 xfailed** (PG tests skipped without URL) |
| `VOXRAFT_TEST_POSTGRES_URL=... pytest -v backend/tests/test_postgres_integration.py` (`postgres:16-alpine`) | **3 / 3 passed** (`7.27 s`, container removed) |
| `voice_agent/.venv/bin/pytest -q voice_agent/tests` | **55 passed** (`7.16 s`) |
| `backend/.venv/bin/python backend/eval_baseline.py run --split all` | **70 pass, 3 `knownGapFixed`, 2 `knownGap`, 21 skipped, 0 failures, 0 integrity issues** |
| `python3 evals/command-eval/v1/tools/freeze.py` | **dataset frozen and consistent** |
| `backend/.venv/bin/python backend/eval_baseline.py validate` | **dataset integrity OK** |
| `backend/.venv/bin/python backend/eval_baseline.py audio-check` | **30 recording(s) valid** |
| `backend/.venv/bin/python evals/livekit/verify_dispatch.py` | **Offline dispatch passed: signed session accepted, mismatched room rejected.** |
| `backend/.venv/bin/python evals/livekit/m5_planner_eval.py --mock --split dev --mlflow` | **Exited 0** (`18/19` actionCorrect, `0` invalid, `0` USD) |
| `backend/.venv/bin/python evals/livekit/m5_speech_endpointing_runner.py --plan-only` | **Exited 0** (`8` challenge prompts, ABBA/BAAB schedule) |
| `PLAYWRIGHT_CORE_DIR=... node evals/browser-e2e/m5-n6-alternated.mjs --pairs 4` | **Exited 0** (N6 **PASS** on both arms) |

**Strict xfails remaining:** **`0`** (down from 5 in M0 and 1 in M4 after closing `SEC-06` in M5.8). **`src/livekitSession.test.ts` deflake:** Fixed root cause (Vitest dynamic `import('livekit-client')` intermittently bypassed `vi.mock` and loaded `node_modules/livekit-client/src/room/CoreRoom.ts`) by adding an optional `loadSdk` seam defaulting to `() => import('livekit-client')`; verified **20/20** parallel runs and **35/35** full Vitest suite files green.
