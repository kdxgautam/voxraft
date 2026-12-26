# LiveKit integration design (M0.2)

Research date 2026-12-17. LiveKit facts come from `lk docs` (CLI 2.19.4, docs server 1.5.0), PyPI and npm registry lookups, and the SDK sources of `livekit-agents` 1.9.4 and `livekit` 1.2.1, read by a read-only research pass. Cloud Run facts come from Google's documentation, fetched the same day. Nothing was installed in the repository. Items nobody confirmed are listed under [Spikes](#spikes-that-must-close-before-the-dependent-milestone).

## 1. Verified SDK facts

### Versions

December 18 verification supersedes the December 17 snapshot. [Agents 1.9.5 metadata](https://pypi.org/pypi/livekit-agents/1.9.5/json) pins RTC 1.2.1, requires API >=2.0.1,<3 and permits [Gnani 1.9.5](https://pypi.org/pypi/livekit-plugins-gnani/1.9.5/json). [React peers](https://registry.npmjs.org/@livekit%2fcomponents-react/2.9.26) allow React 19 and [client 2.26.3](https://www.npmjs.com/package/livekit-client/v/2.26.3), with tslib ^2.6.2. This checks metadata only. Resolve a lock and smoke-test M1 before relying on runtime details from the older source inspection.

Official references checked for this design
- [Gnani STT](https://docs.livekit.io/agents/models/stt/gnani/) and [TTS](https://docs.livekit.io/agents/models/tts/gnani/). Verify interim events and model defaults on the locked plugin in M2.
- [Tokens](https://docs.livekit.io/frontends/reference/tokens-grants/), [dispatch](https://docs.livekit.io/agents/server/agent-dispatch/), [sessions](https://docs.livekit.io/agents/logic/sessions/) and [reconnection](https://docs.livekit.io/intro/basics/connect/).
- [VAD](https://docs.livekit.io/agents/logic/turns/vad/), [turn detector](https://docs.livekit.io/agents/logic/turns/turn-detector/), [turn hook](https://docs.livekit.io/agents/logic/turns/) and [preemptive generation](https://docs.livekit.io/agents/logic/turns/tuning/).
- [RPC](https://docs.livekit.io/transport/data/rpc/), [byte streams](https://docs.livekit.io/transport/data/byte-streams/) and [worker deployment](https://docs.livekit.io/deploy/custom/deployments/).


| Package | December 17 snapshot | Constraint that matters | Source |
| --- | --- | --- | --- |
| `livekit-agents` | 1.9.4 | Python `>=3.10,<3.16`, so the production Python 3.12 works | PyPI |
| `livekit-plugins-gnani` | 1.9.4 | maintained by Gnani.ai; extra `livekit-agents[gnani]` | PyPI |
| `livekit-api` | 2.0.1 | agents 1.9.4 requires `>=2.0.1`; pin api and agents together | PyPI |
| `livekit` (rtc) | 1.3.0 on PyPI; agents 1.9.4 pins `livekit==1.2.1` | let `uv` resolve from agents | PyPI `requires_dist` |
| `livekit-client` | 2.26.3 | `registerRpcMethod` moved to `room`; the `localParticipant` form is deprecated | npm |
| `@livekit/components-react` | 2.9.26 | peers `react >=18`, `livekit-client ^2.20.1`, so React 19 is allowed; avoid the `-threads-prototype` prereleases | npm |
| Turn detector | built into agents (1.8.12 and later) | the separate `livekit-plugins-turn-detector` text detector is deprecated for removal in 2.0 | docs |

Recommended pins: agent worker `livekit-agents[gnani,silero]==1.9.5 and livekit-plugins-gnani==1.9.5`; token service `livekit-api>=2.0.1,<3` (no agents package needed in FastAPI); frontend `livekit-client@2.26.3` and `@livekit/components-react@2.9.26`.

Deprecations to avoid from day one: `AgentSession` kwargs `allow_interruptions`, `min_interruption_duration`, `turn_detection`, `preemptive_generation` and endpointing kwargs are replaced by `turn_handling=TurnHandlingOptions(...)`, with removal targeted for 2.0. The `TranscriptionReceived` events are replaced by a text-stream handler on topic `lk.transcription`.

### Gnani

A first-party plugin exists (`livekit-plugins-gnani`, docs `/agents/models/stt/gnani/` and `/tts/gnani/`). Facts that affect Voxraft:

| Fact | Consequence |
| --- | --- |
| Streaming STT at `wss://api.vachana.ai/stt/v3/stream`, 16 kHz PCM, default language `en-IN` | Same service and format as the current relay |
| Plugin default model is `prisma-v2.5`; `model="prisma-v3.0"` adds `keyterms` (up to 200), `format="codemix"` and multi-language lists | Set `prisma-v3.0` explicitly. Today's relay also uses `prisma-v3.0` with up to 40 key terms |
| `interim_results=False`, one final transcript per utterance | **The live partial transcript shown today (`partial` events) disappears.** Decision needed in M2: accept, or write a custom `stt.STT` plugin (scope unverified) |
| `manual_flush=True`; LiveKit's end-of-turn flush maps to Gnani `commit` | Use the default VAD-based turn detector with Gnani |
| Gnani emits `END_OF_SPEECH` right after the final transcript | Do not rely on `turn_detection="stt"` |
| TTS `timbre-v2.5` (default) and `timbre-v3.0`; `timbre-v2.0` is retired; docs page still shows v2.0 | Follow the package README and source; report the docs mismatch |
| Python only; credential `GNANI_API_KEY` | Fine for the worker |
| Multilingual turn detector covers 14 languages, English and Hindi among them, not Tamil or Telugu | English-first status (README) is unaffected |

Alternatives for en-IN exist (Deepgram Nova-3, AssemblyAI multilingual, Sarvam, Google, Azure, Speechmatics via plugin or Inference). Not needed unless Gnani's missing interim results blocks M2.

### Room tokens and dispatch

- A token is a JWT with `sub` (identity), a `video` grant, `metadata`, `attributes`, `exp`. Room name and identity are limited to 256 bytes; do not put PII in them. The Python default TTL is 6 hours; `exp` only affects the initial connect. Revocation (remove or update participant) is LiveKit Cloud only and takes effect for new connections for 10 minutes; use short TTLs.
- FastAPI mints tokens with `api.AccessToken(key, secret).with_identity(...).with_ttl(...).with_grants(api.VideoGrants(room_join=True, room=...)).with_room_config(api.RoomConfiguration(agents=[api.RoomAgentDispatch(agent_name=..., metadata=...)])).to_jwt()`. The docs sample passes a raw dict to `with_room_config`; the SDK expects the protobuf (`access_token.py:272`). Build the protobuf.
- **Explicit dispatch** (named agent) is the recommended mode. Token-embedded dispatch applies only when the room is created, so use **one room per voice session**.
- Job metadata is a string up to 512 KiB, readable as `ctx.job.metadata`.
- Reusing an identity forces a `DUPLICATE_IDENTITY` disconnect.
- Never trust client-supplied `room_config`: the client SDKs add `agent_name` themselves. The endpoint authenticates the user and builds the dispatch itself.

### Session lifecycle, turns and interruptions

| Topic | Verified behavior |
| --- | --- |
| Process model | Each job runs in its own process; `AgentServer` registers over an outbound WebSocket, so it needs no inbound port |
| Prewarm | `server.setup_fnc(proc)` loads models into `proc.userdata`; default idle processes `ceil(cpu_count)`; `initialize_process_timeout` 10 s |
| Shutdown | `ctx.add_shutdown_callback`; `shutdown_process_timeout` 10 s; `delete_room_on_close=True` deletes the room (default false) |
| User disconnect | The session closes only for disconnect reasons `CLIENT_INITIATED`, `ROOM_DELETED` or `USER_REJECTED` (`room_io/types.py:17-21`). Network loss does not close it. Call `ctx.shutdown()` to stop metering |
| Drain | On SIGTERM the server stops taking jobs and waits for active jobs, default `drain_timeout` 3600 s |
| VAD and endpointing | Silero bundled; default endpointing 0.5 s min and 3.0 s max, or 0.3 s and 2.5 s with the multimodal detector |
| Turn detector | `v1` runs on LiveKit Inference (default for Cloud-hosted agents); self-hosted agents default to `v1-mini` on local CPU (about 310-340 MB per loaded copy) |
| Interruption options | `enabled`, `mode` (`adaptive` or `vad`), `min_duration=0.5`, `min_words=0`, `resume_false_interruption=True`, `false_interruption_timeout=2.0`. Adaptive is the default only for Cloud-deployed or dev-mode agents |
| Preemptive generation | On by default; runs the LLM speculatively and discards the result if `on_user_turn_completed` changes context or tools (read from source; interaction with `StopResponse` not tested) |
| Tools on interruption | See [section 5](#5-interruption-versus-cancellation) |

### RPC and data transport

| Item | Verified |
| --- | --- |
| Payload and response limit | 15 KiB UTF-8 each; method name up to 64 bytes |
| Timeouts | Docs say 10 s default; JS 2.26.3 documents 15 s and clamps values under 8 s; Python takes `response_timeout` and `max_round_trip_latency` (default 7 s). Trust the code |
| Error codes | 1400 unsupported method, 1401 recipient not found, 1402 request too large, 1403/1404 server or version unsupported, 1500 application error, 1501 connect timeout, 1502 response timeout, 1503 recipient disconnected, 1504 response too large, 1505 send failed |
| Delivery | Reliable data is best effort. A disconnected receiver misses it and the server does not buffer. After a **full** reconnect, in-flight streams end and data sent during the outage is not replayed. After a **resume** (ICE restart), missed reliable messages are replayed |
| Python | `LocalParticipant.perform_rpc(*, destination_identity, method, payload, response_timeout=None, max_round_trip_latency=None) -> str`; `register_rpc_method(name, handler=None)` |
| JS | `room.registerRpcMethod(method, async (data: RpcInvocationData) => string)`; `localParticipant.performRpc({destinationIdentity, method, payload, responseTimeout?})`; `new RpcError(code, message, data?)` |
| Bidirectional | Either side can register and call methods |
| Larger data | Text and byte streams (`sendText`, `streamText`, `registerTextStreamHandler(topic, ...)`); attributes up to 64 KiB per participant |

### Deployment and cost facts

- **LiveKit Cloud agents:** `lk agent create|deploy|rollback|logs|secrets|status` exists in the installed CLI. Rolling deploys give old instances up to 1 hour to finish sessions. `rollback` is paid-plan only. The Build plan scales to zero (10 to 20 s cold start). Do not set `LIVEKIT_URL`, `LIVEKIT_API_KEY` or `LIVEKIT_API_SECRET` in the image; Cloud injects them.
- **Self-managed:** recommended 4 vCPU and 8 GB per agent server for 10 to 25 jobs, autoscale near 0.5 CPU with `load_threshold` 0.7, 10+ minute termination grace.
- **Cloud Run (Google documentation, fetched 2026-12-17):**
  - A WebSocket stream is a long-running HTTP request subject to the service request timeout (default 5 minutes, maximum 60 minutes). Session affinity is best effort.
  - A service instance with any open WebSocket is billed as instance-based; otherwise CPU is throttled outside requests.
  - `SIGTERM` is followed by `SIGKILL` after 10 seconds.
  - **Worker pools** exist for continuous background work: no load-balanced URL, no autoscaling (manual instance count), CPU always allocated, minimum one instance. They suit an outbound-only LiveKit worker, but the same 10 second `SIGTERM` window applies, far below LiveKit's 10+ minute drain advice.
- [LiveKit pricing](https://livekit.io/pricing/) checked December 18. Build includes 1,000 hosted agent minutes, 5,000 WebRTC minutes and five concurrent sessions. Ship starts at $50/month with 5,000 agent minutes and 150,000 WebRTC minutes, then $0.01 and $0.0005 per respective minute. Count WebRTC participant minutes separately, including self-hosted agents. A 3-minute session beyond both allowances with one billed browser and one hosted worker would add about $0.0315 assuming exact minutes. Excludes Gnani BYOK, LLM, data transfer and taxes. Confirm actual metering and rounding before rollout.

## 2. Integration approaches

All three keep the frontend scene as the single source of truth and keep the current pipeline available as a fallback.

### Approach A: speech transport only, frontend executes the existing pipeline (recommended first)

The worker owns audio only. Final user turns are forwarded as **text** to the frontend over RPC. The frontend feeds them into the existing `acceptTranscript` and `UtteranceQueue`, so fragment merge, dedup, correction, clarification, resolution and execution run unchanged. The worker speaks short results and questions returned by the RPC. No LLM runs in the worker on the command path.

```mermaid
flowchart LR
    subgraph Browser
        LK[livekit-client room] -->|publish mic| SFU
        LKV[LiveKitVoiceSession<br/>same callbacks as VoiceSession] --> ACC[acceptTranscript]
        ACC --> Q[UtteranceQueue]
        Q --> AC[applyCommand unchanged]
        AC --> SC[(Scene, source of truth)]
        AC --> PLAN
    end
    subgraph LiveKit
        SFU[LiveKit server]
    end
    subgraph Worker[Agent worker, Python]
        STT[Gnani STT] --- VAD[Silero VAD + turn detector]
        TTS[Gnani TTS]
        ROUTE[on_user_turn_completed<br/>raise StopResponse]
    end
    subgraph FastAPI
        TOK[POST /api/livekit/token<br/>cookie auth, quota, project ownership]
        PLAN[POST /api/plan unchanged]
    end
    SFU <--> Worker
    VAD --> ROUTE
    ROUTE -->|RPC vx.command.submit| LKV
    LKV -->|result, speech text| ROUTE
    ROUTE --> TTS
    LK -.token.-> TOK
```

### Approach B: tool-calling conversational agent owns interpretation

The worker LLM interprets every turn and calls tools: `get_scene`, `apply_actions(actions, expected_revision, command_id)`, `run_review`, and so on. This is the usual LiveKit pattern and gives the most natural conversation.

### Approach C: LiveKit transport, STT inside FastAPI, no Agents framework

Replace only the browser-to-relay WebSocket with a LiveKit room joined by a backend rtc participant; keep the relay logic. Smallest conceptual change, but it forgoes the Agents framework (VAD, turn detection, interruption, TTS pipeline) that the target architecture asks for, and moves a long-lived media workload into the web service.

### Comparison

| Criterion | A: transport + frontend execution | B: LLM tool agent | C: STT in FastAPI |
| --- | --- | --- | --- |
| Preserves deterministic command correctness (gate: no regression) | Yes by construction: same code path | Needs the resolver, correction, clarification and selection logic re-expressed as tools. Highest regression risk: that logic spans `targetResolver.ts` (278 lines), the resolution code in `scene.ts` (648 lines) and the `App.tsx` orchestration (572 lines) | Yes |
| Extra LLM call on the deterministic path | None | The tool-calling LLM is called for every turn unless a router bypasses it, so a router is needed anyway | None |
| Planner path cost | One planner call, as today | Worker LLM call plus (likely) planner call, or the worker LLM replaces the planner and its 8,300 character system prompt must be moved or duplicated | One planner call |
| Scene context transport | Not needed on the command path; scene stays in the browser | Scene must cross RPC (15 KiB limit; a 500-node scene exceeds it) or text streams | Not needed |
| Conversational capability | Add in M4 as a separate, non-command branch | Native | None |
| Interruption and TTS | LiveKit pipeline | LiveKit pipeline | Must be built |
| Idempotency and stale handling | Reuses `UtteranceQueue` dedup plus a `commandId` cache | Must be built for every tool call | Existing relay dedupe |
| Operational shape | Worker plus token endpoint | Worker plus token endpoint | Web service holds media sessions |
| Testability with LiveKit's text-mode harness | Worker routing is small and testable | Tools testable with `mock_tools` | Not applicable |
| Migration risk | Low | High | Medium (and does not deliver the target) |

### Recommendation

Adopt **Approach A for M1 to M3**, then extend it in M4 into a hybrid:

1. Final turns still go to the frontend first. The frontend answers `applied`, `noop`, `clarification`, `question`, `rejected`, `stale`, `duplicate` or `not_a_command`.
2. Only turns the frontend marks `not_a_command` (or that a worker-side gate classifies as conversational) reach a worker LLM for explanation and chat.
3. Review, layout and visual design are exposed as worker tools that **call the frontend over RPC** (`vx.proposal.request`), and the frontend runs its existing `runReview`, `runLayoutCritique` and `runVisualDesign`. This keeps the proposals bound to the scene object and keeps the browser's session cookie as the credential for `/api/review` and friends. The worker never needs a user cookie, and the backend's cookie-only auth (`require_user`) does not change.

Why not B first: it moves interpretation, ambiguity handling and correction out of the code that already passes 232 frontend tests and the 96-case dataset, which would put the "no regression in deterministic correctness" gate at risk for little gain on the command path. B's strengths (natural dialogue, tools) arrive in M4 without paying that cost.

Open risk of A: **misrouting conversational turns**. `/api/plan` has no "not a command" outcome today. A question like "what does this diagram do?" would reach the planner and could return an unrelated edit or a clarification question. M4 must add either a deterministic gate or a `not_a_command` result, and dataset v1.1 needs a `conversation` category to measure misrouting.

## 3. Component boundaries

| Component | Decision | Notes |
| --- | --- | --- |
| `scene.ts` (`execute`, schema, history, `syncCanvas`), `targetResolver.ts`, `project.ts` | **Unchanged** | Pure and tested. The constraint "do not rewrite the scene engine" holds |
| `POST /api/plan`, the local rules, validators | **Unchanged** | Add a revision-free contract; later add an overall deadline |
| `/api/review`, `/api/layout-critique`, `/api/visual-design`, `/api/generate` | **Unchanged**; called by the frontend | |
| `UtteranceQueue`, `acceptTranscript`, fragment merge | **Reused** for LiveKit transcripts | Fragment merge may become redundant once the turn detector is trusted; decide with data in M6 |
| `applyCommand` | **Adapted**: return a structured result; accept an `AbortSignal`; extract `applyActions` and `getSceneContext` | Behavior-preserving refactor, covered by new App-level tests first |
| Scene revision, idempotency cache, project and session guards | **New** in the frontend | See section 4 |
| `VoiceSession` (capture, relay socket, REST VAD) | **Kept as the fallback**; a second class `LiveKitVoiceSession` implements the same callbacks | Feature flag; the constraint "do not remove the current voice pipeline" holds |
| `voice_stream.py` relay and `/api/transcribe` | **Kept** as fallback; reuse its auth, origin, quota and lease code in the token endpoint | |
| Browser `speechSynthesis` (`speakQuestion`) | **Replaced** by worker TTS when LiveKit is active; remains in the fallback | Barge-in logic in `onAudio` is replaced by LiveKit interruption |
| Token endpoint `POST /api/livekit/token` | **New** | Cookie auth, Origin check, quota, project ownership, lease |
| Agent worker | **New**, separate process and image | Not part of the web image; owns STT, VAD, turns, TTS, routing |
| `eval_baseline.py`, dataset, browser harness | **Reused** for M2 to M6 gates | |

## 4. Contracts

### 4.1 Token endpoint and identity binding

`POST /api/livekit/token`, body `{projectId}`. The handler:

1. Authenticates with the existing cookie (`require_user`) and applies the existing `Origin` check for writes.
2. Calls `project_row(projectId, user.id)` so a user can only open a room for a project they own. A shared (read-only) viewer never gets a token.
3. Applies the existing voice quotas (`voice-day`, `voice-start`, global) and `reserve_voice` lease. It holds the lease for the session lifetime and releases it on room close or at expiry.
4. Generates `sessionId = uuid4()`. Room name `vx-{sessionId}` (one room per session; opaque). Identity `u-{userId}-{sessionId8}` (unique per tab, avoiding `DUPLICATE_IDENTITY`).
5. Builds `RoomAgentDispatch(agent_name="voxraft-voice", metadata=json({v:1, sessionId, userId, projectId}))`. Token TTL 10 minutes or less, grants `room_join`, `can_publish` for audio only, `can_publish_data` for RPC.
6. Returns `{serverUrl, participantToken, sessionId}`. Secrets (`LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`) live in Secret Manager and are never sent to the browser.

The worker verifies on job start that the linked participant's identity equals the one derived from the job metadata (`RoomOptions.participant_identity`), and ends the session otherwise. The frontend verifies `sessionId`, assigned agent caller identity and `projectId` on every RPC and answers `wrong_project` instead of acting. Closing the room on project switch or unmount is the existing unmount cleanup extended to `room.disconnect()`.

### 4.2 `vx.command.submit` (agent to frontend)

Request (UTF-8 JSON, well under 15 KiB):

```json
{"v":1,"commandId":"uuid","sessionId":"uuid","projectId":"…",
 "utterance":{"segmentId":"turn-id","text":"Move the database below the auth service"},
 "timings":{"sttFinalMs":420,"turnDetectMs":310}}
```

Response (domain results are normal responses, not `RpcError`s; `RpcError` is reserved for protocol faults):

```json
{"v":1,"commandId":"uuid","status":"applied","replayed":false,
 "revision":42,"sceneChanged":true,
 "speech":"Moved Database below Auth Service",
 "clarification":null,
 "timings":{"queueMs":3,"planMs":1110,"sceneMs":2,"viewMs":30}}
```

| `status` | Meaning | Worker action |
| --- | --- | --- |
| `applied` | Scene committed | Optional short confirmation (default: none for simple edits) |
| `noop` | Nothing changed (for example "undo" with nothing to undo) | Speak `speech` |
| `clarification` | `{reference, candidates:[{id,label}]}` | Speak the question; the next turn is the answer and goes through the same RPC |
| `question` | Planner needs a detail | Same |
| `rejected` | Valid text, unsupported or invalid | Speak `speech` |
| `stale` | Scene changed during planning | Terminal receipt. Ask the user to restate against the new scene |
| `duplicate` | Same `commandId` or segment already handled | Do nothing; `replayed:true` carries the original result |
| `not_a_command` | Conversational turn | M4: route to the conversational LLM |
| `error` | `{code, message}`, for example `planner_timeout`, `wrong_project`, `session_ended` | Speak a generic failure; do not retry non-idempotent errors |

Timeout budget: the worker calls with `response_timeout=25 s`. The frontend aborts planning at 20 s and answers `error: planner_timeout`. Today's backend has no overall deadline (two 25 s attempts). M2 adds one.

### 4.3 Retrieving frontend scene state

- **Command path (Approach A):** the worker needs no scene. The browser already sends the full scene to `/api/plan`.
- **Conversational and tool path (M4):** `vx.scene.summary` returns `{revision, diagramType, nodeCount, edgeCount, nodes:[{id,label}], edges:[{from,to}], selection}` capped below 12 KiB with `truncated:true` when exceeded. Larger or full context travels over a text stream on topic `vx.scene`. The 15 KiB RPC limit rules out sending the whole scene by RPC (the backend accepts up to 500 nodes and 1,000 edges).

### 4.4 Stale scene versions

The frontend adds a monotonic `sceneRevision` integer, incremented at every assignment to `sceneRef.current` (about 12 sites; implemented as one `commitScene(next, reason)` helper). Rules:

- Tool-supplied actions (`vx.actions.apply`, M4) must carry `expectedRevision`. A mismatch returns `status:'stale'` with the current revision and summary, and **no mutation**.
- The utterance path keeps today's check (scene identity before and after planning) and now reports it as `stale` instead of throwing. A new confirmed turn is required before replanning.
- Proposals (review, layout, design) keep their identity check unchanged; the worker never applies a proposal itself. "Apply design" is a spoken command handled by `proposalCommand`.

### 4.5 Duplicate tool calls and retries

- The worker creates `commandId` once per final user turn and reuses it on every RPC retry.
- Before enqueue, verify the SDK caller identity against the assigned visible agent and its current job epoch, the authenticated editor instance, project and session. Grant subscribe, microphone publication and data only. Revoke on logout or project change and invalidate the epoch before async cleanup. Bind streamed context to the same sender, revision, size limit and digest.
- Reserve each (session, editor epoch, commandId) synchronously with a payload hash and increasing sequence. Reject a changed payload. Concurrent retries await the same promise. Check the epoch and revision again immediately before commit. Record the result in the same synchronous turn as the mutation. Acknowledgement covers in-memory application only. Track account persistence separately.
- The frontend keeps a bounded map `commandId → result` (256 entries per editor instance). A repeat returns the stored result with `replayed:true` and does not execute. This also covers `ADD_NODE` without an ID and any action that is not naturally idempotent (verified in `m0Reliability.test.ts`: replayed `ADD_NODE` without an ID creates a second block).
- An evicted sequence at or below the high-water mark returns unknown, never re-executes. After reload or worker loss retire the session and reconcile the saved scene before accepting new turns. Never blindly resend an unacknowledged edit into a fresh session. A clarification answer has its own command ID and parent ID.
- Retry policy: only for RPC errors 1501, 1502, 1503, 1505, at most 2 retries, with the same `commandId`. After a **full** reconnect the in-flight RPC is lost and the frontend may already have applied it, so the retry relies on the cache.
- Transcript dedupe: the worker dedupes by turn ID, and the frontend queue still dedupes by `segmentId`. The mutating tool in M4 uses `on_duplicate="reject"` with `duplicate_scope="name_and_args"`.
- A typed command and an RPC command must share one mutex so they cannot interleave (finding RC-03).

### 4.6 Deterministic fast path without an extra LLM call

1. Override `Agent.on_user_turn_completed(turn_ctx, new_message)`.
2. Call `vx.command.submit` and await the result.
3. Speak `speech` if the status needs it (`session.say`, interruptible), then `raise StopResponse()` so no LLM generation starts.
4. Disable preemptive generation on this agent. By default it starts a speculative LLM request for each turn and discards it if the turn hook changes context. Whether `StopResponse` discards it before billing was not tested, so M2 measures LLM request counts per turn and must show **zero** on the command path.

There is no LLM, router model or tool call between the transcript and the existing `/api/plan`. The command's existing path decides rules versus planner, as it does today.

## 5. Interruption versus cancellation

Spoken output and scene mutation have different commit semantics. The design makes them separate state machines.

```mermaid
stateDiagram-v2
    direction LR
    state "Command lifecycle (frontend)" as C {
        [*] --> Queued
        Queued --> Planning: dequeued
        Planning --> Committed: commitPlanned, no abort check can follow
        Planning --> CancelledBeforeCommit: explicit cancel, session end, or planner timeout
        Committed --> [*]: reversible only by a new UNDO command
        CancelledBeforeCommit --> [*]: scene unchanged
    }
    state "Speech lifecycle (worker)" as S {
        [*] --> Speaking
        Speaking --> Interrupted: barge-in (SpeechHandle.interrupt)
        Speaking --> Finished
        Interrupted --> [*]: history truncated to what was heard
    }
```

Rules:

1. **Barge-in cancels speech only.** It never aborts a command. Today `queue.stop()` aborts the running command (`voiceLogic.ts:24`), which is correct for ending a session but must not be wired to a user starting to talk.
2. The RPC returns only after the frontend has committed, and losing the reply cannot undo that browser commit. Speech completion is not a commit condition.
3. In the M4 tool path, the mutating tool calls `RunContext.disallow_interruptions()` first (it raises if the speech is already interrupted), then awaits the RPC. Confirmation text is spoken separately with `session.say`, which stays interruptible.
4. LiveKit's documented and actual behavior for tools on interruption differ. The docs say a tool keeps running to completion. The 1.9.4 source cancels the reply task and awaits the tool tasks shielded, then commits results with `reply_required=False` (`agent_activity.py:4921-4950`, `generation.py:1149-1163`). A 5 second `INTERRUPTION_TIMEOUT` then cancels the speech's own tasks (`speech_handle.py:16`). Behavior for tools longer than 5 seconds was **not tested**. The planner path can take about 1.1 to 1.8 seconds typically, so the risk is small, but M5 includes an explicit test.
5. A session end (`CLIENT_INITIATED`, project switch, unmount) may cancel a command **before** commit. After commit the scene stays, and the user reverses it with "undo".
6. Spoken clarification questions are interruptible. The answer is a new turn that carries the same `commandId` lineage through the frontend's stored `Clarification`.

## 6. Session lifecycle and reconnection

- **Start:** token request, room join, worker dispatched with job metadata, worker validates identity, `vx.session.hello` exchange confirms `projectId`. The frontend shows "Connecting" until the first hello succeeds.
- **Resume (ICE restart):** pause writes until the binding and command receipts reconcile, even if reliable messages replay.
- **Full reconnect:** the SDK behaves as leave and rejoin. The frontend listens for `Reconnected`, re-sends `vx.session.hello`, and clears any worker-side cached summary. The worker re-links the same identity only after verifying the active session epoch and lease. RPCs in flight fail with 1503 or 1505 and are retried with the same `commandId`.
- **Worker crash:** the room persists; dispatch is not repeated for an existing room. The frontend detects the missing agent participant, requests a new token (new room) and, after repeated failure, switches to the existing relay path.
- **Maximum duration:** the worker ends the session at the current policy limit (180 seconds today) with `ctx.shutdown()`; no maximum job duration is documented by LiveKit.
- **Close:** unmount and project switch call `room.disconnect()`; the worker's shutdown callback releases state; the room is deleted on close (`delete_room_on_close=True`) to stop metering.

## 7. Hosting recommendation (to be confirmed in M1 and M7)

| Option | For | Against |
| --- | --- | --- |
| LiveKit Cloud-hosted agent (`lk agent deploy`) | No infrastructure; 1 hour rolling-deploy drain; full turn detector and adaptive interruption included | New credential holder (the Gnani key lives in LiveKit's secrets); `rollback` needs a paid plan; Build plan cold start 10 to 20 s |
| Cloud Run worker pool | Stays in GCP; always-on CPU; no HTTP endpoint needed | 10 second SIGTERM window; manual scaling; self-hosted default turn detector `v1-mini` costs about 310-340 MB per process |
| Cloud Run service | Matches today's deployment | CPU throttled between requests; instance billed as long as a socket is open; unsuitable for a worker without requests |
| GKE | Long termination grace period | Most operational work for a project with one deployment target today |

Start with LiveKit Cloud-hosted for M1 to M6 because it removes the drain problem. Record the credential and data-processing consequence (audio now transits LiveKit) as an explicit decision in M1. Decide the production host in M7 with measured per-session CPU and memory.

## Spikes that must close before the dependent milestone

| # | Question | Needed by |
| --- | --- | --- |
| S1 | Does `AgentSession` run without an `llm` when all replies are `session.say`? Does `StopResponse` suppress the speculative LLM request, and how many LLM requests does a command turn cost? | M2 |
| S2 | Round-trip time from India to the nearest LiveKit Cloud region; effect on `recognition` | M1 |
| S3 | Does a custom `stt.STT` plugin or a Gnani option give interim transcripts, or is losing live captions acceptable? | M2 |
| S4 | React 19 StrictMode behavior of `@livekit/components-react` 2.9.26; connect and disconnect leaks on double mount | M1 |
| S5 | Room `departure_timeout` default and any maximum session duration | M1 |
| S6 | Webhook verification in `livekit-api` for releasing the voice lease on room close (API name not verified) | M1 |
| S7 | Tool longer than 5 s plus barge-in | M5 |
| S8 | Gnani STT and TTS pricing, rate limits and concurrent-stream cap | M1 |
| S9 | Whether the `with_room_config` dict path from the docs sample works | M1 (build the protobuf instead) |
| S10 | Language and quality of the turn detector for Indian-accented English with Gnani | M6 |
