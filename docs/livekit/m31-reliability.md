# Voxraft M3.1 — Speech-to-Action Reliability

20 December 2026. All M3.1 implementation and verification ran **100% offline**. No LiveKit Cloud room, Gnani request, or LLM provider call was made. No file under `evals/command-eval/v1/` or `evals/audio-corpus/` was modified. M4 has **not** started. N6 remains open for M6.

## 1. Root-cause analysis and failure attribution

| Smoke / Clip | Human reference | Gnani final STT | Primary attribution | Root cause |
| --- | --- | --- | --- | --- |
| Smoke 2 / `rec-0007` | “add redis” | “Add raisins.” | **Recognition + Execution safety** | `voice_agent/worker.py` initialized `gnani.STT` without `keyterms` or `topic`, even though `livekit-plugins-gnani==1.9.5` already exposes both. Then the local fast path committed `ADD_NODE {label: "raisins"}` immediately with no phonetic/vocabulary check. |
| Smoke 1 / `rec-0007` | “add redis” | “Add radish.” | **Recognition + Execution safety** | Same missing `keyterms`/`topic` adaptation and missing label safety preview; created wrong node **radish**. |
| Smoke 2 / `rec-0014` | “make this blue” | “Make this believe.” | **Recognition** (handled safely) | Provider misrecognition; rejected by backend HTTP 422 with zero mutation. Now also explicitly rejected client-side with a clear `unsupported_style` reason. |
| Smoke 2 / `rec-0022` | “No, use Redis instead” | “No. Use radix instead.” | **Recognition + Planning / Error reporting** | Misrecognition missed the authored Redis mock and hit backend HTTP 503 (`Corrections require a configured AI planner.`). `App.tsx` only mapped HTTP 422, so `CommandGateway` exposed a generic `ApiError` receipt reason. |
| Smoke 2 / post-speech | Final persistence poll | N/A | **Harness** | `m3_mutation_smoke.mjs` constructed `new URL(location.pathname)` without a base origin, failing after all 5 turn/receipt pairs were captured and skipping `DISCONNECTING` lifecycle capture. |
| Cross-env check | `verify_dispatch.py` | N/A | **Offline test drift** | `evals/livekit/verify_dispatch.py` omitted `'project_id'` when calling `livekit_sessions._provision(...)` (fixed offline). |

## 2. Gnani Prisma v3.0 & `livekit-plugins-gnani==1.9.5` adaptation audit

Verified directly from installed SDK source (`voice_agent/.venv/lib64/python3.12/site-packages/livekit/plugins/gnani/stt.py`) and `lk docs get-page /agents/models/stt/gnani`:

| Capability | Provider / Plugin support (`livekit-plugins-gnani==1.9.5`) | Evidence |
| --- | --- | --- |
| Key-term boosting (`keyterms`) | **VERIFIED — EXPOSED** (`prisma-v3.0`, up to 200 terms, no `<\|`/`\|>`). Sent on WS upgrade header `keyterms` AND updated mid-stream via `update_options(keyterms=...)` -> `{"type": "update_settings", "bias": {"list": [...]}}`. | `stt.py` lines 261–262, 359–360, 407–408, 517–554, 768–773 |
| Domain/topic context (`topic`) | **VERIFIED — EXPOSED** (`prisma-v3.0`, up to 1,600 chars, no `<\|`/`\|>`, fixed per WS connection). | `stt.py` lines 263–269, 361–362, 409–410 |
| Previous context (`previous_text`) | **VERIFIED — EXPOSED** (`prisma-v3.0`, last 600 chars, fixed per WS connection). Not enabled yet to avoid polluting short independent commands with stale misrecognitions. | `stt.py` lines 270–274, 363–364, 411–412 |
| Alternative hypotheses (n-best) | **VERIFIED — NOT EXPOSED**. Plugin returns a single `SpeechData` alternative per final segment. | `stt.py` lines 1084–1097 |
| Real STT confidence scores | **VERIFIED — NOT EXPOSED**. Plugin hardcodes `confidence=1.0`. Voxraft never relies on STT confidence. | `stt.py` line 1094 |

