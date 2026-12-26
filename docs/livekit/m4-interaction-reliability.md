# Voxraft M4 — Voice Interaction, Recovery and Reliability

20 December 2026. M4 completes the offline reliability, interaction, recovery, endpointing, and startup-instrumentation scope for Voxraft as a **fast, deterministic, voice-controlled Excalidraw editor**.

> [!IMPORTANT]
> **Revised non-conversational scope:** Voxraft is **not** a conversational chatbot. M4 adds **no conversational LLM, no conversational memory, no general-purpose agent orchestration, and no TTS**. The browser remains the canonical scene owner, deterministic fast-path routing remains intact, the existing command planner and specialist agents are preserved, RPC authorization/revision/idempotency guarantees are preserved, and the legacy voice transport remains available as a fallback.

---

## 1. Architectural Overview

```mermaid
flowchart LR
    Mic["Browser Mic"] -->|"LiveKit WebRTC"| Worker["voice_agent/worker.py<br/>Gnani Prisma v3.0 (Config C)<br/>adaptive endpointing"]
    Worker -->|"bounded serial queue (max 8)<br/>vx.scene.snapshot.v1 / vx.command.submit.v1"| Session["src/livekitSession.ts<br/>startup timing + 15s watchdog<br/>visibility lease renewal"]
    Session -->|"FIFO maxQueueDepth=8"| GW["src/commandGateway.ts<br/>revision + idempotency + tombstones"]
    GW --> Clarify["src/clarification.ts<br/>TTL 60s + rev/project/candidate check"]
    Clarify -->|"zero-LLM resolution"| Scene["src/App.tsx<br/>Canonical Excalidraw scene<br/>receipt-grounded status bar"]
    GW -->|"if needed"| Planner["Existing /api/plan<br/>deterministic parser + planner"]
    Legacy["Legacy voice relay"] -.fallback.-> Scene
```

Key architectural decisions carried forward in M4:
- **STT default:** Gnani Prisma v3.0 with `VOXRAFT_STT_ADAPTATION=keyterms_topic` (Config C) and the neutral `DIAGRAM_STT_TOPIC` from M3.2.
- **No TTS in LiveKit mode:** `speakQuestion` is gated behind `if (!livekit)` in [src/App.tsx](../../src/App.tsx).
- **No planner invocation for clarification answers:** answering a pending clarification (`node`, `confirm_label`, `confirm_reference`) resolves directly against the bound candidate IDs/labels and re-enters the deterministic pipeline without invoking a new planner.
- **Legacy transport retained:** the existing WebSocket relay and REST fallback remain intact and untouched.

---

## 2. M4.2 — Voice-Based Clarification State Machine

Implemented in [src/clarification.ts](../../src/clarification.ts) and wired into [src/App.tsx](../../src/App.tsx).

### Explicit `PendingClarification` state
Every clarification carries `ClarificationMeta`:
- `id` (`clarify:<uuid>`)
- `originatingCommandId`
- `projectId`
- `sessionId` (optional; cleared on disconnect/project switch)
- `sceneRevision` (bound at prompt time)
- `createdAt` and `expiresAt` (`CLARIFICATION_TTL_MS = 60_000` ms, with auto-expiry timer in `App.tsx`)
- `candidateIds`
- `question`, `command`, and optional `revision`

Supported variants:
- `node` (ambiguous target reference, holds `actions`, `reference`, `mode`)
- `question` (missing detail from planner, tracks `turns`)
- `confirm_label` (uncertain new/renamed label, holds `proposedLabel`, `suggestedLabels`, `mode`, `previousLabel`)
- `confirm_reference` (phonetically uncertain existing element, holds `heardReference`, `candidateLabels`)

### Resolution and invalidation flow
1. **Cancellation (`isCancelUtterance`):** phrases such as `"cancel"`, `"never mind"`, `"skip"`, `"forget it"`, or `"stop"` clear the pending clarification immediately.
2. **Revalidation (`validatePendingClarification`):** checks, in order:
   - `project_mismatch` (`pending.projectId !== context.projectId`)
   - `expired` (`now > pending.expiresAt`)
   - `scene_changed` (`context.sceneRevision !== pending.sceneRevision`)
   - `candidates_stale` (any candidate node was deleted, or renamed for `confirm_reference`)
3. **Replacement vs. answer (`isReplacementCommand`):**
   - If the user issues a fresh complete command (e.g., `"Add a Redis cache"`, `"Delete Frontend"`, `"Undo"`), the pending clarification is cleared and the new command executes normally—including after expiration or invalidation.
   - Short confirmations (`"yes"`, `"confirm"`, `"ok"`), `"keep ..."` phrases, ordinals (`"first one"`, `"second one"`), pronouns (`"this"`, `"that"`, `"it"`), and exact candidate/suggested labels are **never** treated as replacements, ensuring zero-LLM resolution.
   - Fixed during M4 verification: `App.tsx` saves `previousPending` before calling `setClarification(null)` so `isReplacementCommand(previousPending, value)` never dereferences a cleared `clarificationRef.current`.
