# Baseline evaluation (M0.3 and M0.4)

## December 18 verification

Base a5a4831 with pre-existing untracked M0 material, reviewed and extended in place. Linux, i5-12450H, Node 24.21.0, Python 3.12, Chromium 160.0.8195.19. See [commands](README.md). Frozen inputs unchanged. No live provider traffic. The December 17 run below remains a separate historical reference.

### Offline deterministic

Original suites isolated by excluding M0 tests passed 143 frontend and 127 backend. Current default suites passed 232 frontend (28 files) and 151 backend with five strict expected failures and one Starlette TestClient httpx deprecation. Typecheck and build passed. The all-split Vitest evaluation passed 106 checks including harness controls, overlapping the default run. Known gaps and skips are accounted for separately. Both freeze verification and offline selftest passed.

| Split | Backend semantic plans | Frontend all checks | Scene invariants | Explicit resolved action checks | Required clarification |
|---|---:|---:|---:|---:|---:|
| dev | 27/30 | 38/41 | 38/41 | 8/8 | 3/3 |
| held-out | 17/18 | 21/24 | 22/24 | 2/2 | 3/3 |

Backend uses actual routing. Frontend uses recorded responses and real scene functions, with some UI guards modeled. Denominators reflect available expectations. The two layers are independent, so these ratios cannot establish live end-to-end accuracy. All seven deviations are listed in section 7. A known-gap status can mask a different mismatch on that case, so compare the mismatch text at release. No tuning against held-out results.

| Stage in ms | n | p50 | p95 | Timing failures or throws |
|---|---:|---:|---:|---:|
| Backend local parser route |235|0.0975|0.5685|0|
| Local rejection |5|0.0481|0.0660|0|
| fallback |2250|0.0249|0.1694|0|
| Output validation |1300|0.0069|0.0106|0|
| Canvas facts |3750|0.0086|0.0134|0|
| Alignment |3750|0.0034|0.0036|0|
| Authenticated ASGI add Architecture |20|5.5|8.5|0|
| Authenticated ASGI add Mixed |20|5.5|6.8|0|
| Authenticated ASGI connect |20|5.1|7.4|0|
| Frontend resolve dev |32|0.0999|0.4366|4|
| Frontend apply dev |29|0.0253|0.1653|0|
| Frontend resolve held-out |19|0.1387|0.3678|5|
| Frontend apply held-out |14|0.0286|0.1249|0|

Throws include expected ambiguity and rejection control flow. See semantic scores separately. Use performance.now in JS and perf_counter in Python, nearest-rank p95, no cross-clock subtraction. Microbenchmarks overlap and must never be added. Legacy offline replay exited 4 with 3/7 exact passes. Missing separator merged two nodes. Three other cases differed in required model mode or IDs versus labels, before resolution.

### Mocked provider integration

| Split | Backend semantic plans | Frontend all checks | Scene invariants | Explicit resolved action checks | Required clarification |
|---|---:|---:|---:|---:|---:|
| dev |19/20|20/21|20/21|5/5|—|
| held-out |7/7|7/7|7/7|—|2/2|

140 mock calls including repeats. Classification follows actual provider interception on backend and authored planner responses on frontend. Backend planner p50/p95 0.2103/0.6573 ms (120), clarification 0.1755/0.2494 (10), rejection 0.3174/0.3530 (5), zero timing failures. Dev resolver 0.1849/0.3347 (22, one throw), apply 0.0277/0.0691 (21). Held-out resolver 0.1678/0.4521 (4), apply 0.0246/0.0410 (4), zero throws. Tiny groups are descriptive only.

Recovery unit scenarios passed individually, one trial each for backend retry to completion, browser reconnect to listening and never-open to REST mode. No extra completion in one backend same-ID replay, no extra execution in one browser same-ID replay. No measured cross-reconnect mutation rate. These are simulated transitions, with no evidence of successful live REST recovery.

### Real provider and real speech

Separate empty classes. Zero paid requests and zero spend. Empty recording manifest confirmed by WER command. No current WER, endpointing, speech latency, live model accuracy, recovery rate or LiveKit overhead. Use the recording protocol and activity parser below.

