# Voxraft M3.2 — Generalization & Ablation Evaluation Plan

20 December 2026. **Completed — see [M3.2 measured ablation results](m32-ablation-results.md).** All three arms (15 LiveKit Cloud rooms, 0 LLM/TTS calls) completed with `cleanupAllVerified: true`. Frozen files under `evals/command-eval/v1/` and `evals/audio-corpus/` were not modified. M4 has **not** started.

## 1. Neutral STT topic & ablation configurations

In [`voice_agent/worker.py`](../../voice_agent/worker.py), the previous Smoke 3 topic (which contained `"and corrections like 'No, use Redis instead'"` and corpus component names) has been replaced with a strictly neutral domain description:

> `"Interactive technical diagram editing by voice. The speaker gives short commands to create, connect, arrange, style, rename, group, undo, or revise software system blocks, flowcharts, hierarchies, mind maps, and containers."`

A unit test (`test_diagram_topic_is_neutral_and_excludes_evaluation_entities`) enforces that `redis`, `frontend`, `api gateway`, `auth service`, `postgresql`, `kafka`, and `no, use` never appear in `DIAGRAM_STT_TOPIC`.

Controlled via `VOXRAFT_STT_ADAPTATION` in `voice_agent/worker.py`:

| Arm | `VOXRAFT_STT_ADAPTATION` | `keyterms` | `topic` | Dynamic snapshot `update_options` |
| --- | --- | --- | --- | --- |
| **A** | `baseline` | `None` | `None` | Disabled |
| **B** | `keyterms` | `DEFAULT_STT_KEYTERMS` (37 terms) | `None` | Enabled |
| **C** | `keyterms_topic` | `DEFAULT_STT_KEYTERMS` (37 terms) | Neutral `DIAGRAM_STT_TOPIC` | Enabled |

### Fixed parameters across all three arms

- Provider/model/locale/format: Gnani `prisma-v3.0`, `en-IN`, `transcribe`, 16 kHz mono PCM, `use_streaming=True`.
- Endpointing: `endpoint_ms=900`, `continuation_ms=4000`, `max_turn_ms=30000`.
- Audio framing: 6 s lead silence, 5 s inter-clip gap, 5 s tail silence.
- Semantic safety policy: [`src/semanticSafety.ts`](../../src/semanticSafety.ts) unchanged.
- Zero TTS and zero external LLM calls during the ablation run.

## 2. Matched 30-recording schedule & partitions

All 30 recordings in `evals/audio-corpus/manifest.json` passed consent, SHA-256, 16 kHz mono PCM16, human-reviewed `speechTiming`, and frozen prompt/case binding checks in [`evals/livekit/m32_ablation_plan.py`](../../evals/livekit/m32_ablation_plan.py).

- **`previously_tested` (9 clips, 44.387 s recorded):** `rec-0002`, `rec-0004`, `rec-0006`, `rec-0007`, `rec-0008`, `rec-0010`, `rec-0014`, `rec-0022`, `rec-0025` (used in earlier M2/M3 smokes).
- **`unseen_corpus` (21 clips, 103.943 s recorded):** `rec-0001`, `rec-0003`, `rec-0005`, `rec-0009`, `rec-0011`, `rec-0012`, `rec-0013`, `rec-0015`, `rec-0016`, `rec-0017`, `rec-0018`, `rec-0019`, `rec-0020`, `rec-0021`, `rec-0023`, `rec-0024`, `rec-0026`, `rec-0027`, `rec-0028`, `rec-0029`, `rec-0030` (never used in prior smokes).

| Batch | Partition | Clips | Recorded audio | Inserted silence | Submitted audio | Est. room time | Room cap | Stitched SHA-256 prefix |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| `P1` | `previously_tested` | 5 | 21.384 s | 31.000 s | 52.384 s | 66.384 s | 110 s | `5c0baf6fa5cf7fd7` |
| `P2` | `previously_tested` | 4 | 23.003 s | 25.999 s | 49.002 s | 63.002 s | 110 s | `1250693e02b2fcf7` |
| `U1` | `unseen_corpus` | 7 | 34.392 s | 41.000 s | 75.392 s | 89.392 s | 110 s | `6769f70b2d28e0a2` |
| `U2` | `unseen_corpus` | 7 | 33.026 s | 41.000 s | 74.026 s | 88.026 s | 110 s | `aad21962fa122c6e` |
| `U3` | `unseen_corpus` | 7 | 36.525 s | 41.000 s | 77.525 s | 91.525 s | 110 s | `14396b148dd0efa6` |

> **Note:** In `recording-plan.json`, all 30 audio slots currently map to `dev` frozen cases; `heldout` audio coverage is `0`. Generalization metrics therefore distinguish `previously_tested` (9) vs `unseen_corpus` (21) plus the independent challenge set below.

## 3. Independent challenge set (optional consented recording)

Defined in [`evals/livekit/m32_challenge_plan.json`](../../evals/livekit/m32_challenge_plan.json) (8 prompts, ~32 s estimated raw speech; verified absent from `DEFAULT_STT_KEYTERMS` by `test_challenge_plan_excludes_boosted_keyterms_for_unseen_tech`):

