# M2 evaluation status

## Evidence as of 19 December 2026

M2's streaming and turn behavior has offline tests and a [completed five-recording paired real-speech smoke](m2-paired-five-smoke.md). The M1 connection-only Cloud smoke remains separate evidence. The real-speech manifest contains five consented, human-verified recordings with matching WAV hashes. Both arms had 33.3% WER and 58.3% technical entity recall; LiveKit completed five turns without premature or duplicate turns. The full 30-recording evaluation remains open.

The [30 prompt recording plan](../../evals/audio-corpus/recording-plan.json) spans 17 development categories. Five slots are ready for the initial smoke; two additional WAVs are recorded but not verified. The [recording protocol](../../evals/audio-corpus/README.md) requires consent, native capture and lossless conversion to 16 kHz mono PCM WAV, human verification, file hashes and privacy separation. Prompts inherit the frozen dataset split; no held-out case was used for this plan. Repeated intentional commands have separate recording slots. Fragment cases preserve the specified pause within a single instruction; correction and clarification context must be supplied separately during evaluation.

## Matched comparison protocol

After recordings and provider approval, feed identical WAV samples to the legacy WebSocket relay and LiveKit worker under matched language, model, room conditions and session limits. Capture each recognizer's final hypothesis by recording ID in separate private JSON files. Use `python3 evals/audio-corpus/compare.py --legacy legacy.json --livekit livekit.json`; it reports paired clip count, missing hypotheses and strict micro-averaged WER without displaying transcripts. The tool performs no network or provider calls. Both arms need independent session and participant usage counts. Do not tune on held-out cases.

For each arm record: WER and technical entity accuracy against human references; completed-turn correctness, premature endpointing, incorrect merging and duplicate-turn rate; end-of-speech to final segment and final segment to completed turn latency; shadow route correctness; failures and reconnect outcomes. Report p50, p95, sample counts and failures. Speech timestamps must share a clock domain: worker monotonic events can measure worker-stage deltas, browser `performance.now` can measure UI deltas, and provider or Cloud timestamps require synchronization before subtraction. Separate transport, recognition and endpointing figures. Ordinary production logs should contain IDs, event types and sanitized error classes only.

## Current result and limits

Final offline gates included frontend typecheck and build, 248 frontend tests across 29 files; backend 182 passed and one existing expected failure; worker 38 passed; 12 corpus-tool tests passed; and the frozen development command evaluation with four known gaps and zero unexpected failures. The backend reported one Starlette test-client deprecation warning. The five-clip provider smoke now measures real microphone recordings and turn timing, while broader speakers, noise conditions and full 30-case coverage remain unmeasured. Gnani plugin 1.9.5 discards interim text and has no public stream-ready callback, so the browser cannot show Listening during initial silence.

## Provider budget gate

The [local recorder](../../evals/audio-corpus/recorder.py) is available on loopback for all 30 frozen slots. It saves full WAV files, including intentional pauses and room tone, and requires replay before a human reference transcript can be verified. The [manifest builder](../../evals/audio-corpus/manifest_builder.py) checks consent, format, level, timing, hashes and the human verification flag. Five takes passed and were written to the manifest. `rec-0008` was extended with 0.400 seconds of room tone copied from the same take; `rec-0010` received 4.761 dB linear PCM gain. The untouched originals are retained privately, and the changes and original hashes are in local metadata. The [five recording smoke preflight](../../evals/audio-corpus/smoke.py) selects compound, architecture terminology, continuation and two separately recorded identical commands. It batches them into one bounded legacy stream and one LiveKit room. The 54.720-second scheduled waveform includes 24.720 seconds of recorded files, six seconds of lead silence, four five-second gaps and four seconds of tail silence. The [smoke scorer](../../evals/audio-corpus/score_smoke.py) reports paired WER, technical entity recognition, turn and duplicate counts, and receipt latency from the annotated speech boundary on each arm's own clock. That latency includes transport; provider-only recognition latency is unavailable from this path.

The smoke runner is dry by default. External execution requires a verified manifest, an explicit command flag and an approval marker. The [first approved provider run](m2-first-provider-smoke.md) exercised both arms but was not an accepted pair: the evaluation browser omitted session heartbeats, so its LiveKit worker stopped after the first clip. The harness now renews the lease and rejects early disconnect or incomplete worker frame coverage. Legacy provider frames, including final packet padding, and LiveKit worker audio frames are counted separately from the WAV schedule. The run checks provider stream closure, worker termination, room deletion, ended session and zero lease before accepting results.

Required credentials were the existing LiveKit project key pair for the API and worker and a server-side Gnani API key. No TTS or LLM credential was used. The initial five-recording smoke scheduled **54.720 seconds per arm** including silence. The legacy stream transmitted **54.720 seconds** including final packet padding. The first LiveKit worker pushed **about 21.360 seconds** before lease expiry; the approved LiveKit-only continuation pushed **about 54.340 seconds**. Combined locally observed M2 Gnani input is **about 130.420 seconds**. The continuation room connected for **62.240 seconds**, at most **124.480 participant-seconds** for two participants. Cloud-metered usage and monetary cost are unavailable through the local CLI. The full 30 recording comparison needs its own approval and cap calculated from verified WAV durations.

N6 remains open under its original thresholds for further M6 evaluation. M3 has not started; mutation receipts and scene revisions belong to M3, and the user explicitly held progression after this smoke.

## M2 acceptance checklist

| Criterion | Status |
|---|---|
| Authorized microphone selected and fed to STT | Passed in mocked tests and the five-recording real provider smoke |
| Interim and final event handling | Passed in offline tests; pinned Gnani plugin suppresses provider interims |
| Final segment distinct from completed turn | Passed in turn tests |
| Incomplete instruction protected from premature completion | Five smoke turns complete; intentional pause yielded two finals and one turn |
| Duplicate and stale turn suppression | Passed in worker/frontend tests; provider reconnect ID behavior unmeasured |
| Shadow route leaves scene, undo and project storage unchanged | Passed in API and frontend tests |
| Legacy transport and M1 connection lifecycle | Legacy submitted all five clips with verified stream closure; M1 evidence retained |
| Cancellation and cleanup | Smoke room absent, session ended, zero leases and worker stream summary; one shutdown race logged and fixed offline |
| At least 30 real command recordings and matched WER | Five paired smoke results measured; full 30 comparison pending |
| N6 historical latency thresholds | Open for M6; unchanged |

The five-clip smoke is initial measured speech evidence. M2 full real-speech acceptance remains pending the 30-recording comparison and broader speaker coverage. M3 execution remains paused.