### Browser end to end

Three independent sessions with typed inputs on loopback, 81/81 successes, 0 AI routes, 0 page errors, correct final and history counts 3/3. Six console errors across sessions (three pre-login 401s and three unload policy messages). Times use only the page clock.

| Metric in ms | n | p50 | p95 | Missing |
|---|---:|---:|---:|---:|
| Submit to plan fetch |81|0.2|0.4|0|
| Plan round trip |81|17|28|0|
| Scene including resolution |81|0|2|0|
| View timer |81|28|42|0|
| Submit to first canvas draw after scene storage |78|27.1|41.1|3|
| Submit to activity log |81|49.4|70.7|0|

The three setup commands create no visible shapes. The harness observes the first drawImage on a connected canvas with positive width after local scene storage, up to log observation. This is a proxy that can include unrelated redraws. Neither that event nor two animation frames confirm compositor presentation. Rounded 0 ms does not imply zero work. Session p50/p95 were 44.3/69.5, 50.8/70.7 and 51.7/73.8 ms. This exceeds the original December 17 N6 thresholds. Node version and instrumentation changed, so there is no causal regression claim. Keep the old thresholds visible and use matched controls before rollout.

---

## December 17 historical run

Measured 2026-12-17 on one Linux machine, Python 3.12.16, Node 22.23.4, headless Chromium (Playwright core 1.66). Working tree: commit `a5a4831` plus the additive M0 files. **Results from different evidence classes are never combined.** Provider-backed and real-speech classes have no new M0 measurements.

## 1. Evidence classes

| Class | What it proves | What it cannot prove |
| --- | --- | --- |
| 1 Offline deterministic | Code behaves as specified for the dataset; in-process cost of local code | LLM accuracy, speech accuracy, production latency |
| 2 Mocked provider | Routing, validation, context building and scene application around a provider call | Model quality (28 responses are hand-written) |
| 3 Real provider | Planner accuracy and latency | Not run in M0 (no approval) |
| 4 Browser end to end | UI, canvas, autosave, undo and the app's own timers on loopback | Voice, network, LLM, production |
| 5 Real speech | STT accuracy and speech-to-canvas latency | No recordings exist; nothing new measured |

## 2. Class 1: offline deterministic

Gates (final tree):

| Gate | Result |
| --- | --- |
| `npm run typecheck` | clean |
| `npx vitest run` | 28 files, **232 passed** (143 baseline verified first, +75 command evaluation, +14 reliability) |
| `npm run build` | succeeded |
| `pytest -q` in `backend/` | **151 passed, 5 xfailed**, 1 warning (Starlette `httpx` deprecation). Baseline 127 verified first, +17 dataset integrity, +4 reliability, +3 parser. The 5 xfails are confirmed gaps ([reliability-audit.md](reliability-audit.md)) |
| `eval_baseline.py run --split all` | 70 pass, 5 knownGap, 21 skipped, **0 failures**, 0 integrity issues |
| `freeze.py` | dataset frozen and consistent |

The reported baseline (143 frontend, 127 backend) was independently reproduced before any change.

Dataset results by runner. "Skipped" means the case is not executable in that runner (frontend-only, backend-only or live-provider). Counts are cases, not percentages, and are not summed across runners.

| Runner | Split | Pass | Fail | knownGap | Skipped | Total |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Frontend (real scene engine, resolver, queue) | dev | 58 | 0 | 4 | 3 | 65 |
| Frontend | heldout | 28 | 0 | 3 | 0 | 31 |
| Backend (real `plan()` routing, fake planner client) | dev | 46 | 0 | 4 | 15 | 65 |
| Backend | heldout | 24 | 0 | 1 | 6 | 31 |

The 3 frontend-skipped dev cases need a live provider (`cmd-creation_multi-008`, `cmd-ambiguous_reference-005`, `cmd-compound-005`).

In-process latency (`eval_baseline.py`, `time.perf_counter`, single thread, **not production latency**). Local-code paths only:

