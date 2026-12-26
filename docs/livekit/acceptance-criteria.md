# Acceptance criteria (M0.6)

Every gate has a command or a measurement procedure, a threshold, and the milestone that must pass it. Numerical targets are derived from the M0 baseline ([baseline-evaluation.md](baseline-evaluation.md)). Where the baseline is too thin to derive a number, the gate fixes the **formula** and names the measurement that must be collected first. Tolerances are policy choices, stated as such.

## 1. Non-regression gates (every milestone)

| ID | Gate | Threshold | Command |
| --- | --- | --- | --- |
| N1 | Existing and new frontend tests | 232 pass, 0 fail (count may rise, never fall) | `npm run typecheck && npx vitest run && npm run build` |
| N2 | Backend tests | 151 pass, 0 fail; xfail set may only shrink | `cd backend && ./.venv/bin/python -m pytest -q` |
| N3 | Deterministic command correctness | Every dataset case that passes today (frontend dev 58, held-out 28; backend dev 46, held-out 24) still passes; `knownGap` cases may only move to pass; 0 new failures | `npx vitest run src/commandEval.test.ts`; `eval_baseline.py run --split dev` |
| N4 | Dataset integrity | frozen state verified | `python3 evals/command-eval/v1/tools/freeze.py` |
| N5 | Held-out discipline | Held-out run only for a release candidate; no tuning against it | review checklist |
| N6 | Local-path latency not worse | Browser harness submit-to-log p50 at most 1.10 times 43.9 ms (48.3 ms) and p95 at most 1.25 times 53.7 ms (67.1 ms), n at least 81, 0 failures | `node evals/browser-e2e/text-latency.mjs --runs 3` |

December 18 result **outside historical N6** at 49.4/70.7 ms. Do not silently relax N6. Re-run base and candidate alternately on identical hardware, Node, browser and instrumentation. Also report against the observed December 18 per-session envelope (51.7/73.8 ms). Resolve the environment difference before declaring latency parity.

M1 matched control and candidate on December 19 used identical runtimes and harness. Control was 55.1/87.4 ms and M1 was 55.0/91.2 ms at p50/p95, 81 samples each. Both exceeded N6's historical absolute thresholds. The paired difference was -0.1/+3.8 ms and session variability was wider. N6 remains open. See [M1 evaluation](m1-evaluation.md).

Derivation of N6: the three baseline sessions had p50 between 42.8 and 44.3 ms (3.5 percent spread) and p95 between 48.6 and 54.8 ms (12.8 percent spread). The tolerance is about 3 times the p50 spread and about 2 times the p95 spread. The LiveKit work does not touch this path, so any larger change is a regression, not noise.

## 2. Correctness and safety gates

| ID | Gate | Threshold | Evidence | Milestone |
| --- | --- | --- | --- | --- |
| C1 | No duplicate scene mutation under retry | 0 duplicates over a retry matrix: each of 10 command types (including `ADD_NODE` and `ADD_EDGE`) delivered twice with the same `commandId`, and once with an RPC retry after a simulated 1503 and 1505; result `replayed:true`, scene and undo depth unchanged after the first delivery | new frontend test; baseline today: replayed `ADD_NODE` without an ID duplicates | M3, M5 |
| C2 | No unauthorized access | Cross-account token request, cross-project token request, share-link viewer token request, wrong `sessionId` or `projectId` in RPC: all denied, 0 rooms created for denied requests, 0 RPC applied | extend `test_m0_reliability.py` | M1, M3 |
| C3 | No stale proposal or action applied | With the scene changed between plan and apply: 0 mutations for `expectedRevision` mismatch; every pending review, layout, design and conversion proposal rejected after any scene change (9 existing identity checks preserved) | new revision tests plus existing | M3 |
| C4 | Ambiguity handling preserved | All 8 clarification-required cases still ask, with the same candidates; 0 silent target guesses; dataset v1.1 adds at least 8 cases where a question must **not** be asked, and over-asking stays at 0 | dataset | M2, M3, M6 |
| C5 | Undo and redo semantics preserved | Browser harness ends with 16 nodes, 10 edges, 7 edges after 3 undos, 10 after 3 redos in every session; one voice command equals one undo step; a correction replaces the last edit in one step | harness, `scene.test.ts` | every milestone |
| C6 | Interruption never cancels a committed mutation | In 20 of 20 trials of barge-in during `Planning`, the command completes and is committed (or is cancelled before commit only by explicit cancel or session end); in 20 of 20 trials of barge-in after commit the scene is unchanged and undo depth is +1 | LiveKit text-mode and audio-mode tests | M5 |
| C7 | Clean session termination | After 50 connect and disconnect cycles, including project switch and unmount: 0 leaked voice leases, 0 leaked rooms, 0 orphaned worker processes, 0 microphone tracks left active | script plus DB and LiveKit room list | M1, M5 |
| C8 | Fail-closed production configuration | Boot refuses to start without `DATABASE_URL` and LiveKit credentials when `STATIC_DIR` is set; the five xfail tests in `test_m0_reliability.py` pass without their markers | pytest | M1 (REL-01), M7 (rest) |
| C9 | Provider credentials stay server-side | Sentinel `GNANI_API_KEY`, LLM and LiveKit secrets appear in no response body, header, static file, log line or client bundle | sentinel scan | M1, M6 |
| C10 | Quotas hold | Token endpoint obeys the voice quotas and lease (2 slots, 5 per day, 10 per hour) and a hard server-side session timer; a scripted client cannot exceed 1.25 times real-time audio | tests | M1, M2 |

