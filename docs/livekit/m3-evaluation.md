# M3 offline evaluation

20 December 2026. This page records the offline evidence class. Two later approved Cloud/Gnani runs are documented separately in [M3 Cloud smoke](m3-cloud-smoke.md); no LLM call was made. The frozen M0 command dataset v1.0.0 passed hash and split verification; no case or threshold was edited.

## Verification

| Check | Result |
| --- | --- |
| `npm run typecheck`, `npm run build` | Passed |
| `npx vitest run` | 260 frontend tests passed |
| `backend/.venv/bin/pytest -q backend/tests` | 187 passed, one existing xfail |
| `voice_agent/.venv/bin/pytest -q voice_agent/tests` | 43 passed after the replay-probe test |
| `eval_baseline.py run --split all --repeats 3` | 70 pass, 3 known gaps fixed in backend, 2 open known gaps, 21 skipped, zero failures |
| `VOXRAFT_EVAL_SPLIT=all npx vitest run src/commandEval.test.ts` | 106 checks passed; frontend model reports 1 dev known gap fixed, 6 known gaps still represented by frozen responses or scene invariants |
| Local typed Chromium, scrubbed provider environment | 27/27 commands, 16 nodes and 10 edges, undo and redo final scenes correct; no AI route or page error |
| `eval_baseline.py audio-check` | 30 valid prepared WAVs and manifest hashes |

The full backend suite has one existing strict expected failure. The Chromium run had two console messages (pre-login 401 and Excalidraw unload policy), zero page errors. Its report is private in `evals/results/`.

## Accuracy and safety

| Metric | Offline observation | Scope |
| --- | --- | --- |
| Backend semantic actions | 30/31 dev and 18/18 observed held-out deterministic; 19/19 dev and 7/7 held-out authored planner mock | Frozen cases with backend action expectations; mock scores do not measure model accuracy |
| Frontend final-scene checks | 39/41 dev and 21/24 observed held-out deterministic; 20/21 dev and 7/7 held-out mock | `evalHarness` scene engine and modeled UI routing, not live speech |
| Explicit resolved references | 8/8 dev, 2/2 held-out | Cases with explicit action checks; expected ambiguity throws are separate |
| Required clarifications | 3/3 dev and 3/3 held-out deterministic; 2/2 held-out mock | Frozen required-question checks, not a “must not ask” rate |
| Mutation idempotency | Same ID in flight, completed retry, conflicting payload, reload uncertainty and intentional distinct turn IDs passed | `CommandGateway` unit tests; no live RPC delivery rate measured |
| Stale revision | Manual revision and selection changes during delayed execution reject before commit; typed/voice queue order tested | Unit level, with a synchronous commit callback |
| RPC authorization | Mock browser rejects wrong caller before handler; signed worker claim and opt-in grants tested | Offline evidence in this row; subsequent Cloud transport is reported separately in [M3 Cloud smoke](m3-cloud-smoke.md) |
| Browser action sequence | 27/27 typed local parser commands; final scene and undo/redo correct | One headless session, no microphone |

The seven previously observed M0 gaps were investigated without changing the frozen cases:

| Gap | M3 result |
| --- | --- |
| Missing component separator | Open: neutral parser can merge “front end API gateway”; ask for explicit names or use a configured planner after separate approval |
| Unsupported “Make me a sandwich” | Backend fixed: rejects before planner; frozen frontend harness still replays its old backend response |
| Vague “Make the diagram look nicer” | Browser now routes to visual design; backend rejects unsupported generic edit. Backend evaluator retains a historical routing gap because it does not execute the UI design agent |
| “Do not delete the frontend” | Backend fixed: rejects before planner on a confirmed canvas; frozen frontend harness still contains the recorded unsafe response |
| “Delete the arrow between X and Y” | Backend fixed to `DELETE_EDGE`; frozen frontend harness still replays the old `DELETE_NODE` response and remains a separate known gap |
| “Arrange the diagram” | Browser now reaches `/api/plan` `ARRANGE`; the held-out case also demands an unchanged scene, while the real arrange action moves nodes. That expectation conflict remains recorded and was not edited |
| Fixed-distance move overlap | Open: spatial-006 still overlaps another node in the frozen frontend simulation |

The backend evaluator retains historical recorded-response drift for repaired known gaps and evaluates live actions against the original expectation. It reports `knownGapFixed` without rewriting frozen data. Frontend replay is independent and still serves its frozen response, so backend fixes do not automatically raise frontend scores.