- **Unseen technical terms (4):** `Add ClickHouse`, `Add Temporal`, `Add Valkey`, `Connect Temporal to ClickHouse`.
- **Arbitrary custom names & homophone over-bias probe (4):** `Add Zephyr`, `Add Ledger Service`, `Add Reddish` (near-homophone of boosted `Redis` to detect incorrect vocabulary substitutions), `Add Mint Box`.

## 4. Metrics & tooling

- **Audio / STT scorer:** [`evals/livekit/m32_scorer.py`](../../evals/livekit/m32_scorer.py) (reuses `evals/audio-corpus/wer.py`). Measures per-partition WER, technical entity recall, exact-entity clip rate, **incorrect vocabulary substitutions** (`detect_vocab_substitutions` — flags boosted keyterms appearing in hypothesis when absent from reference), turn completion (treating `rec-0027` `'move the'` as an expected fragment drop), premature/duplicate/missing turns, and `p50`/`p95` receipt latencies (`speechEndToFinal`, `finalToTurn`, `speechEndToTurn`).
- **Real-pipeline semantic evaluator:** [`src/m32Evaluator.ts`](../../src/m32Evaluator.ts). Drives the real `evaluateSemanticSafety` + `resolveClarificationAnswer` + `CommandGateway` + `resolvePlannedActions` + `execute` + `replaceLastEdit` pipeline, strictly separating:
  - `direct` (deterministic, no clarification, no planner mock)
  - `clarified` (succeeded after human clarification answer, no planner mock)
  - `mock_planner` / `clarified_then_mock_planner` (relied on frozen/authored planner mock)
  - `expected_non_mutation` (expected rejection, fragment drop, or UI review/layout trigger)
  - `blocked_safe` (no wrong mutation, e.g., destructive voice edit blocked awaiting typed confirmation)
  - `incorrect_mutation`

## 5. Offline dry-run baseline (30 human references, zero provider calls)

Evidence class: **OFFLINE_DETERMINISTIC** (`src/m32Evaluator.test.ts`).

| Partition | Clips | Intended correct | `direct` | `clarified` | `mock_planner` | `expected_non_mut` | `blocked_safe` | Incorrect mut. | Unnecessary clarif. | Gateway `p50 / p95` |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Overall** | 30 | 29/30 (96.7%) | 17 | 2 | 6 | 4 | 1 | **0 (0.0%)** | **0** | `0.533 / 9.027 ms` |
| `previously_tested` | 9 | 9/9 (100.0%) | 6 | 0 | 3 | 0 | 0 | **0 (0.0%)** | **0** | `0.724 / 9.027 ms` |
| `unseen_corpus` | 21 | 20/21 (95.2%) | 11 | 2 | 3 | 4 | 1 | **0 (0.0%)** | **0** | `0.452 / 3.967 ms` |

- `rec-0009` (destructive `"Remove the authentication service..."`) is safely `blocked_safe` on voice awaiting typed confirmation.
- `rec-0001` (`"make the database orange"`) and `rec-0018` (`"Connect the database to the API"`) legitimately clarify (`2/30` = 6.7% clarification rate, 0 unnecessary).
- Simulated baseline STT errors (`rec-0007` `"Add raisins."`, `rec-0014` `"Make this believe."`, `rec-0022` `"No. Use radix instead."`) produced **0/30 incorrect mutations** (`clarified`, `rejected`, and `clarified_then_mock_planner`, respectively).
- Independent challenge probe flagged `chal-0007` (`"Add Reddish"` → `"Add Redis"`) as `vocabOverBias: true`.

## 6. Estimated provider usage & approval request

No external test will run until you explicitly approve a budget option below. Execution is guarded by `--execute --approved-provider-calls --project voiceai` **and** `VOXRAFT_M32_PROVIDER_APPROVED=1`.

| Scope | Rooms | Recorded audio | Inserted silence | Expected submitted audio | Est. room time | Hard room-s ceiling | Hard participant-s ceiling | LLM / TTS calls |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **1 arm** (e.g., Config C only) | 5 | 148.33 s (2.47 min) | 180.00 s | **328.33 s (5.47 min)** | 398.33 s | 550 s | 1,100 s | 0 / 0 |
| **All 3 arms A + B + C** (full ablation) | 15 | 444.99 s (7.42 min) | 540.00 s | **984.99 s (16.42 min)** | 1,194.99 s | 1,650 s | 3,300 s | 0 / 0 |
| **Optional challenge set** (8 clips, after recording) | 1 / arm (3 total) | ~32 s / arm | 46 s / arm | **~78 s / arm (~234 s total)** | ~92 s / arm | 120 s / arm (360 s total) | 240 s / arm (720 s total) | 0 / 0 |

*Note:* Provider unit billing rates for Gnani and remaining LiveKit Cloud `voiceai` allowance are not exposed via the local CLI; confirm dashboard credits before approving. All 30 corpus recordings remain **1 speaker / unknown mic & noise**, so multi-speaker generalization requires separate consented recordings. M4 remains paused.