4. **Zero-LLM execution & isolation:** resolving `confirm_label` or `confirm_reference` calls `applyCommand(resolved.command, signal, confirmedIntent, { source, bypassSafety: true })` under the active project and idempotent `CommandGateway`.

---

## 3. M4.3 — Consecutive Command Handling

Continuous voice interaction works without restarting the microphone session after each command:
- **Worker bounded serial queue ([voice_agent/worker.py](../../voice_agent/worker.py)):** `rpc_queue: asyncio.Queue[tuple[dict, bool]] = asyncio.Queue(maxsize=8)` drained serially by `rpc_consumer()`. Each turn snapshots the latest scene revision immediately before submit RPC.
- **Gateway bounded FIFO ([src/commandGateway.ts](../../src/commandGateway.ts)):** `maxQueueDepth` defaults to `8`. When active + queued commands hit the cap, the gateway returns a structured `rejected` receipt with `reason: 'queue_busy'` rather than growing unboundedly.
- **State listener (`onStateChange` & `getQueueDepth()`):** publishes `{ active, queued }` to `App.tsx` so the editor status bar shows `"Processing command"` / `"Processing command (N queued)"`.
- **Handled scenarios:** consecutive simple commands, compound instructions, intentional repetition, corrections, undo/redo, commands received during in-flight planning, manual canvas edits mid-flight (revision guard discards stale plans), and clarification followed immediately by a new command.

---

## 4. M4.4 — Session Recovery Guarantees

| Failure / Lifecycle Mode | Guarantee | Primary Implementation |
| --- | --- | --- |
| Network disconnection | Room teardown invokes `finish()`, cancels session-scoped pending commands via `cancelBySession(sessionId)`, clears pending clarification, and stops RPC submission. | [src/livekitSession.ts](../../src/livekitSession.ts), [src/App.tsx](../../src/App.tsx) |
| LiveKit reconnection | Emits `reconnecting` UX state; after `Reconnected`, starts a **15 s `pipelineWatchdog`** that terminates cleanly if no worker readiness/event resumes. | [src/livekitSession.ts](../../src/livekitSession.ts) |
| Gnani stream failure | Worker performs bounded stream restart (`VOXRAFT_MAX_STT_RESTARTS=1`, clamped `0..2`), publishes `pipeline_reconnecting` (`attempt`), and calls `assembler.reset_stream()` so segment IDs restart cleanly without losing buffered turn text. | [voice_agent/worker.py](../../voice_agent/worker.py), [voice_agent/turn_detection.py](../../voice_agent/turn_detection.py) |
| Worker termination | `cancelBySession(sessionId)` cancels only that terminated session's in-flight commands; healthy sessions/typed edits are unaffected. | [src/commandGateway.ts](../../src/commandGateway.ts) |
| Microphone interruption | Disconnection/track loss stops active speech consumption cleanly without leaving phantom listeners; users can reconnect or fall back to legacy voice. | [src/livekitSession.ts](../../src/livekitSession.ts), [voice_agent/worker.py](../../voice_agent/worker.py) |
| Expired session leases | `visibilitychange` triggers immediate lease renewal when returning to the tab (listener cleaned up in `finish()`); expired sessions fail closed. | [src/livekitSession.ts](../../src/livekitSession.ts), [backend/livekit_sessions.py](../../backend/livekit_sessions.py) |
| Delayed or lost RPC acks | Idempotent receipt cache keyed by `(commandId, fingerprint)` replays the original receipt (`replayed: true`), detects mismatched payloads (`command_id_conflict`), and never executes a duplicate mutation. | [src/commandGateway.ts](../../src/commandGateway.ts) |
| Project switching | `isRequestActive` rejects stale project requests; switching/disconnecting calls `cancelBySession` and clears pending clarification bound to the old `projectId`. | [src/commandGateway.ts](../../src/commandGateway.ts), [src/clarification.ts](../../src/clarification.ts), [src/App.tsx](../../src/App.tsx) |
| Browser closure and reload | LiveKit command journal persists command fingerprints in `localStorage`. On reload, uncertain prior commands return `outcome_unknown` and are **never automatically replayed**. | [src/commandGateway.ts](../../src/commandGateway.ts) |

Delayed events from terminated sessions are rejected by session/project guards and never modify a diagram. The legacy voice transport remains available as a fallback.

---

## 5. M4.5 — Endpointing Strategy

