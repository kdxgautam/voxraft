# M2 speech pipeline and event contract

M2 keeps M1's authenticated room, signed dispatch, short session cap and cleanup. `VOXRAFT_VOICE_TRANSPORT=livekit` enables rooms; `VOXRAFT_SPEECH_MODE=gnani` in both API and worker opts into recognition. The default `connection` mode preserves the M1 infrastructure preview. Legacy WebSocket voice remains independent. Neither mode lets the worker edit the canonical scene. No TTS, conversational LLM or canvas RPC is present.

```mermaid
flowchart LR
  B[Authenticated browser microphone] --> L[Project scoped LiveKit room]
  L --> W[Bound worker: microphone subscription]
  W --> G[Gnani streaming STT]
  G --> S[Final segments]
  S --> T[Bounded turn assembler]
  T -->|scoped data event| B
  B -->|authenticated completed turn| R[Read only shadow route]
  R --> A[Ephemeral activity display]
```

The API signs `sessionId`, `projectId`, room name, browser and agent identities into dispatch metadata. The worker subscribes only to the named browser participant's microphone. It requests 16 kHz mono frames through LiveKit's audio stream and sends them to the pinned Gnani plugin. Audio and credentials never enter the shadow route. The worker sends JSON on reliable LiveKit data topic `voxraft.transcript.v1`, addressed to the browser identity. The browser checks agent sender identity, session ID, project ID, event version and increasing sequence before accepting it. Project switch, logout and disconnect discard old events.

## Event contract

Every event has `version: 1`, `kind`, `sessionId`, `projectId`, and an increasing `sequence` within the session. `pipeline_ready` follows the first confirmed provider event. `pipeline_failed` carries a sanitized `errorType`. `user_speaking`, `interim`, `final_segment`, `awaiting_continuation`, `turn_dropped` and `turn` describe recognition and endpointing. A `turn` adds a UUID `turnId`, text, `segmentIds`, `startMs`, `endMs`, `recognitionMs` and completion `reason` and `speechEndObserved` when available. Times are monotonic milliseconds from the worker process and must not be subtracted from browser or Cloud timestamps.

The UI has separate connecting, worker ready, listening, user speaking, awaiting continuation, finalizing, command transcript ready, reconnecting, failed and disconnected states. Worker ready means the named agent joined. Microphone publication means the local track is live. A microphone mute event leaves Listening until unmute. Listening additionally requires a worker `pipeline_ready` event. The pinned Gnani plugin exposes no public connection-ready callback, so a silent session remains Worker ready until its first provider speech event. This is a known UX and readiness limitation, not evidence that STT is ready before speech.

## Segment versus turn

Silero VAD detects speech activity and can bound silence; it does not decide whether an instruction is complete ([LiveKit VAD guide](https://docs.livekit.io/agents/logic/turns/vad/)). Gnani's streaming plugin 1.9.5 emits final STT segments and speech start events but discards provider interim transcript text. Its end-of-speech event is synthesized at final receipt, so the worker does not treat it as an observed acoustic boundary. See the [provider investigation](m2-provider-investigation.md). The event contract accepts interim results for future providers and offline tests. A final segment is retained until the configurable quiet period passes; it is never an immediate command. Incomplete fragments such as “Move the” wait through a longer continuation window. A later segment can complete the instruction. An unresolved fragment is dropped without routing.

`VOXRAFT_ENDPOINT_MS`, `VOXRAFT_CONTINUATION_MS` and `VOXRAFT_MAX_TURN_MS` configure the turn assembler. The defaults are 900, 4000 and 30000 ms, with validated bounds. These are initial engineering values, not tuned thresholds from real speech. Semantic turn detection is available through LiveKit's turn detector pipeline, but it would change the worker architecture and may use inference; evaluate it with consented command speech before adoption ([turn detector guide](https://docs.livekit.io/agents/logic/turns/turn-detector/)). The current recommendation is final segments plus a continuation guard for the command interface, with Silero and semantic approaches left as measured alternatives.

Segment deduplication keys provider ID by stream epoch, so a provider ID may restart after reconnect. It does not compare transcript text: two intentional “Add Redis” turns retain distinct UUIDs. M2's turn ID prevents duplicate transcript presentation. M3 still needs command receipts, scene revision checks and mutation idempotency before any LiveKit transcript can edit the scene.

## Shadow route and failure boundary

`POST /api/voice/shadow` accepts `sessionId`, `projectId`, `turnId`, `text` and `sequence` from the authenticated editor. It verifies an active owned session and project, then uses the existing deterministic parser as an observational classifier. Its result is `deterministic_candidate`, `planner_candidate`, `clarification` or `rejected`, with booleans and a reason. It does not run the planner, execute actions, save the diagram or write undo history. A candidate is a routing hint, not proof of semantic correctness; known parser gaps still apply.

The worker has bounded audio and segment buffers and cancels streaming tasks on participant departure, room close, session expiry or provider failure. A sanitized failure event is sent where possible. A sanitized worker speech summary counts opened stream instances, audio frames, final segments and completed turns, with local elapsed time. It is not a provider billing record. Normal logs omit transcript text and raw audio. Provider errors may close the speech path before the browser can receive the failure event; the browser's session and worker lifecycle checks still terminate the preview.