**Adapter decision:** No custom Gnani WebSocket adapter is required for key-term boosting or topic context—both are already exposed in `livekit-plugins-gnani==1.9.5`. Note that LiveKit's prose doc `/agents/models/stt/gnani` lags behind the installed plugin source on these options.

### Changes wired in M3.1

- [`src/keyTerms.ts`](../../src/keyTerms.ts): preserved backward-compatible `keyTerms(scene)` (`<= 40` terms) and added `TECHNICAL_KEYTERMS` + `livekitKeyTerms(scene)` (up to 64 sanitized canvas + technical terms).
- [`src/voiceRpc.ts`](../../src/voiceRpc.ts): added optional `keyterms` field to `voiceSnapshotResponseSchema` (backward-compatible).
- [`src/App.tsx`](../../src/App.tsx): returned `keyterms: livekitKeyTerms(snapshot.scene)` in `vx.scene.snapshot.v1` and logged `turnId`/`sequence` in `voice.command` events.
- [`voice_agent/worker.py`](../../voice_agent/worker.py): added `DIAGRAM_STT_TOPIC`, `DEFAULT_STT_KEYTERMS`, and `sanitize_keyterms(...)`; passed `keyterms` + `topic` to `gnani.STT(...)`; dynamically merged snapshot keyterms and invoked `recognizer.update_options(keyterms=...)` only when changed.

## 3. Context-aware command interpretation & safe execution policy

Implemented in [`src/semanticSafety.ts`](../../src/semanticSafety.ts) as a pure, deterministic, zero-network guard invoked before `/api/plan` inside `App.tsx` (without relying on STT confidence scores and without silently rewriting transcripts):

- **Signals used:** existing canvas node/group/container names, diagram type (`architecture`/`mixed` vs `mindmap`/`brainstorming`), technical component vocabulary + head nouns (`Service`, `API`, `Gateway`, `Database`, etc.), deterministic phonetic skeleton (`phoneticKey`) + Levenshtein similarity, curated ASR confusion index (candidates only, never silent replacement), and previous unchanged command context (`lastApplied`).
- **Policy rules:**
  1. **Destructive voice edits** (`delete`, `remove`, `clear`, `wipe`, `disconnect`, `unlink` on `source === 'livekit'`, excluding `undo`/`redo`) are rejected with typed-confirmation instructions.
  2. **Unsupported style edits** (e.g., `"Make this believe."`) are rejected immediately with `unsupported_style` and zero mutation; valid colors, shapes, review/layout/design phrases, and `"Make me a sandwich"` keep their existing routing.
  3. **Existing-element near-misses** (e.g., `"Connect frontend to off service"`) ask for confirmation with the closest canvas node(s) instead of failing or guessing.
  4. **Correction replacement labels** (e.g., `"No. Use radix instead."` after `"Add Kafka"`) check phonetic/technical proximity and propose `"Redis"` (or allow `"keep radix"`).
  5. **Voice `ADD_NODE` labels:** exact technical terms, existing canvas labels, and multi-word technical phrases go straight down the fast path. Near-misses (`"raisins"`, `"radish"`) ask `"Did you mean “Redis”? … or “keep raisins” to create it as heard."`. Unfamiliar single words on `architecture`/`mixed` trigger a preview confirmation (skipped on `mindmap`/`brainstorming`). **Typed commands always allow arbitrary custom nodes immediately.**
- **Structured error receipts:** `CommandGateway` now permits `'failed'` in `ExecutionResult` so `App.tsx` maps HTTP 503 to `planner_unavailable: Corrections require a configured AI planner.` (and 429 to `rate_limited: ...`) instead of leaking generic `ApiError`.
- **Stray STT punctuation fix:** `normalize` in `src/targetResolver.ts` and `clean` in `backend/main.py` now strip `[.,]?` after leading articles (`the.`, `a.`, `an.`).

## 4. Harness hardening (Task 1)