Implemented in [voice_agent/turn_detection.py](../../voice_agent/turn_detection.py) and configured via `VOXRAFT_ENDPOINT_STRATEGY` in [voice_agent/worker.py](../../voice_agent/worker.py) (default: `"adaptive"`).

- **Strategies:** `fixed`, `short`, `adaptive` (default), `vad_adaptive`.
- **Zero-LLM completeness classifier:** `is_complete_command(text)` and `is_incomplete_fragment(text)`:
  - Strips trailing punctuation (`[.,!?;:]+$`) before matching incomplete fragments (fixes `"Move the."` and `"No."`).
  - Uses `_COMPLETE_PATTERNS` for concise single-clause commands (`undo`/`redo`, short `add`/`create`, `connect`, `move`/`put`, color/shape, `rename`, `no, use ... instead`, whole-diagram actions, confirmations) and 1–2 word clarification answers (`"Frontend"`, `"keep raisins"`).
  - Keeps the longer `ambiguous_endpoint_ms` (`900 ms`) window for multi-clause utterances (commas, `and`, `which`, `that`, `because`, `while`, `then`) or >8 words.
- **Bare correction lead-in guard (`_CORRECTION_LEAD_IN`):** when awaiting continuation after `"No."`, `"Wait."`, `"Actually."`, or `"Sorry."`, a following command sentence (e.g., `"Put it above the API gateway."`) merges into the correction turn instead of clearing the lead-in. If another correction lead-in arrives, the buffer resets cleanly.
- **Safety clamping:** `worker.py` clamps `complete_endpoint_ms = min(..., ambiguous_endpoint_ms)` so low `VOXRAFT_ENDPOINT_MS` test configurations remain valid.
- **Poll cadence:** worker endpoint poll tightened from `100 ms` to `50 ms`.

See [m4-evaluation.md](m4-evaluation.md#2-m45-offline-endpointing-comparison) for offline comparison metrics.

---

## 6. M4.6 — Eight-Stage Startup Instrumentation

Every startup stage is now instrumented separately without logging credentials or secrets:

| Stage | Where Instrumented | Mechanism / Fields |
| --- | --- | --- |
| 1. Session authorization | [backend/livekit_sessions.py](../../backend/livekit_sessions.py) | `authMs` in `session_provision_timing` log |
| 2. Room provisioning | [backend/livekit_sessions.py](../../backend/livekit_sessions.py) | `roomProvisionMs` in `session_provision_timing` log |
| 3. Agent dispatch | [backend/livekit_sessions.py](../../backend/livekit_sessions.py) | `dispatchMs` and `totalMs` in `session_provision_timing` log |
| 4. Worker cold startup | [voice_agent/worker.py](../../voice_agent/worker.py) | `worker.connected` and `worker.ready` logs; opt-in `VOXRAFT_WORKER_IDLE_PROCESSES` (`0–2`, default `0` to avoid idle paid compute) |
| 5. Room connection | [src/livekitSession.ts](../../src/livekitSession.ts) | Parallel `import('livekit-client')` + `fetch`, `StartupTiming`, `startup_timing` log |
| 6. Microphone publication | [src/livekitSession.ts](../../src/livekitSession.ts), [voice_agent/worker.py](../../voice_agent/worker.py) | `25 ms` worker mic poll + `StartupTiming` |
| 7. STT initialization | [voice_agent/worker.py](../../voice_agent/worker.py) | `worker.speech_initialized` log + timing fields in `pipeline_ready` |
| 8. First confirmed provider event | [voice_agent/worker.py](../../voice_agent/worker.py), [src/livekitSession.ts](../../src/livekitSession.ts) | `worker.first_provider_event` log + `startup_timing` browser summary via `getStartupTiming()` |

Keeping `VOXRAFT_WORKER_IDLE_PROCESSES=0` by default avoids speculative idle compute charges until approved Cloud startup measurements quantify cold-start cost versus warm-worker savings.

---

## 7. M4.7 — Voice Interaction UX

Updated the existing editor status bar (`editor-voice-status`) in [src/App.tsx](../../src/App.tsx) without a visual redesign:
- **10 explicit voice/command states:** Connecting, Microphone connected, Listening, Speaking, Processing command, Clarification required, Command applied, Command rejected, Reconnecting, and Disconnected.
- **Receipt-grounded feedback:** displays `Command applied (rev N)`, `Command rejected` with receipt reason, or `Clarification required` directly from `lastReceipt` / `clarification` / `gatewayState`.
- **Commit vs. persistence separation:** distinguishes local canvas mutation from account save state (`Saving…`, `Saved`, or `Save failed · local copy kept`).
- **Shadow-mode guard:** `editor-voice-status` is gated so shadow-mode LiveKit transcripts never display as committed mutations (`!livekit || mutationEnabled`).
- **No TTS:** visual cues only; `speakQuestion` is skipped in LiveKit mode.
