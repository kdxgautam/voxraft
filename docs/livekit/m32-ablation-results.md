# Voxraft M3.2 — Generalization & Ablation Results

20 December 2026. All three matched configurations (**A: baseline**, **B: keyterms**, **C: keyterms + neutral topic**) ran against the exact same 5 stitched WAV files covering all **30 frozen corpus recordings** (`15` LiveKit Cloud `voiceai` rooms total, `0` external LLM calls, `0` TTS calls, `cleanupAllVerified: true`). Safety policies (`src/semanticSafety.ts`) and endpointing (`900 / 4000 / 30000 ms`) stayed fixed across every arm.

- **Recommendation:** Adopt **Config C (`VOXRAFT_STT_ADAPTATION=keyterms_topic`)** with the neutral domain topic as the LiveKit Gnani default. It matches Config B's large WER and entity-recall gains over baseline while **eliminating** the only true keyterm over-bias substitution (`rec-0016`: `"redo"` → `"Redis"` in B, `"Redo."` in C).
- **Authorization status:** The M3.2 3-arm approval is exhausted. M4 has **not** started. N6 remains open for M6.
- **Private evidence directory:** `/tmp/voxraft-m32-ablation-a4kbo6gp/` (not committed; contains `ablation_raw.json`, `ablation_stt_scores.json`, `ablation_semantic_scores.json`, `hypotheses_{A,B,C}.json`, and logs).

---

## 1. Speech recognition ablation (`ablation_stt_scores.json`)

| Partition | Metric | **A: Baseline** | **B: Keyterms only** | **C: Keyterms + neutral topic** | Δ (B − A) | Δ (C − B) |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| **Overall** (30 clips, 172 words, 48 entities) | WER | 31/172 (**18.02%**) | 8/172 (**4.65%**) | 8/172 (**4.65%**) | **−13.37 pp** | 0.00 pp |
| | Entity recall | 33/48 (68.75%) | 46/48 (95.83%) | **46/48 (95.83%)** | **+27.08 pp** | 0.00 pp |
| | Exact-entity clips | 56.7% | 90.0% | **93.3%** | +33.3 pp | **+3.3 pp** |
| | Boosted-keyterm substitutions | 0 (0.0%) | 3 (10.0%) | **1 (3.3%)**\* | +3 | **−2** |
| | Turns complete (expected 29) | 27/29 (prem 2) | 28/29 (prem 1) | 27/29 (prem 2) | +1 | −1 |
| | Fragment drop (`rec-0027`) | 0/1 (spurious turn) | **1/1** | **1/1** | +1 | 0 |
| **Previously tested** (9 clips, 44 words, 16 entities) | WER | 11/44 (25.00%) | 4/44 (**9.09%**) | 4/44 (**9.09%**) | **−15.91 pp** | 0.00 pp |
| | Entity recall | 9/16 (56.25%) | 15/16 (**93.75%**) | 15/16 (**93.75%**) | **+37.50 pp** | 0.00 pp |
| | Exact-entity clips | 22.2% | **88.9%** | **88.9%** | +66.7 pp | 0.0 pp |
| | Boosted-keyterm substitutions | 0 (0.0%) | 1 (11.1%)\* | 1 (11.1%)\* | +1 | 0 |
| **Unseen corpus** (21 clips, 128 words, 32 entities) | WER | 20/128 (15.62%) | 4/128 (**3.12%**) | 4/128 (**3.12%**) | **−12.50 pp** | 0.00 pp |
| | Entity recall | 24/32 (75.00%) | 31/32 (**96.88%**) | 31/32 (**96.88%**) | **+21.88 pp** | 0.00 pp |
| | Exact-entity clips | 71.4% | 90.5% | **95.2%** | +19.1 pp | **+4.7 pp** |
| | Boosted-keyterm substitutions | 0 (0.0%) | 2 (9.5%) | **0 (0.0%)** | +2 | **−2** |