- Extracted pure helpers in [`evals/livekit/m3_smoke_helpers.mjs`](../../evals/livekit/m3_smoke_helpers.mjs): `buildProjectPersistenceUrl` (always uses an explicit base origin), `extractProjectId`, `matchTurnReceipt` (ignores replay/conflict probes and enforces `turnId` binding), `validateFiveTurnAttribution`, `validatePersistedScene`, and `pollProjectPersistence`.
- Updated [`evals/livekit/m3_mutation_smoke.mjs`](../../evals/livekit/m3_mutation_smoke.mjs) to poll the validated URL and wait up to 3 s for `DISCONNECTING` lifecycle events + best-effort persistence fetch inside `catch`.
- Extracted `verify_manifest_clips` and `build_acceptance_report` in [`evals/livekit/m3_mutation_smoke.py`](../../evals/livekit/m3_mutation_smoke.py).
- Added offline tests: [`evals/livekit/test_m3_mutation_smoke.mjs`](../../evals/livekit/test_m3_mutation_smoke.mjs) (`5/5`, including a local `node:http` polling test returning rev 9 → rev 10) and [`evals/livekit/test_m3_mutation_smoke.py`](../../evals/livekit/test_m3_mutation_smoke.py) (`6/6`, verifying approval guard, replay/conflict/duplicate/stale-persistence rejection, cap checks, and real 5-clip manifest hashes).

## 5. Offline semantic evaluation (Task 5)

Evidence class: **OFFLINE_DETERMINISTIC** (real frontend `evaluateSemanticSafety` + `resolveClarificationAnswer` + `CommandGateway` + `resolvePlannedActions` + `execute` + `replaceLastEdit`, local parser + authored Redis correction mock; no live audio or LLM).

| Metric | M3 Smoke 2 (measured live, pre-M3.1) | M3.1 offline replay (same STT errors) | M3.1 offline replay (human references) |
| --- | ---: | ---: | ---: |
| Intended final actions | 2/5 (40%) | 4/4 actionable recovered after clarification (`rec-0014` safely rejected) | **5/5 (100%)** |
| Incorrect mutation rate | 1/5 (20%) — wrong `raisins` node (Smoke 1: 1/4 = 25% `radish`) | **0/5 (0%)** | **0/5 (0%)** |
| Misrecognition clarification correctness | 0/3 (no safety check) | **3/3 (100%)** — `raisins`, `radish`, `radix` all suggest `Redis` | N/A (exact) |
| Unnecessary clarification rate (fast path + typed custom) | N/A | **0/12 (0%)** (9 fast-path voice + 3 typed custom) | **0/12 (0%)** |
| Correction handling (`Add Kafka` → `No, use Redis instead`) | Blocked by STT error + no planner | Clarifies `radix` → `Redis`, replaces Kafka atomically | Verified offline in both frontend (`replaceLastEdit` + atomic Undo) and backend (`test_m31_semantic.py`, mocked planner) |
| Custom node preservation (`keep raisins` / typed `Add Zephyr`) | Unchecked | `keep raisins` creates `raisins`; typed `Add Zephyr` bypasses preview | Verified |

`M31_SEMANTIC_EVAL_METRICS` output from [`src/m31SemanticEval.test.ts`](../../src/m31SemanticEval.test.ts):
`{"smoke2ReferencesIntended":"5/5","smoke2ErrorsWithoutClarificationWrongMutations":0,"smoke2ErrorsIncorrectMutationRate":0,"smoke2And1MisrecognitionClarificationCorrectness":"3/3","smoke2RecoveredAfterClarification":"4/4"}`

## 6. STT provider comparison plan (Task 6)

**Recommendation:** Do **not** change the production STT provider yet. First run one separately approved bounded Gnani smoke with the newly wired `keyterms` + `topic` adaptation. If Redis / technical-entity recall remains unsatisfactory, run a matched 5-clip (or approved 30-clip) comparison against the two alternatives below.