| Stage | n | p50 ms | p95 ms | Failures |
| --- | ---: | ---: | ---: | ---: |
| `plan()` path local_parser | 235 | 0.063 | 0.379 | 0 |
| `plan()` path clarification | 10 | 0.119 | 0.176 | 0 |
| `plan()` path rejected | 10 | 0.125 | 0.230 | 0 |
| `fallback()` parse | 2250 | 0.017 | 0.118 | 0 |
| `parse_plan()` + `valid_actions()` | 1300 | 0.004 | 0.009 | 0 |
| `canvas_facts()` | 3750 | 0.006 | 0.009 | 0 |
| `align_planned_actions()` | 3750 | 0.002 | 0.003 | 0 |

Authenticated ASGI benchmark (`benchmark_latency.py --samples 20`: auth, DB rate limit, middleware, temporary SQLite, no provider, n=20 each): Add Redis median 3.1 ms, p95 5.0 ms; Add Redis on Mixed median 3.0 ms, p95 3.8 ms; Connect Frontend to API Gateway median 3.3 ms, p95 4.3 ms. The 2026-11-15 report shows 6.2, 5.5 and 4.1 ms medians; the runs are on different days and commits, so no change is claimed.

## 3. Class 2: mocked provider

- 33 cases run offline through the real routing with a fake planner client; 28 of them use a **hand-written planner response** (`authored_planner_mock`), 55 backend responses are recorded local-parser output re-verified on every run. These verify validation, post-processing, context building and scene application. They say nothing about LLM accuracy.
- Mocked planner path `plan()`: n=120, p50 0.136 ms, p95 0.450 ms (excludes network and model time).
- Network guard: a socket-level guard raises on any connect or DNS call; `eval_baseline.py selftest` verifies it. Provider requests made by these runs: **0**.

## 4. Class 3: real provider (not run)

Historical, from `docs/evaluation-2026-11-15.md`, not re-measured: seven saved commands replayed 7/7 exact after a fix; model-backed replay median 1,124 ms, p95 1,753 ms (n=5). Treat as the only existing planner latency reference.

**Approval request for a real planner run** (nothing was sent):

