# M3 RPC execution and scene ownership

Status: offline implementation complete on 20 December 2026. Two separately approved Cloud/Gnani rooms ran; five-turn transport coverage succeeded in the second, while semantic acceptance remains open. See [the smoke report](m3-cloud-smoke.md). The API and worker default to `VOXRAFT_LIVEKIT_MUTATIONS=0`; the legacy voice path and LiveKit shadow path remain available. No TTS or conversational LLM was added.

## Data path

```mermaid
sequenceDiagram
  participant W as Signed LiveKit worker
  participant R as Browser LiveKit room
  participant G as CommandGateway
  participant A as App canonical scene
  participant P as Project save queue
  W->>R: vx.scene.snapshot.v1 (completed turn)
  R->>A: Flush pending canvas; read revision and selection
  A-->>W: sceneRevision, contextEpoch, selection
  W->>R: vx.command.submit.v1 (same command ID)
  R->>G: Validate caller, session, project and schema
  G->>A: Plan, resolve and validate
  A->>A: Check revision and context at commit
  A-->>G: Committed revision
  G-->>W: Execution receipt
  A->>P: Persist project envelope
```

The worker subscribes only to the bound microphone, assembles turns, and calls the browser. It never receives the full scene or writes project storage. The browser remains the only owner of the canonical scene. The two RPC method names are below LiveKit's 64-byte limit. JSON messages are bounded to 8,192 UTF-8 bytes at the browser, below LiveKit's 15 KiB request and response limit. The pinned JavaScript SDK supports `room.registerRpcMethod`; the pinned Python RTC SDK supports `local_participant.perform_rpc(destination_identity=..., method=..., payload=...)`. See [LiveKit RPC documentation](https://docs.livekit.io/transport/data/rpc/).

## Opt-in and authorization

Enable mutations only by setting `VOXRAFT_LIVEKIT_MUTATIONS=1` on both API and worker while `VOXRAFT_VOICE_TRANSPORT=livekit` and `VOXRAFT_SPEECH_MODE=gnani`. Startup rejects invalid flag values or incompatible modes. The API exposes `mutationEnabled` in `/api/voice/config`, scopes browser `canPublishData` to the opt-in, and signs the flag into worker dispatch metadata. The browser session ticket carries the same flag. Default is `0`.

Every browser RPC validates the LiveKit caller identity against the ticket's agent identity, the ticket's browser identity and room binding, an active authorized API lease, current project, session ID, protocol version, strict JSON schema, size, and request/response correlation. The worker validates the signed dispatch flag and bound identities. Disconnection or session expiration closes the RPC surface and cancels pending gateway work before commit. The browser checks the API lease for **each** RPC, including retries.

## Version 1 contract

`vx.scene.snapshot.v1` request: `{version:1, commandId:"voice:<turn UUID>", source:"livekit", turnId, sessionId, projectId, sequence, transcript}`. The response echoes command, turn, session, project and sequence and adds `sceneRevision`, `contextEpoch`, and `{nodeId,nodeIds,edgeId}` selection. `vx.command.submit.v1` repeats the base request and includes those three snapshot fields as `expectedRevision`, `contextEpoch`, and `selection`. The worker retries a failed submit once with **identical bytes**, never with a fresh command ID or snapshot.

The submit response echoes the binding fields and reports `outcome`, `committedRevision`, `persistence`, `replayed`, optional reason, and local `queueMs`, `executionMs`, `totalMs`. Outcomes: `applied`, `no_change`, `clarification_required`, `stale_revision`, `rejected`, `failed`, `cancelled`, `outcome_unknown`. Persistence: `pending`, `saved`, `failed`, `not_required`. A scene commit and project save are separate events; a receipt can say `applied` with persistence `pending`.

## Revision and command gateway

The top-level project envelope stores a nonnegative, monotonic `sceneRevision`; legacy projects load at zero. `App.commitScene` increments it on canonical changes from typed or voice commands, manual Excalidraw synchronization, undo/redo, applied proposals, clear, notes, containers, purpose and generation. Undo restores content but does not decrement the counter. Selection has a separate `contextEpoch` because a selection change can alter a command's meaning without editing the scene. Pending canvas edits are flushed before a snapshot and immediately before a planned commit. The gateway checks revision and context before execution and synchronously inside the commit callback. Manual canvas edits remain outside the queue and make an in-flight plan stale.

Typed, legacy voice and LiveKit voice submit through one FIFO `CommandGateway`. The existing `/api/plan` deterministic path, planner, resolver, clarification flow and scene engine remain in place. A command ID and its complete payload form the replay identity. In-flight same-payload retries share the promise; completed retries receive a cached receipt; a changed payload under the same ID is rejected. For LiveKit RPC commands, a browser `localStorage` tombstone is written **before** execution. Typed and legacy commands use in-tab receipts with fresh random IDs and do not consume the durable journal. After reload, a matching tombstone without a recoverable receipt returns `outcome_unknown` and requires reconciliation. This prevents an automatic repeat of an uncertain mutation. Receipt cache is limited to 256 entries and five minutes; tombstones to 256 entries and 24 hours. Journal storage failure blocks new LiveKit mutation commands. These controls do not guarantee durable exactly-once execution across crashes, storage clearing or tombstone expiry, because scene, server save and receipt do not commit in one transaction.

Voice commands containing delete, remove, clear, wipe, disconnect or unlink are rejected with a typed-confirmation instruction while technical entity recall is low. Explicit undo is allowed. Ambiguous references continue through the resolver's clarification flow. Negated edits are rejected before any planner call, edge deletion grammar produces `DELETE_EDGE`, and unsupported “make me …” or vague “make the diagram look nicer” no longer creates a node. The latter phrase routes to visual design in the browser. The worker does not use unavailable STT confidence.

## Controlled integration smoke

Use a newly created, disposable, owner-only project; never an existing user diagram. Capture its project ID before starting. Keep the API and worker in Gnani mode with mutations enabled for this single test, then restore the flag to `0`. Use one browser session and one worker, no TTS, and deterministic commands where possible:

1. Create two named nodes and connect them; confirm one node/edge per command and increasing revisions.
2. Move one node; verify target and placement. Ask an ambiguous reference question, then give the precise answer.
3. Correct one prior command only with a separately approved planner call, or use an offline mock if no LLM approval is given.
4. Undo one edit; verify the restored content and a higher revision.
5. Resend an identical `vx.command.submit.v1` payload to verify `replayed:true` and no duplicate element. Send the same ID with a changed payload and a stale revision to verify rejection.
6. Disconnect; verify API lease ended, worker stream terminated, room absent, mic stopped, and no further RPC commit. Record exact room seconds, submitted audio including silence, participant seconds, RPC outcomes, timings, provider usage and errors.

Each approved run used one room and stayed within 90 connected seconds, 180 participant-seconds, and 90 submitted audio seconds. The first had incomplete turn attribution; the second captured all five turns but failed its final harness check and semantic action gate. See [the measured report](m3-cloud-smoke.md). A further room requires fresh approval.

## Limits and follow-up

The second run captured five distinct speech turns and RPC receipts, replay/conflict handling, room cleanup and persistence. Only two actions matched intent, with Redis recall 0/2. Full semantic acceptance, the 30-recording provider evaluation, broader speakers, microphone-track shutdown race verification and technical entity improvement remain open. N6 thresholds remain unchanged for M6. Do not start M4 automatically.