| Criterion | Gnani Prisma v3.0 (current, now with `keyterms` + `topic`) | Deepgram Nova-3 (`en-IN`) | Sarvam AI `saaras:v4` (`en-IN`) |
| --- | --- | --- | --- |
| Indian English & code-mix | Strong Indic focus (`en-IN`, 9 Indic langs, `indic-auto`) | Explicit `en-IN` + `multi`; strong global English accents | India-first (`en-IN`, 22 Indian langs, `auto` code-mix) |
| Technical terminology | Weak in M3 smokes before `keyterms` (`Redis` 0/2); **untested with `keyterms` + `topic`** | Strong general tech vocabulary + Nova-3 `keyterm` prompting | Targeted for Indic/English telephony; tech-term recall needs A/B test |
| Custom vocabulary | `keyterms` (up to 200, live `update_settings`) + `topic` (1,600 chars) | `keyterm` list on Nova-3 (per-stream / LiveKit `extra_kwargs`) | `prompt` terminology/context hint on `STTRealtime` |
| Streaming interim / confidence | No interims, hardcoded `confidence=1.0`, no n-best in plugin 1.9.5 | Native `interim_results`, `utterance_end`, real confidence scores | `stream_type="fast"|"balanced"` partials; server-side VAD or manual |
| LiveKit integration | Installed `livekit-plugins-gnani==1.9.5` | Official `inference.STT("deepgram/nova-3")` **and** `livekit-agents[deepgram]` | Official Python plugin `livekit-agents[sarvam]` (`STTRealtime`); caveat: no auto-reconnect on socket drop |
| Pricing *(verify dashboard before running)* | Uniform per-hour rate (not publicly listed; check Gnani account credits) | PAYG ~$0.0048–$0.0077/min mono (+ ~$0.0013–$0.0020/min keyterm add-on) | ~₹0.49/min (~₹30/hr) PAYG base rate; requires realtime streaming subscription |

## 7. Verification results (exact offline runs)

| Command | Result |
| --- | --- |
| `npm run typecheck && npm run build` | Passed |
| `npx vitest run` | Passed — 32 files, 274 tests (up from 260) |
| `VOXRAFT_EVAL_SPLIT=all npx vitest run src/commandEval.test.ts` | Passed — 106/106 checks (frozen dataset untouched) |
| `node --test evals/livekit/test_m3_mutation_smoke.mjs` | Passed — 5/5 |
| `backend/.venv/bin/pytest -q backend/tests evals/livekit/test_m3_mutation_smoke.py` | Passed — 197 passed, 1 existing xfail (up from 187) |
| `voice_agent/.venv/bin/pytest -q voice_agent/tests` | Passed — 47 passed (up from 43) |
| `backend/.venv/bin/python backend/eval_baseline.py validate` | `dataset integrity OK` |
| `backend/.venv/bin/python backend/eval_baseline.py run --split dev --repeats 3` | 46 pass, 0 fail, 2 knownGap, 2 knownGapFixed, 15 skipped |
| `backend/.venv/bin/python backend/eval_baseline.py audio-check` | `30 recording(s) valid` |
| `backend/.venv/bin/python evals/livekit/verify_dispatch.py` | Passed (`Offline dispatch passed`) |

## 8. Bounded Cloud retest outcome (20 December 2026)

One approved `voiceai` retest ran with the exact `DEFAULT_STT_KEYTERMS` + `DIAGRAM_STT_TOPIC` configuration above (no parameter changes during the run). Full per-turn table and caveat on topic wording are in [m3-cloud-smoke.md](m3-cloud-smoke.md#third-approved-room-m31-retest-accepted-55-intended-actions-021-wer).

- **Result:** Automated harness **`accepted`** (`acceptanceErrors: []`); **0/21 WER (0.0%)** (vs 3/21 = 14.3% in Smoke 2); **6/6 technical entity recall** including **Redis 2/2** (vs 4/6 and Redis 0/2); **5/5 intended actions** (4 directly applied + 1 genuine clarification `rec-0014` → `Frontend`); **0/5 incorrect mutations**; `rec-0022` correction (`Kafka` → `Redis`, `plannerMockCalls: 1`) and `Undo` succeeded; persistence verified (`rev 12, 5 nodes, 1 edge`); cleanup verified (`leases: 0`, `cloudRoomAfter: false`, `roomSeconds: 43.699`, `workerAudioSecondsApprox: 36.42`).
- **Caveat:** `DIAGRAM_STT_TOPIC` included the example phrase `'No, use Redis instead'`, so unseen technical terms and neutral topic wording still need evaluation before generalizing.
- **Authorization:** The third room approval is exhausted. Do **not** switch production STT, run the full 30-recording evaluation, or start M4 without fresh explicit approval. N6 remains open for M6.