| Item | Value |
| --- | --- |
| Requests | 36 dataset cases need the planner (35 reached the provider path in a mock run); at most 72 including one validation retry |
| Size | measured system prompt 8,319 chars, context median 1,749 and max 2,680 chars, strict schema 8,269 chars: about 4.6k input tokens and under 200 output tokens per request (schema billing as input is assumed) |
| Price | gpt-5.4-mini $0.75 per 1M input and $4.50 per 1M output, verified December 18 on the [official model page](https://developers.openai.com/api/docs/models/gpt-5.4-mini) |
| Estimate | about $0.16 typical, $0.32 if every call retries at the same token sizes. At 2,200 output tokens and 6,000 input each, 72 calls cost about $1.04. Proposed stop at **$0.50** with preflight token checks before each request. This may truncate the run |
| Constraint | Use an isolated authorized evaluation project. Through HTTP the per-user daily AI limit is 20, below 36. Record request IDs, attempts and actual token usage, enforcing the approved budget including retries |
| Not estimable | Gnani speech pricing is unverified |

## 5. Class 4: browser end to end

`evals/browser-e2e/text-latency.mjs --runs 3`: three fresh sessions, each 27 typed commands (type selection, 16 adds, 10 connects), then 3 undos and 3 redos. Local parser only, loopback backend with a scrubbed environment (no provider variable), headless Chromium. **Typed input, not voice, not production.**

| Group | n | Metric | p50 | p95 | Failures |
| --- | ---: | --- | ---: | ---: | ---: |
| add | 48 | app `plan` ms | 11 | 22 | 0 |
| add | 48 | app `scene` ms | 0 | 1 | 0 |
| add | 48 | app `view` ms | 30 | 31 | 0 |
| add | 48 | submit to log ms (harness) | 43.9 | 51.6 | 0 |
| connect | 30 | app `plan` ms | 10 | 22 | 0 |
| connect | 30 | app `view` ms | 30 | 31 | 0 |
| connect | 30 | submit to log ms | 43.1 | 54.8 | 0 |
| all | 81 | submit to log ms | 43.9 | 53.7 | 0 |

- 81 of 81 commands succeeded; 0 logged as "AI planner". Each session ended with 16 nodes and 10 edges; after 3 undos 7 edges, after 3 redos 10 edges; scene correct in 3 of 3 sessions.
- Run-to-run spread: submit-to-log p50 42.8 to 44.3 ms, p95 48.6 to 54.8 ms across the three sessions. This spread sets the tolerances in [acceptance-criteria.md](acceptance-criteria.md).
- **`view` is a frame-count floor.** It is 30 ms at p50 and 31 at p95 because it ends at the second `requestAnimationFrame` (two frames). It does not measure Excalidraw painting.
- Console: 6 errors in total, all benign: the initial 401 from `/api/auth/me` before sign-in, and an Excalidraw "unload permissions policy" warning. 0 page errors.
- Scene size is small (16 nodes); scene-apply cost for 500 nodes is unmeasured.

## 6. Class 5: real speech (blocked)

- No recordings exist. `evals/audio-corpus/` holds the specification, manifest schema, an empty manifest, a recording protocol and a WER tool; `eval_baseline.py wer` prints "no audio available". No WER was computed.
- Prior real-microphone observations in `docs/evaluation-2026-11-15.md`, n of about 6 and mixed commands: speech 715 to 745 ms, recognition 756 to 1,045 ms, local-parser command plus view 118 ms, planner command plus view 1,483 ms, totals about 1,589 ms (local) and 3,054 ms (planner). Too few to give a percentile.
- `eval_baseline.py activity <file>` now turns copied Command Activity lines into n, p50 and p95, and derives end-of-speech to canvas as `total - speech` on the single browser clock. Its tests use synthetic format lines only.
- **Blockers:** consented recordings (suggested 60 or more, several speakers, mics and noise levels); a real-voice test budget; the quota of 5 voice sessions per account per day, so use several test accounts or a test-only limit.

## 7. Dataset v1.0.0

96 cases, 17 categories, frozen (SHA-256 of every file in `manifest.json`), 65 dev and 31 held-out. Split rule: per category the `k = max(1, (3n+5)//10)` cases (at least 2 when n is 5 or more) with the smallest `sha256("voxraft-command-eval-v1:" + id)` are held out.

| Category | Total | dev | held-out | Category | Total | dev | held-out |
| --- | ---: | ---: | ---: | --- | ---: | ---: | ---: |
| creation_simple | 5 | 3 | 2 | undo_redo | 6 | 4 | 2 |
| creation_multi | 8 | 6 | 2 | compound | 5 | 3 | 2 |
| connection (incl. disconnect) | 9 | 6 | 3 | fragment | 4 | 3 | 1 |
| spatial | 6 | 4 | 2 | review_design | 6 | 4 | 2 |
| rename_style | 6 | 4 | 2 | unsupported | 5 | 3 | 2 |
| selection_reference | 8 | 6 | 2 | duplicate_delivery | 4 | 3 | 1 |
| ambiguous_reference | 5 | 3 | 2 | concurrent_edit | 4 | 3 | 1 |
| duplicate_labels | 4 | 3 | 1 | nested_containers | 6 | 4 | 2 |
| correction | 5 | 3 | 2 | | | | |

Difficulty: 26 easy, 45 medium, 25 hard. Channel: 87 text, 9 voice. 93 are offline-executable, 36 declare `requiresExternalProvider`, 3 are live-only. Expected paths among offline cases that are not known gaps: 33 local_parser, 22 planner, 9 rejected, 8 clarification, 4 frontend_local, 3 dedup_dropped, 2 visual_agent, 2 proposal_stale, 1 review_agent, 1 layout_agent, 1 fragment_wait. 8 sources are reused from `backend/replay_cases.json`, plus cases derived from existing tests, the 2026-11-15 report and `benchmark_latency.py`. Expectations are semantic (actions by type and role, scene invariants, relative positions), not exact strings.

### Known gaps found (expectations were not adjusted)

| Case | Finding |
| --- | --- |
| `creation_multi-002` (dev) | On an undecided canvas, the neutral-canvas regex parser handles the sentence and merges "front end API gateway" into one block (4 blocks instead of 5); the planner is never reached. The replay case sends no `diagram_context`, a request real clients do not make |
| `unsupported-002` (dev) | "Make me a sandwich" creates a block named "me a sandwich" (catch-all `make <text>` rule) |
| `review_design-006` (dev) | "Make the diagram look nicer" becomes a block named "diagram look nicer" |
| `unsupported-004` (dev) | The negation guard runs only inside `fallback()`; on a confirmed Architecture canvas "Do not delete the frontend" reaches the planner with no deterministic check afterward (planner response is an authored worst case) |
| `connection-009` (held-out) | No DELETE_EDGE rule for "delete the arrow between X and Y"; it parses as DELETE_NODE and the resolver asks "which Frontend", so answering would delete a block |
| `review_design-005` (held-out) | `App.tsx` catches "arrange the diagram" as a layout critique, so the `ARRANGE` action is unreachable for that phrase |
| `spatial-006` (held-out) | "Move Auth Service left" shifts a fixed 260 px with no collision check and overlaps API Gateway |

### Dataset limitations

- Held-out cases were run once during authoring to catch the author's own mistakes; no parser or prompt was tuned, but the three held-out gaps above were observed, so treat held-out as seen for those three.
- There are no negative clarification cases (commands that must not trigger a question) and no conversational-turn category. Both are v1.1 candidates, needed for the M4 routing risk.
- `src/evalHarness.ts` reads routing predicates from `App.tsx` source text and fails loudly if they move; it models the staleness guards instead of importing them. Exporting those functions is a recommended change not made in M0.
- Corpus and WER tooling are untested on real audio.

## 8. Requested metrics: status

| Metric | Status |
| --- | --- |
| Speech duration | Instrumented (`speech`), client main-thread approximation; no new real data |
| End of speech to final transcript | Instrumented (`recognition`); no new real data |
| Transcript queue wait | Instrumented (`queue`); no new real data |
| Command routing latency | Offline per path (table in section 2). **Not instrumented** in the browser |
| Planning latency | Browser `plan` (local path measured); real LLM only historical |
| Reference resolution and validation | Backend validation measured offline; frontend resolution is merged into `scene` (0 to 1 ms in 81 samples, 16-node scene) |
| Scene application | Same `scene` figure; not separable |
| Canvas paint | **Not measurable today**: `view` is a two-frame floor |
| End of speech to canvas, end to end with speech | Derivable from the voice line; parser ready; no real data |
| WER | Tool and spec ready; no audio |
| Action, final-scene and clarification correctness | Dataset: all executable non-gap cases pass; 8 of 8 clarification-required cases pass; browser final scene 3 of 3 |
| Duplicate mutation rate | 0 duplicate mutations in the 3 duplicate-delivery cases that expect a drop (n=3; small) plus `m0Reliability.test.ts` |
| Recovery and failure rates | Browser 81 of 81; reconnect and REST fallback covered by existing unit tests; no real-network rates |
| Provider requests and cost | 0 requests in M0; estimate in section 4 |

## Files created

Additive only; no tracked file changed.

- Dataset and tooling: `evals/command-eval/v1/**` (6 case files, 11 fixtures, schema, manifest, README, `tools/freeze.py`), `evals/audio-corpus/**`, `evals/browser-e2e/text-latency.mjs`, `evals/README.md`, `evals/results/.gitignore`.
- Runners and tests: `backend/eval_baseline.py`, `backend/tests/test_eval_dataset.py`, `backend/tests/test_m0_reliability.py`, `backend/tests/test_activity_parser.py`, `src/commandEval.test.ts`, `src/evalHarness.ts`, `src/m0Reliability.test.ts`.
- Documentation: `docs/livekit/*.md`.

Recommended changes to existing files, **not made**: export the routing predicates and staleness guards from `App.tsx`; tighten the catch-all ADD_NODE rule; run the negation check on the planner path; add a DELETE_EDGE rule; stop the neutral parser from merging "front end"; collision avoidance in `MOVE_NODE`; add `diagram_context` variants to `replay_cases.json`; run `eval_baseline.py run --split dev` in CI.
