# M2 first real-speech provider smoke: incomplete pair

Date: 19 December 2026. The approved five recording waveform was sent once through the legacy Gnani relay and once through a `voiceai` LiveKit room, without STT provider changes, TTS or LLM. This is diagnostic evidence, not an accepted paired comparison. The local session lease expired during playback because the evaluation browser did not renew its heartbeat. The worker received the first clip and 21.36 seconds of audio frames, then left before clips 2–5. The browser continued playing the WAV into the disconnected room. The scorer now rejects this run for incomplete worker audio coverage.

## Verified input

The five human-verified files total 24.720 seconds. One identical paired WAV added 30 seconds of lead, gap and tail silence, for 54.720 scheduled seconds per arm. The file and manifest SHA-256 hashes matched. The legacy relay sent 1,710 frames of 1,024 bytes, including six bytes of final packet padding. `rec-0008` received 0.400 seconds of copied same-take room tone and `rec-0010` received 4.761 dB linear PCM gain before both arms; originals and provenance remain in private local corpus storage.

## Diagnostic observations

| Recording | Legacy WER | Legacy technical entities | Legacy end to last final | LiveKit observation |
| --- | ---: | ---: | ---: | --- |
| `rec-0002` | 3/7 (42.9%) | 1/2 | 954 ms | WER 3/7; entities 1/2; one structurally complete turn; no premature or duplicate turn; speech end to final 1,137 ms; final to turn 931 ms |
| `rec-0006` | 4/12 (33.3%) | 4/6 | 1,672 ms | Not observed after lease expiry |
| `rec-0010` | 0/7 (0%) | 2/2 | 1,725 ms | Not observed after lease expiry |
| `rec-0008` | 1/2 (50%) | 0/1 | 1,572 ms | Not observed after lease expiry |
| `rec-0025` | 2/2 (100%) | 0/1 | 1,644 ms | Not observed after lease expiry |

Legacy total WER was 10/30 (33.3%) and technical entity recall was 7/12 (58.3%). The relay emitted two final segments for `rec-0010`, including one 1,562 ms before the annotated speech end during its intentional pause. The legacy relay has no completed-turn event, so its structural turn completion, duplicate-turn and final-to-turn latency are unavailable. LiveKit did not observe clips 2–5; assigning them 100% WER would falsely attribute the lease failure to Gnani. Recognition latency above means annotated speech end to receipt of the last final segment on each arm's local clock. It includes transport. No provider-only latency timestamp was available.

## Usage and lifecycle

- Legacy Gnani input: **54.720 seconds**, confirmed by the backend stream-closure event and 1,710 sent frames.
- LiveKit worker input: **1,068 20 ms frames, about 21.360 seconds** pushed to the Gnani plugin. Combined locally submitted audio: **about 76.080 seconds**.
- Browser room connection to final cleanup call: **68.636 seconds**. The worker logged connection to participant departure over **24.124 seconds** and a speech-stream lifetime of **23.916 seconds**. The browser interval overstates active connection because its original harness did not detect early disconnect. At two participants, **137.272 participant-seconds** is a conservative local upper bound for this run. Account-metered WebRTC time, transfer and monetary cost were not available from the local CLI.
- Room deletion, ended API session, zero local lease, legacy WebSocket closure, legacy provider stream closure, worker speech summary and worker cleanup were all observed. No provider exception was logged. The lifecycle error was the missing browser heartbeat.

## Correction and next gate

The browser harness now polls the authenticated session status every ten seconds, fails if the room or worker disconnects during playback, and retains the 90-second room stop. The transport and scorer reject incomplete worker frame coverage. A LiveKit-only continuation can reuse the legacy arm only when its saved paired WAV hash and frame counts match the current verified waveform. Endpointing parameters remain unchanged. Another provider call requires a new approval; the full 30 recording evaluation and M3 remain paused.