## Latency, separated by evidence class

| Stage | n | p50 / p95 | Evidence |
| --- | ---: | --- | --- |
| Gateway queue | 100 | 0.00043 / 0.00122 ms | In-process synchronous stub, no App work |
| Gateway execution | 100 | 0.00128 / 0.00569 ms | Same stub; includes only revision callback |
| Gateway submit to receipt | 100 | 0.00172 / 0.00616 ms | Same stub; not network or RPC latency |
| Backend local `plan()` | 135 | 0.0582 / 0.3400 ms | In-process frozen routing |
| Backend authored mock planner route | 69 | 0.1272 / 0.4104 ms | Model response is hand written; no provider latency |
| Frontend resolve, dev deterministic | 31 | 0.0435 / 0.1989 ms | Frozen scene simulation, four expected throws |
| Frontend scene apply, dev deterministic | 28 | 0.0094 / 0.0819 ms | Frozen scene simulation |
| Browser `/api/plan` round trip, typed add | 16 | 13 / 19 ms | One Chromium loopback run, local parser |
| Browser scene, typed add | 16 | 0 / 1 ms | App rounded timer; zero means below 0.5 ms |
| Browser submit to activity log | 27 | 47.2 / 52.9 ms | Local UI proxy, not a confirmed paint |

The browser `view` timer was 31/32 ms at p50/p95 (n=27). It ends at a two-animation-frame floor and cannot prove visual presentation. No stage values from different evidence classes are added together. RPC round trip, actual provider planning, speech-to-scene and production end-to-end latencies remain unmeasured. N6 retains its original thresholds for M6.

## Real recordings and transcript replay

All 30 slots now have consent and human-verified reference fields. The original local WAVs total **118.33 seconds**. Reversible evaluation copies were peak normalized to −9 dBFS and padded with 0.5 seconds of **digital silence** at each end, for **148.33 submitted seconds** if every file is sent once. The originals are under ignored `audio/original/`; `audio-preparation.json` records original and prepared hashes and frame counts. The generated manifest has 30 valid files, one pseudonymous speaker, and unknown microphone/noise categories. The padding is synthetic silence, not recorded room tone; that distinction matters when interpreting endpointing. The replacement `rec-0006` was confirmed by the speaker to match its reference text. Its new hash supersedes the old manifest hash for future runs and is **not** the waveform used in the historical M2 paired smoke.

The actual per-turn M2 provider transcript artifacts were stored in temporary run directories that are no longer present. The M2 report preserves aggregate WER and timing but does not contain the exact hypotheses. Therefore actual-provider transcript-to-action replay **cannot be scored** from the available evidence; no transcripts were reconstructed from WER. The prepared 30-recording manifest is an input gate only. The matched 30-recording provider evaluation has not started, consistent with the prior instruction.

## M3.1 offline update (20 December 2026)

See [M3.1 speech-to-action reliability](m31-reliability.md) for the full root-cause attribution, Gnani `keyterms`/`topic` wiring, semantic safety policy, STT comparison plan, and bounded retest proposal. Updated offline totals: **274** frontend tests passed, **106/106** frozen `commandEval.test.ts` checks passed, **5/5** Node harness tests passed, **197** backend + harness pytest tests passed (1 existing xfail), **47** worker tests passed, and `verify_dispatch.py` passed. Incorrect mutation rate on replayed Smoke 1 & Smoke 2 STT errors dropped to **0/5 (0%)**, with **3/3** misrecognitions producing clarification suggestions for `Redis` and **0/12 (0%)** unnecessary clarifications on unambiguous fast-path and typed custom commands.

## Remaining gates

1. Two bounded smokes ran; the second captured five turns but semantic acceptance failed; see [the report](m3-cloud-smoke.md). Obtain fresh approval before any further provider room. Resolve technical entity errors and the final harness check offline first.
2. Recover exact M2 provider transcripts if an archived run exists, or collect them during an approved future run; then replay offline against the human instructions.
3. Run the full paired 30-recording provider evaluation only after a separate cap and approval. Expand beyond one speaker and measured device/noise conditions.
4. Verify the microphone shutdown race fix with a real provider stream and improve technical entity recall before general LiveKit mutation rollout.
5. Resolve the component-boundary and collision gaps, and reconcile the frozen arrange case in a new dataset version. Keep N6 open for M6. Do not start M4 automatically.