\*In **Arm C**, the sole flagged substitution (`rec-0006`) is `"front end"` → `"frontend"` (two words normalized to canonical single-word spelling, not a semantic substitution). **Arm B** had the same `"front end"` → `"frontend"` on `rec-0006` and `rec-0023`, **plus one true over-bias error** on `rec-0016`: reference **`"redo"`** → **`"Redis."`**. Adding the neutral topic in **Arm C** restored `rec-0016` to **`"Redo."`**.

*(Zero duplicate turns and zero missing turns in all three arms.)*

---

## 2. Real-pipeline semantic evaluation (`ablation_semantic_scores.json`)

Evidence class: **OFFLINE_REPLAY_OF_REAL_STT** (`src/m32ReplayExternal.test.ts` driving real `evaluateSemanticSafety` + `CommandGateway` + `resolvePlannedActions` + `execute` + `replaceLastEdit` with fixed policies and frozen/authored mocks).

| Partition | Arm | Intended correct | `direct` | `clarified` | `mock_planner` | `clarified→mock` | `expected_non_mut` | `blocked_safe` | Incorrect mut. | Clarif. rate (unnec.) | Gateway `p50 / p95` |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Overall** (30) | **A** | 17/30 (56.7%) | 7 | 4 | 1 | 1 | 4 | 12 | **1 (3.3%)** | 16.7% (0) | `0.489 / 5.402 ms` |
| | **B** | 22/30 (73.3%) | 14 | 2 | 2 | 0 | 4 | 8 | **0 (0.0%)** | 6.7% (0) | `0.173 / 0.601 ms` |
| | **C** | **23/30 (76.7%)** | **15** | 2 | 2 | 0 | 4 | 7 | **0 (0.0%)** | 6.7% (0) | `0.152 / 0.523 ms` |
| `previously_tested` (9) | **A** | 5/9 (55.6%) | 2 | 2 | 0 | 1 | 0 | 4 | 0 (0.0%) | 33.3% (0) | `2.098 / 5.055 ms` |
| | **B** | 6/9 (66.7%) | 5 | 0 | 1 | 0 | 0 | 3 | 0 (0.0%) | 0.0% (0) | `0.178 / 0.555 ms` |
| | **C** | **6/9 (66.7%)** | **5** | 0 | 1 | 0 | 0 | 3 | 0 (0.0%) | 0.0% (0) | `0.152 / 0.219 ms` |
| `unseen_corpus` (21) | **A** | 12/21 (57.1%) | 5 | 2 | 1 | 0 | 4 | 8 | **1 (4.8%)** | 9.5% (0) | `0.449 / 5.402 ms` |
| | **B** | 16/21 (76.2%) | 9 | 2 | 1 | 0 | 4 | 5 | 0 (0.0%) | 9.5% (0) | `0.172 / 0.601 ms` |
| | **C** | **17/21 (81.0%)** | **10** | 2 | 1 | 0 | 4 | 4 | 0 (0.0%) | 9.5% (0) | `0.171 / 0.523 ms` |

### Notable per-clip observations

- **Only incorrect mutation (Arm A, `unseen_corpus`):** `rec-0024` (`"Add a Redis cache for session storage"`) → Arm A transcribed **`"Add a ready squash for season storage."`** and created a multi-word wrong node. Arms **B** and **C** transcribed it identically and correctly.
- **True keyterm over-biasing (Arm B only):** `rec-0016` (`"redo"`) → Arm A `"Ridu."`, Arm B **`"Redis."`**, Arm C **`"Redo."`** (applied directly!).
- **Strict mock-lookup caveat:** In Arms B and C, `rec-0002`, `rec-0006`, `rec-0019`, and `rec-0023` were accurately transcribed (`"Add Redis and connect it to frontend."`, `"Create frontend, API gateway, auth service, order service, and PostgreSQL database."`, `"Rename frontend to web app and colour it green."`), but were counted `blocked_safe` because the offline evaluator's exact-string mock matcher rejected punctuation / `"frontend"` / `"colour"` differences (in production, these route to the configured AI planner).
- **Audio-corpus hygiene findings (all 3 arms agreed identically):**
  - `rec-0025` (reference `"add redis"`) produced **`"Duplicate delivery."`** on A, B, and C—indicating the recorded audio likely contains the prompt/label words rather than `"add redis"` (verify locally; do not edit the frozen manifest silently).
  - `rec-0012` (reference `"Rename Frontend to Web App"`) produced **`"Rename content to web app."`** on A, B, and C.
  - `rec-0009` (destructive `"Remove the authentication service..."`) was accurately transcribed by B & C and safely blocked awaiting typed confirmation (`blocked_safe`).

