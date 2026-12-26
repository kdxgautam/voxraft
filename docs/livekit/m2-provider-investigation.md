# M2 Gnani streaming observations and budget preflight

Research date: 19 December 2026. This is a source and pricing review. No provider request or LiveKit room was created.

## Interim transcripts and readiness

The installed `livekit-plugins-gnani==1.9.5` implementation discards WebSocket `transcript` messages when `is_final` is false (`voice_agent/.venv/.../livekit/plugins/gnani/stt.py`, lines 1078–1081). It emits `FINAL_TRANSCRIPT` for nonempty final text and uses the provider's `segment_id` as `request_id`. The same handler notes that the current Gnani API does not send an end-of-speech message; it closes an utterance on the final transcript. Speech start messages are supported. Therefore the current worker cannot deliver provider interim text through this plugin, and an `END_OF_SPEECH` event may share the final transcript boundary rather than independently measure speech end. Treat speech-end latency from this path as unmeasured unless a separate synchronized VAD or annotated boundary is available.

The plugin receives a `connected` WebSocket handshake internally (lines 869–880) before starting its send and receive tasks, but it does not expose a public connection-ready callback. Accessing its private `_ws` field would depend on implementation internals. The worker currently waits for the first provider speech event before asserting `pipeline_ready`; a silent room remains Worker ready. The [current LiveKit Gnani guide](https://docs.livekit.io/agents/models/stt/gnani/) confirms Python streaming and the 16 kHz default but does not promise interim text or a public ready signal. Verify actual first-event behavior during the approved smoke before changing the provider or readiness contract.

## Pricing and allowance

[Gnani's Prisma page](https://www.gnani.ai/resources/prisma-v3) states uniform REST, streaming and batch pricing per hour of audio transcribed, but gives no public unit rate. The Gnani account's remaining credits or negotiated rate must be checked in its dashboard. [LiveKit's public pricing](https://livekit.com/pricing/) lists WebRTC minutes by plan; the local `lk` CLI exposes configured projects but not the `voiceai` plan or remaining allowance. [LiveKit's metering announcement](https://livekit.com/blog/introducing-per-second-metering-for-livekit) says connection usage is charged per second with a ten-second minimum increment. Actual billing must be read from the project dashboard after an approved run.

## Proposed five-recording cap

Use five WAVs of at most ten seconds **each including room tone**. Keep a five-second silent gap between clips so the continuation guard can resolve, and include every gap and startup/tail frame in the submitted-audio count. Run one legacy stream and one LiveKit room, each with a hard 90-second deadline. This bounds submitted Gnani audio to 180 seconds across both arms if frames are sent continuously. The LiveKit arm has at most two participants for 90 seconds, or three unrounded participant-minutes, plus transfer. Record actual PCM frame count and stream start/end for each arm. Stop and clean up on any cap or boundary failure; do not silently rerun. This plan needs consented recordings, account-specific Gnani rate/credits, LiveKit allowance information, and explicit approval before either external arm starts.
