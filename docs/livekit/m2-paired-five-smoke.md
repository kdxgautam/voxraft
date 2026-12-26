# M2 paired five-recording real-speech smoke

Date: 19 December 2026. Five consented, human-verified recordings were fed from the same 54.720-second source WAV to the legacy Gnani relay and the LiveKit Gnani pipeline. LiveKit media transport encodes the audio on its path; the source recording bytes were identical. The legacy arm was completed in the [first run](m2-first-provider-smoke.md); its byte-identical waveform SHA-256, 1,710 sent frames, provider stream closure and configuration were verified offline before one approved LiveKit-only continuation. Both paths used `prisma-v3.0`, `en-IN`, `transcribe`, 16 kHz and no key terms. Endpointing remained at 900 ms, continuation at 4,000 ms and maximum turn at 30,000 ms.

## Per-recording results

Technical entities are correctly recognized mentions over expected mentions. Latencies are in milliseconds from the human-marked speech end to the **last** final transcript receipt on each arm's local clock; they include transport. LiveKit endpointing latency is last final receipt to completed-turn receipt. The legacy relay has final segments but no completed-turn event.

| Recording | Legacy WER | LiveKit WER | Entities, both arms | End → last final, legacy / LiveKit | LiveKit final → turn | LiveKit turn outcome |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| `rec-0002` | 3/7 (42.9%) | 3/7 (42.9%) | 1/2 | 954 / 1,177 | 992 | One complete; no early or duplicate turn |
| `rec-0006` | 4/12 (33.3%) | 3/12 (25.0%) | 4/6 | 1,672 / 1,252 | 924 | One complete; no early or duplicate turn |
| `rec-0010` | 0/7 (0%) | 1/7 (14.3%) | 2/2 | 1,725 / 1,314 | 1,012 | One complete across intentional pause; no early or duplicate turn |
| `rec-0008` | 1/2 (50.0%) | 1/2 (50.0%) | 0/1 | 1,572 / 1,256 | 824 | One complete; no early or duplicate turn |
| `rec-0025` | 2/2 (100%) | 2/2 (100%) | 0/1 | 1,644 / 759 | 958 | One complete; no early or duplicate turn |

Both arms had **10 errors / 30 reference words = 33.3% WER** and **7/12 = 58.3% technical entity recall**, with exact technical entity sets on one of five clips. LiveKit had **5/5 structurally complete turns**, zero premature turns, zero duplicate turns, zero missing turns and zero detected cross-clip merges. This is structural completion: command action correctness was not established by this audio smoke. `rec-0010` generated two final segments in each arm, the first before annotated speech end (legacy −1,562 ms; LiveKit −1,826 ms). LiveKit held them as one turn after the full utterance. There were no provider interim transcript events, consistent with the pinned Gnani plugin behavior.

## Stage latency

| Stage | Legacy p50 / p95 | LiveKit p50 / p95 | Samples |
| --- | ---: | ---: | ---: |
| Annotated speech end → last final receipt | 1,644 / 1,725 ms | 1,252 / 1,314 ms | 5 each |
| Last final receipt → completed turn receipt | Unavailable | 958 / 1,012 ms | 5 LiveKit |
| Annotated speech end → completed turn receipt | Unavailable | 2,168 / 2,326 ms | 5 LiveKit |

These are receipt times on each arm's own clock. They include transport and local scheduling; provider-only recognition latency cannot be isolated from this run. Five clips from one speaker are an initial diagnostic sample, not a population accuracy estimate.

## Usage, continuity and cleanup

- The scheduled waveform contains 24.720 seconds of recorded files and 30.000 seconds of inserted silence. The legacy relay submitted **54.720 seconds**, including six bytes of final packet padding. It was not called again for the continuation.
- The first LiveKit attempt pushed **1,068 20 ms audio frames ≈ 21.360 seconds** before the harness lease expired. The continuation pushed **2,717 frames ≈ 54.340 seconds**. Total locally observed Gnani input across both approvals was **about 130.420 seconds**. The continuation stayed below its 90-second additional audio cap.
- The continuation room was connected for **62.240 seconds**, below the 90-second hard cap. Two participants imply at most **124.480 local participant-seconds** for that room, below its 180 participant-second ceiling. The browser made seven successful lease heartbeats; the largest interval was 10.005 seconds. Playback completed without an unexpected room or worker disconnect.
- The worker speech stream ran 57.146 seconds, emitted six final segments and five turns, and produced a stream termination summary. The Cloud room is absent, the API session is `ended`, local voice leases are zero, the prior legacy WebSocket and Gnani stream are closed, and no evaluation worker or backend process remains.
- A worker `RuntimeError` was logged about 0.8 ms before the normal browser departure callback at shutdown. All five turn outcomes were already delivered. The cause was a race between microphone-track end and participant-disconnected notification; a 250 ms grace for that callback is now tested offline. No provider exception or incomplete result was observed. The recorded run retains this error; no extra provider retest was made for the lifecycle fix.
- LiveKit account-metered WebRTC time, transfer, Gnani billing units and monetary cost were unavailable through the local CLI. Reported seconds are from captured local frames and room clocks, not a billing statement.

The five-clip paired smoke is accepted as initial real-speech evidence. The full frozen 30-recording evaluation, shadow action correctness on actual provider turns and broader speaker coverage remain open. N6 thresholds are unchanged for M6, and M3 has not started.