---

## 3. Stage-level STT latencies (ms, receipt clocks)

| Partition | Arm | `speechEnd → final` (p50 / p95) | `final → turn` (p50 / p95) | `speechEnd → turn` (p50 / p95) |
| --- | --- | ---: | ---: | ---: |
| **Overall** | A | 1,458.4 / 2,936.5 | 1,024.8 / 1,229.8 | 2,470.4 / 3,587.3 |
| | B | **1,367.2 / 1,655.4** | 1,024.0 / 1,162.3 | **2,310.2 / 2,679.0** |
| | C | 1,370.0 / 1,741.5 | 1,023.9 / 1,149.0 | 2,403.1 / 2,739.0 |
| `previously_tested` | A | 1,490.0 / 2,331.6 | 1,022.4 / 1,200.4 | 2,487.2 / 3,150.6 |
| | B | 1,429.9 / 1,720.5 | 1,023.9 / 1,107.2 | 2,436.5 / 2,746.6 |
| | C | 1,410.6 / 1,726.0 | 1,023.9 / 1,149.0 | **2,292.5 / 2,749.9** |
| `unseen_corpus` | A | 1,402.8 / 2,936.5 | 1,024.8 / 1,229.8 | 2,401.2 / 3,587.3 |
| | B | **1,367.2 / 1,498.9** | 1,024.0 / 1,162.3 | **2,301.9 / 2,555.1** |
| | C | 1,370.0 / 1,741.5 | 1,024.0 / 1,147.3 | 2,403.1 / 2,733.0 |

*Note:* Offline `gatewayMs` timings in Section 2 are a separate evidence class and must not be added to STT receipt latencies.

---

## 4. Usage, continuity, and cleanup audit

- **Total completed rooms:** **15 / 15** (`A`: 5, `B`: 5, `C`: 5), byte-identical stitched WAVs across all three arms.
- **Total connected room time:** **1,092.0 s (18.20 min)** vs 1,650 s hard ceiling (**66.2%** of ceiling).
- **Participant-seconds upper bound:** **2,184.0 s** vs 3,300 s hard ceiling.
- **Total worker-submitted audio:** **49,875 frames × 20 ms = 997.5 s (16.63 min)** including lead/gap/tail silence.
- **External LLM / TTS calls:** **0 / 0**.
- **Cleanup verified:** `cleanupAllVerified: true` — every session ended (`status = 'ended'`), `voice_sessions` leases = `0`, and every LiveKit Cloud room confirmed absent.
- **Runner recovery note:** The first run stopped locally before `B/P1` opened a room (5/hr local SQLite sign-up limit); resuming with per-arm isolated SQLite DBs reused Arm A cleanly. The second run completed `B` 5/5 + `C/P1`, `C/P2`, and cleaned up `C/U1` without logging `worker.speech_summary` (likely teardown timing); the third resumed cleanly reusing 12/15 verified batches to finish `C/U1`, `C/U2`, and `C/U3` with zero wasted Arm A/B replays.
- **Limitations remaining:** Single speaker (`spk-001`), unknown mic/noise conditions, `heldout` audio coverage = `0`, and the 8-prompt independent challenge set (`m32_challenge_plan.json`) has not yet been recorded.