## 3. Latency gates (frontend-clock, single domain)

All speech latencies are measured on the browser's `performance.now()` so no cross-machine clock subtraction occurs. Agent-side values (STT final, turn-detect delay) arrive as **durations** inside the RPC and are never subtracted from browser timestamps.

| ID | Metric | Baseline needed first | Target formula | Milestone |
| --- | --- | --- | --- | --- |
| L1 | `recognition` (end of speech to transcript at the browser), p50 and p95 | **Blocker B1**: at least 30 real utterances through the current relay (one speaker, fixed mic, quiet room), reported with n, p50, p95 via `eval_baseline.py activity` | Collect repeated matched relay controls first. For each percentile freeze the maximum absolute difference between control runs as the noise margin. Require LiveKit percentile ≤ relay percentile + that measured margin | M2 gate, re-checked M6 |
| L2 | LiveKit overhead, measured explicitly | Same utterance set through both paths in alternation (A/B) | Report `overhead = LiveKit recognition − relay recognition` as a distribution with a bootstrap 95 percent interval; require upper bound for paired median overhead ≤ L1 median margin | M2, M6 |
| L3 | `plan + scene + view` on the command path | Existing: browser p50 about 11 ms plan, 0 scene, 30 view; local rules | Unchanged within N6 tolerance when the command arrives via RPC; RPC round trip (loopback or LAN) reported separately | M3 |
| L4 | Planner path total (end of speech to canvas) | Historical n=5: backend planner p50 1,124 and p95 1,753 ms only. **Blocker B2**: re-measure with a real planner run (approval needed, within the $0.50 cap) | Measure matched real speech through the planner before comparing total latency. Use the same repeated control method as L1 on totals | M3, M6 |
| L5 | First audible response after a spoken question | none exists (today the browser's `speechSynthesis` has no timing) | Define and record in M4; no gate before a baseline exists | M4 |
| L6 | Worker LLM requests on the deterministic path | 0 today | **0** per command turn on rules paths; one logical planner operation on planner paths, count the optional validation retry separately | M2 |
| L7 | Canvas paint | `view` is a two-frame floor (30 ms) | Add a true render measurement (for example Excalidraw `onChange` after `updateScene`, mark and measure) in M2 or M3, baseline it, then gate | M3 |

## 4. Accuracy gates

| ID | Metric | Baseline | Gate | Milestone |
| --- | --- | --- | --- | --- |
| A1 | STT WER | **Blocker B3**: none (no recordings) | Record the corpus (60 or more clips, 3 or more speakers, 2 or more noise levels), measure the current relay and LiveKit/Gnani plugin on the same clips; require LiveKit corpus WER ≤ observed relay WER on identical clips, reporting paired intervals | M2 (corpus), M6 |
| A2 | Planner action correctness | Historical 7 of 7 exact on 7 cases; dataset real-LLM run not done | After the approved run (B2), record the 36-case result as the baseline; no worse afterward | M6 |
| A3 | Dataset pass counts | N3 numbers | Not below baseline in any category | every milestone |
| A4 | Turn endpointing | none | Dataset voice cases with pauses: no premature execution of fragments (the 4 `fragment` cases stay at 4 of 4 pass) | M2 |

## 5. Reliability gates

| ID | Gate | Threshold |
| --- | --- | --- |
| R1 | Full reconnect during an in-flight command | Command applied exactly once in 20 of 20 trials; user sees one result |
| R2 | Worker crash mid-session | Frontend detects within 10 s and falls back to the existing relay path without losing scene state, in 10 of 10 trials |
| R3 | LiveKit unavailable | Fallback to the relay in under 16 s (today's `READY_TIMEOUT_MS`) in 10 of 10 trials |
| R4 | Rollout during sessions | No session is cut without the fallback path engaging; drain behavior documented per hosting option |
| R5 | Load | At the chosen per-instance concurrency: command success rate 100 percent over 200 commands, worker CPU under `load_threshold` 0.7, no event-loop stall above 100 ms in the backend (after REL-02) |

## 6. Blockers to collect before the gates above can be ratified

| ID | Blocker | Needs |
| --- | --- | --- |
| B1 | Real-voice baseline for L1 and L2 | 30 or more utterances; human time |
| B2 | Real planner baseline | Approval for about 36 requests, proposed $0.50 stop with possible truncation |
| B3 | Audio corpus and WER baseline | Consented recordings; Gnani cost unknown |
| B4 | Spikes S1 to S10 in [integration-design.md](integration-design.md) | Per-spike owner and milestone |
