# Voxraft M3 handoff — 20 December 2026

> **Superseded by M4 (20 December 2026):** Offline M4 implementation, verification, and the bounded Cloud verification proposal are documented in [M4 interaction reliability](m4-interaction-reliability.md) and [M4 evaluation](m4-evaluation.md). M5 has not started.

## M3.1 status update (20 December 2026)

Offline M3.1 reliability improvements are complete; see [M3.1 reliability report](m31-reliability.md):
- **Harness defects fixed and tested offline:** extracted `evals/livekit/m3_smoke_helpers.mjs` (`buildProjectPersistenceUrl` with explicit base origin, `matchTurnReceipt`, `validateFiveTurnAttribution`, `validatePersistedScene`, `pollProjectPersistence`) and `build_acceptance_report` / `verify_manifest_clips` in `m3_mutation_smoke.py`; fixed pre-existing `project_id` drift in `verify_dispatch.py`.
- **Gnani adaptation wired:** `livekit-plugins-gnani==1.9.5` already supports `keyterms`, `topic`, and live `update_options(keyterms=...)` (no custom adapter needed; n-best and real confidence are not exposed). Worker now initializes `gnani.STT` with `DIAGRAM_STT_TOPIC` + `DEFAULT_STT_KEYTERMS` and updates keyterms from snapshot responses only when changed.
- **Semantic safety & error receipts:** added deterministic `src/semanticSafety.ts` (clarifies uncertain labels/references without silently rewriting transcripts, preserves typed arbitrary custom nodes and fast-path determinism, rejects destructive voice edits and unsupported styles), fixed stray article punctuation in `src/targetResolver.ts` and `backend/main.py`, and mapped HTTP 503/429 in `App.tsx`/`CommandGateway` to structured failure reasons (`planner_unavailable: ...`).
- **Offline gates green:** `typecheck`, `build`, 274 frontend tests, 106/106 frozen `commandEval`, 5/5 Node harness tests, 197 backend/harness pytest (1 existing xfail), 47 worker pytest, `eval_baseline.py validate`/`audio-check`, and `verify_dispatch.py`.
- **Bounded Cloud retest (Smoke 3) completed & accepted:** See [m3-cloud-smoke.md](m3-cloud-smoke.md#third-approved-room-m31-retest-accepted-55-intended-actions-021-wer). With Gnani Prisma v3.0 `keyterms` + `topic` enabled: `status: "accepted"`, **0/21 WER (0.0%)**, **6/6 entity recall** (`Redis` 2/2), **5/5 intended actions** (4 direct + 1 genuine clarification `rec-0014` → `Frontend`), **0/5 incorrect mutations**, `rec-0022` correction (`Kafka` → `Redis`) + `Undo` verified, `stored == finalScene` (rev 12, 5 nodes, 1 edge), `leases: 0`, `cloudRoomAfter: false`. Note: `DIAGRAM_STT_TOPIC` contained `'No, use Redis instead'`, so test neutral topic wording & unseen terms before generalizing.
- **M3.2 3-arm ablation completed (15/15 rooms, `cleanupAllVerified: true`):** See [m32-ablation-results.md](m32-ablation-results.md). On the 30-recording corpus (`9` previously tested / `21` unseen), **Config C (`keyterms` + neutral topic)** achieved **4.65% overall WER** (3.12% unseen vs 15.62% baseline), **95.83% entity recall** (96.88% unseen vs 75.00% baseline), **0 true vocab over-bias substitutions** (fixing B's `"redo"` → `"Redis"` error on `rec-0016`), **23/30 intended correct** (`15` direct, `2` clarified, `2` mock planner, `4` expected non-mutation, `0` incorrect mutations, `0` unnecessary clarifications), and `1,092.0 s` total room time / `997.5 s` submitted audio (0 LLM/TTS calls). Note: `rec-0025` appears to contain audio saying `"Duplicate delivery."` in all 3 arms.
- **Next step:** Keep **Config C (`keyterms_topic`)** with neutral topic as the LiveKit Gnani default. Before generalizing further or starting M4, consider recording the 8-prompt unseen/homophone challenge set (`m32_challenge_plan.json`), inspecting `rec-0025` audio, and expanding beyond one speaker. Do **not** start M4 automatically.

## Current status and boundaries

M3's authenticated LiveKit worker-to-browser RPC mutation path is implemented and **default off**. Two separately approved, capped `voiceai` Cloud/Gnani rooms exercised it. The second delivered five distinct completed turns and five matched RPC receipts, but only **2/5 intended actions** were correct. Redis was misrecognized in both mentions. **M3 semantic acceptance is open.** The legacy transport and LiveKit transcript shadow mode remain available. No TTS or LLM provider was initialized during the M3 smokes. Do not start the full 30-recording provider evaluation or M4 automatically. N6 stays open for M6 with unchanged thresholds.

The second room approval is exhausted. Any further Cloud or Gnani evaluation requires a new explicit usage cap and approval. The five-recording M2 paired comparison is historical evidence; the complete 30-recording paired evaluation has not run.

## Where the implementation lives

| Area | Primary files and responsibility |
| --- | --- |
| API session and signed dispatch | [`backend/livekit_sessions.py`](../../backend/livekit_sessions.py): opt-in flag, authenticated room ticket, signed worker claim, lease, cleanup |
| Worker | [`voice_agent/worker.py`](../../voice_agent/worker.py): bound microphone, streaming STT and turn assembly, snapshot/submit RPC, same-payload retry, stream termination |
| Browser room | [`src/livekitSession.ts`](../../src/livekitSession.ts): caller/session/project/lease checks, RPC registration and disconnect cleanup |
| Protocol | [`src/voiceRpc.ts`](../../src/voiceRpc.ts): strict version 1 payload and receipt schemas |
| Scene gateway | [`src/commandGateway.ts`](../../src/commandGateway.ts): typed/legacy/LiveKit FIFO, revision and context checks, idempotent receipt cache, reload uncertainty tombstones |
| Canonical scene | [`src/App.tsx`](../../src/App.tsx), [`src/project.ts`](../../src/project.ts), [`src/SiteApp.tsx`](../../src/SiteApp.tsx): revision, scene commit, persistence, undo/redo, voice safety guard |
| Evaluation | [`evals/livekit/m3_mutation_smoke.py`](../../evals/livekit/m3_mutation_smoke.py), [`m3_mutation_smoke.mjs`](../../evals/livekit/m3_mutation_smoke.mjs): isolated capped room and browser playback |

Mutations require `VOXRAFT_VOICE_TRANSPORT=livekit`, `VOXRAFT_SPEECH_MODE=gnani` and `VOXRAFT_LIVEKIT_MUTATIONS=1` on both API and worker. Otherwise the flag is off. The worker receives only the scoped scene snapshot, not the full diagram; the browser owns the canonical scene. Destructive voice edits require typed confirmation. The RPC contract, revision semantics, retry behavior and limitations are in [M3 RPC execution](m3-rpc-execution.md).

## Evidence at handoff

The [M3 Cloud smoke report](m3-cloud-smoke.md) has per-recording hypotheses, receipts, WER, timings, usage and errors. The second room's punctuation-normalized WER was **3/21 = 14.3%**; exact technical entity mentions were **4/6**, including Redis **0/2**. All five turns completed, with zero duplicate turns. The intentional pauses in the move and correction clips did not create extra turns. Browser-observed turn-event to receipt intervals were 187–470 ms. Audio-end recognition and endpointing latency were not reliably instrumented; do not substitute the turn-to-receipt measurement for them.

Second-room worker input was approximately **33.08 seconds** including silence and padding. The full orchestration lasted 51.124 seconds, which conservatively bounds connected room time; two-participant usage was below 102.248 participant-seconds. Both remain below the approved 90-second room and 180 participant-second caps. Cloud and Gnani billed usage was unavailable locally. The session ended, leases were zero, the room was absent and the worker stream terminated. The isolated project persisted revision 10, five nodes and one edge. The first room had only four captured turns because of a harness attribution error; it was also under its caps and cleaned up.

The second browser harness failed **after** capturing all five turn/receipt pairs: its final persistence poll constructed `new URL(location.pathname)` without a base. The URL code has been corrected offline, but not rerun in Cloud. The report therefore remains `incomplete` for automated harness acceptance even though the SQLite project was verified offline. The fifth command's transcript was “No. Use radix instead.” and received HTTP 503 because it missed the authored Redis mock and no LLM provider was configured; the scene was unchanged. Its receipt exposes a generic `ApiError`. The 422 path for “Make this believe” now returns a specific `rejected` reason, verified in the second room.

Offline checks before the rooms: typecheck/build passed; 260 frontend tests, 187 backend tests with one existing xfail, and 43 worker tests passed. Frozen backend evaluation: 70 pass, 3 repaired known gaps, 2 open known gaps, 21 skipped, zero failures. A typed local Chromium run passed 27/27 commands with undo/redo. After the final harness URL fix, JavaScript and Python syntax checks passed; the final browser change has no live retest. See [M3 offline evaluation](m3-evaluation.md) for evidence-class limits.

## Corpus and private artifacts

The 30 verified local recordings are described in [`evals/audio-corpus/README.md`](../../evals/audio-corpus/README.md). Their prepared WAVs and manifest total **148.33 seconds** including 0.5 seconds of synthetic silence at each end; originals total 118.33 seconds. All are one speaker, with unknown microphone and noise metadata. `rec-0006` was replaced and the speaker confirmed its reference still matches; it is a different waveform from the M2 historical smoke. The original WAVs and local recording metadata are ignored private files. Preserve them and their hashes; do not rerun `prepare_audio.py --write` on prepared audio. The exact M2 per-turn provider transcripts are no longer available from their temporary directories, so M2 transcript-to-action replay cannot be reconstructed from aggregate WER.

The two M3 private report directories are `/tmp/voxraft-m3-smoke-m3chjzk_/` and `/tmp/voxraft-m3-smoke-l8bxlw4k/`. They contain per-turn transcripts and logs and are local evidence, not versioned release artifacts. The second report's `status: incomplete` reflects the final harness exception. Credentials are read from local configuration by the smoke runner and must not be copied into a report or commit.

## Next work, in order

1. Review the two technical-entity failures and the unsafe wrong-node mutation. Evaluate an explicit confirmation or entity validation policy offline before considering broader mutation access. Keep endpointing settings and providers unchanged until evidence warrants a change.
2. Improve the generic HTTP 503 receipt and strengthen offline harness checks around final persistence, lifecycle recording after an exception, and per-clip audio coverage. The URL construction fix is already in place and passes syntax checks.
3. Measure speech-end-to-final-transcript and final-transcript-to-turn-completion on clocks that can be compared. The present browser turn-to-receipt values cover only the later stage.
4. If another limited Cloud/Gnani test becomes necessary, prepare its exact scope, audio seconds and caps, then request **fresh approval**. The previous two room approvals do not authorize it.
5. Keep the full 30-recording legacy/LiveKit paired evaluation separate and approval gated. Verify identical waveform hashes, frame counts and recognition settings; count every submitted frame, including silence. Do not start M4. Reassess N6 in M6 without changing its thresholds here.

## Review and verification commands

The branch is `main` at base commit `a5a4831`. The current M0–M3 working tree is **uncommitted** and contains both tracked modifications and untracked additions. Review `git status --short` before any commit; avoid staging local `.env`, WAV originals, private reports or temporary directories. The commands below are offline and do not call providers:

```bash
npm run typecheck
npm run build
npx vitest run
backend/.venv/bin/pytest -q backend/tests
voice_agent/.venv/bin/pytest -q voice_agent/tests
backend/.venv/bin/python backend/eval_baseline.py audio-check
node --check evals/livekit/m3_mutation_smoke.mjs
python -m py_compile evals/livekit/m3_mutation_smoke.py
```

The full room runner also requires the explicit `VOXRAFT_M3_PROVIDER_APPROVED=1` execution marker, but that marker is a guard rather than standing authorization. Do not run it from this handoff alone.
