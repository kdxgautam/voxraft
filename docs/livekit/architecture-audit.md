# Architecture audit (M0.1)

Audited at commit `a5a4831` plus uncommitted M0 additions. Scope: `src/`, `backend/`, `docs/`, `Dockerfile`, `.github/workflows/ci.yml`. Evidence labels are defined in [README.md](README.md). Line numbers refer to the audited commit; most source files are dense one-line statements, so a range can cover several behaviors.

Repository orientation

- `src/diagramIntent.ts` and `src/container.ts` do not exist. Only `diagramIntent.test.ts` and `container.test.ts` exist. The logic lives in `scene.ts` (diagram context at `scene.ts:333`, `intentScope` at 97, `effectiveDiagramType` at 105, container helpers at 85-139).
- The deterministic "local parser" is not in the frontend. It is `fallback()` and related regex parsers in `backend/main.py` and `backend/intent_agent.py`, reached through `POST /api/plan`. The frontend has only regex intercepts for control phrases (undo, review, layout, conversion, proposals).
- Scene mutations have no revision counter or command idempotency key. Project format version 2, save timestamps, correction flags and transcript IDs serve different purposes.

## 1. Verified current architecture

```mermaid
flowchart LR
    subgraph Browser
        MIC[Microphone] --> WK[AudioWorklet 16 kHz PCM]
        WK --> VS[VoiceSession<br/>voiceSession.ts]
        VS -->|completed text| Q[UtteranceQueue<br/>voiceLogic.ts]
        TXT[Typed command] --> AC
        Q --> AC[applyCommand<br/>App.tsx]
        AC --> RES[resolvePlannedActions<br/>targetResolver.ts]
        RES --> EX[execute<br/>scene.ts]
        EX --> SC[(Scene in sceneRef<br/>canonical)]
        SC --> EXC[Excalidraw canvas]
        EXC -->|pointerup, keyup, blur| SYNC[syncCanvas]
        SYNC --> SC
    end
    subgraph FastAPI
        WS[WS /api/voice/stream<br/>voice_stream.py]
        PLAN[POST /api/plan<br/>main.py]
        AG[review, layout-critique,<br/>visual-design, generate]
        TR[POST /api/transcribe<br/>ffmpeg]
        DB[(SQLite or PostgreSQL<br/>users, sessions, projects,<br/>shares, request_limits,<br/>voice_sessions)]
    end
    VS <-->|PCM frames, JSON events| WS
    VS -->|REST fallback blob| TR
    WS <--> GN[Gnani Prisma streaming]
    TR --> GR[Gnani REST]
    AC -->|scene + text| PLAN
    PLAN -->|only if no local rule matches| LLM[OpenAI / AgentRouter / compatible]
    AG --> LLM
    PLAN --- DB
    WS --- DB
    AC -->|specialist or generation request| AG
    SC -->|writeProject| SAVE[SiteApp save queue]
    SAVE -->|project PUT| API[FastAPI project routes]
    API --> DB
```

| Layer | Responsibility | Where | State |
| --- | --- | --- | --- |
| Canonical scene | Nodes, edges, groups, containers, context, `past`/`future` snapshots (max 50) | `scene.ts:42-52` | `sceneRef` in `App.tsx`; identity of the object is the only version |
| Action schema | 32 action types, Zod discriminated union; targets are free-form strings | `scene.ts:10-41` | stateless |
| Execution | Copies the current snapshot, applies a batch atomically, pushes one undo step | `scene.ts:309-528` | stateless |
| Reference resolution | Re-grounds planner output against the spoken command and the scene; raises clarification with candidate IDs | `targetResolver.ts:185-278`, `scene.ts:68-90` | stateless |
| Command orchestration | Intercepts, planning call, clarification, correction, commit, timing log | `App.tsx:330-419` | refs: `sceneRef`, `lastApplied`, `clarificationRef`, pending proposal refs |
| Voice session | Capture, relay socket, reconnect, REST fallback, fragment merge, barge-in, spoken questions | `voiceSession.ts` | per `VoiceSession` instance |
| Serial queue and dedup | One command at a time, per-command `AbortController`, segment-ID and text-window dedup | `voiceLogic.ts:4-40` | per queue instance |
| Planner | Local rules first, LLM only when no rule matches; schema-validated output | `main.py:688-938` | stateless; client supplies all context |
| Specialized agents | Review, layout critique, visual design; read-only; return proposals | `review_agent.py`, `layout_agent.py`, `visual_agent.py` | stateless |
| Voice relay | Cookie auth, origin check, quota, DB lease, Gnani stream, dedupe, reconnect | `voice_stream.py:107-224` | per WebSocket |
| Persistence | Accounts, sessions, projects, shares, quotas, voice leases | `auth.py` | database |

### Canonical state rule

The frontend scene is the only source of truth. The backend never applies an edit: `/api/plan` returns actions, and the client validates, resolves and executes them (`main.py` planner returns `{actions, mode, question?}`; `App.tsx:396-418` applies). Every proposal agent returns data computed from the scene in the request body. This matches the target rule that the voice worker must not own the scene.

## 2. Existing abstractions worth keeping unchanged

| Abstraction | Why it matters for LiveKit |
| --- | --- |
| `execute(scene, actions)` | Pure, atomic, undoable. The RPC apply path should call it unchanged. |
| `resolvePlannedActions(scene, actions, command, selection...)` | Handles command-specific ambiguity alongside scene and backend checks. It reads the **command text** heavily (`targetResolver.ts:187-199, 227-233`), so an agent that sends actions with no utterance text will resolve differently. |
| `replaceLastEdit` and `lastApplied` | Implements "correct the last unchanged edit" in one undo step (`scene.ts:529`, `App.tsx:306`, `scene.test.ts:177-194`). Depends on scene object identity. |
| `Clarification` object | The node variant stores candidate IDs and pending actions for local resolution (`scene.ts:164-180`). |
| Proposal staleness by object identity | Nine checks compare `sceneRef.current` to the scene a proposal was computed from (`App.tsx:197, 222, 236, 244, 263, 271, 285, 299, 355`). |
| `UtteranceQueue` | Serializes spoken commands. Typed commands bypass it. REST uploads and autosaves have separate promise chains. |

## 3. Lifecycles

Both typed and spoken commands converge in `applyCommand(value, signal?, confirmedIntent?)` (`App.tsx:330-419`). Its order of checks: new-diagram regex, conversion verbs, generate/draw regex, review/layout/visual utterances, history phrases (`controlCommands.ts`), proposal apply/discard, purpose correction, selection read, cancel of a pending clarification, correction detection, then either the local clarification answer or `POST /api/plan`.

### 3.1 Spoken command (VERIFIED)

```mermaid
sequenceDiagram
    participant U as User
    participant VS as VoiceSession
    participant R as Relay (voice_stream.py)
    participant G as Gnani
    participant Q as UtteranceQueue
    participant A as applyCommand
    participant P as /api/plan
    participant S as Scene and canvas
    U->>VS: speech (16 kHz PCM, 1024-byte frames)
    VS->>R: binary frames (only after 'ready')
    R->>G: frames
    G-->>R: final transcript + segment id
    R->>R: TranscriptDeduper.accept(id, text)
    R-->>VS: completed {id, text}
    VS->>VS: acceptTranscript: merge or hold fragment (4 s)
    VS->>Q: push {id, text, timing}
    Q->>A: apply(text, signal, timing)
    A->>P: POST scene + text
    P-->>A: actions, mode
    A->>A: resolvePlannedActions, execute
    A->>S: setScene, sceneRef = next
    A->>A: log plan, scene, view; log voice total after 2 animation frames
```

Key facts:

- Ordinary audio is sent only while the relay has sent `ready` and `socket.bufferedAmount < 65536` (`voiceSession.ts:206-208`). Frames sent before `ready` are dropped, and the relay drops oldest frames when its 64-frame queue is full (`voice_stream.py:76-78`). Neither side tells the other.
- `speechStartedAt` is the first frame with `level >= 0.025`; `lastLoud` is the last such frame (`voiceSession.ts:191-210`). Both are zeroed on every `completed` message (`:124-125`), so overlapping speech can lose its original start time. Later loud frames may start a new, shortened measurement.
- The queue serializes commands, but `applyCommand` captures stale closures: `startVoiceSession` creates the session once, and its `onExecute` calls the `applyCommand` of that render (`App.tsx:433-435`). Refs are fresh. The callback retains the initial logs, latest text, files, project name and props. For example, a voice request for a new diagram can serialize an up-to-date scene alongside outdated files.
- A single effect watches scene, logs, latest text and files. A command can trigger separate whole-project PUTs on transcript, commit and subsequent timing logs. React batching affects the count. There is no debounce (`App.tsx:163-166`).
- `SiteApp.tsx:60-84` writes a pending browser copy per (user, project) before enqueueing a save. After a successful PUT it removes that copy only if the serialized value still matches. A valid pending copy takes precedence over the fetched project on reload. `project.ts:42-68` migrates older snapshots and checks graph ancestry, memberships and IDs including undo/redo snapshots. A valid older pending copy can supersede a newer remote edit because neither read nor write compares revisions.

### 3.2 Typed command (VERIFIED)

`run(text)` (`App.tsx:420-425`) calls `applyCommand(value)` with **no AbortSignal**, no queue and no dedup. The only guard is the disabled input while `status !== 'idle'` or a voice session is active. A typed `/api/plan` request is never cancelled, including on unmount or project switch. Typed commands that reach `commitPlanned` log `plan / scene / view` but no input-to-paint total. The memoized `run` also captures render values until status or voice activity changes.

### 3.3 Deterministic command (VERIFIED)

There are two layers:

1. **Frontend intercepts bypass /api/plan.** Local history and node clarification need no planner round trip. Other intercepts may still make network requests. Examples include history phrases (`controlCommands.ts:5-13`), proposal apply/discard, review/layout/visual phrases (they call their own endpoints), new diagram, conversion verbs, purpose correction, and answers to a pending node clarification (`clarifyActions`).
2. **Backend local rules, still one HTTP call:** `plan()` tries, in order, container edits, notes, clear, new diagram, diagram type, container intent/root, purpose, `explicit_start`, scoped mind map/hierarchy/flowchart parsers, typed-canvas parsers, brainstorming/role/relation parsers, then `quick_canvas_actions` (short additions on unscoped Architecture or Mixed, simple connections on unscoped Architecture with distinct resolved IDs). An undecided canvas can use neutral rules or intent inference. Remaining commands reach `planned_command`, which can also use fallback parsing without configured credentials (`main.py:802-938`). The response `mode` is `fallback` for rules and `llm` for the planner; the activity log prints `AI planner` or `local parser` from it (`App.tsx:308`).

A "local parser" command therefore still costs one authenticated HTTP round trip, a DB-backed rate-limit write (`plan:{uid}`, `plan:global`) and a session lookup (REL-02 in [reliability-audit.md](reliability-audit.md)). Measured cost: [baseline-evaluation.md](baseline-evaluation.md).

### 3.4 Complex LLM-backed command (VERIFIED)

The request body (`App.tsx:383`) carries a projection of the scene, excluding history, extras and files. Fields include `nodes`, `edges`, `groups`, `containers`, `diagram_context`, `recent_ids`, `recent_edge_id`, selection, `last_command`/`last_actions` (only if `lastApplied.after === base`), and for follow-ups `pending_command`, `clarification_answer`, `revision_of`, `previous_actions`. It carries **no revision, no request ID and no idempotency key**.

Server side (`llm_plan_detail`, `main.py:688-794`):

- Provider order OpenAI, then AgentRouter, then a generic OpenAI-compatible endpoint, re-read from the environment on every call.
- Strict JSON schema (`PLAN_SCHEMA`) for OpenAI only. The generic endpoint gets `json_object`. The AgentRouter request supplies prompt instructions without a response format field.
- Output validated by `parse_plan` and `valid_actions`; one retry on validation failure; HTTP errors are not retried and map to 502.
- `ai_quota` is charged immediately before the model call. The shared client timeout is 25 s, so a validation retry can take about 50 s with no overall deadline.
- Post-processing: `guard_isolated_delete`, `align_planned_actions`, mind-map root guard.

Client side after the response:

1. If `sceneRef.current !== current` the command is **dropped** with "The canvas changed while I was planning. Please repeat the command." (`App.tsx:386`). It is neither rebased nor replanned.
2. A returned `intent_suggestion` with a type re-enters `applyCommand` and sends a **second** `/api/plan` call (`App.tsx:387-390`).
3. A returned `question` becomes a pending clarification and is spoken with the browser's `speechSynthesis` (3 turns maximum).
4. Otherwise `bindSelection` (Zod), `resolvePlannedActions`, `execute`, abort check, `commitPlanned`.

### 3.5 Ambiguous command needing clarification (VERIFIED)

- Origin: `SceneError(clarification=true, reference, candidateIds)` from `resolve` (`targetResolver.ts:80-130`) or `resolveNode` (`scene.ts:68-90`). The catch at `App.tsx:410-413` stores a `Clarification{kind:'node', actions, reference, candidateIds, command, mode, revision}`, shows the question and speaks it.
- While a question is being spoken, microphone frames are **not** sent to STT. Five consecutive frames at `level >= 0.06` interrupt the speech and are replayed to the socket so the start of the answer is kept (`voiceSession.ts:193-203`; tests `voiceSession.test.ts:255-296`).
- The answer is resolved locally by `clarifyActions` ("first", "second", a digit, "this", or a label). No network. An answer outside `candidateIds` raises another clarification.
- Planner questions use `kind:'question'`; the answer goes back to `/api/plan` with `pending_command` and `clarification_answer`, up to 3 turns.
- **Gap:** a `Clarification` stores no scene reference or revision. Manual canvas commits do not clear it (`commitCanvas` does not touch `clarificationRef`). If a candidate was deleted between question and answer, `scene.nodes.find(...)!` in `scene.ts:164-174` can return `undefined`. VERIFIED with an in-memory probe against `scene.ts`. Create two API nodes with IDs a and b, delete a, then call `clarifyActions(remaining, [{type:"DELETE_NODE",target:"API"}], "API", ["a","b"], "first", null)`. Reading `node.id` throws a TypeError. The editor catches the error and repeats the question. Browser presentation was inferred from the handler. M3 should invalidate pending choices on revision change and M5 should request fresh candidates.

### 3.6 Correction, undo and redo (VERIFIED)

- Correction detection is a regex on "no", "actually", "i meant", "sorry", "instead" with optional leading "wait" (`App.tsx:44`). It requires `lastApplied.after === current`, otherwise it throws "There is no unchanged recent command to correct" (`App.tsx:371`). The planner gets `revision_of` and `previous_actions`; the result replaces the last edit through `replaceLastEdit(current, before, after, actions)` so one undo reverts the corrected edit.
- `lastApplied` is nulled by manual commits, undo/redo, generation and proposal acceptance. Planner-routed changes including notes can become the new correction target via `commitPlanned`. A new mutation path that forgets this leaves a stale correction target; `replaceLastEdit` catches it by identity.
- Undo/redo (`historyAction`, `App.tsx:452`) run locally, accept 1 to 5 steps, drop any pending clarification, and cannot run from the buttons during a voice session (buttons are disabled; voice is the only route).
- Undo is just another snapshot restore. It does not know about in-flight planning. A command planned from a pre-undo scene is dropped by the identity check.

### 3.7 Manual canvas modification (VERIFIED)

- `onChange` (`onCanvasChange`, `App.tsx:121-139`) updates files and selection. When any image element is present it also schedules a full scene sync after 300 ms without another change.
- The scene is synchronized by `commitCanvas` on `pointerup`, `keyup` (not inside inputs or contenteditable) and `blur` of the canvas wrapper (`App.tsx:556`).
- `syncCanvas` (`scene.ts:564-648`) maps elements back to nodes, edges and extras, returns the **same object** when nothing changed, and otherwise pushes one undo snapshot (`m0Reliability.test.ts` pins both cases).
- `applyCommand` never calls `commitCanvas` first. Edits still in progress (a drag, text editing before blur) are invisible to the planner and can be overwritten by the next `updateScene({elements})` effect (`App.tsx:168`). The overwrite is ASSUMED from Excalidraw `updateScene` semantics and was not reproduced.
- Manual edits are not blocked during voice sessions. A manual commit that lands during planning changes the scene identity, so the plan result is dropped (3.4).

### 3.8 Streaming transcription failure (VERIFIED)

```mermaid
stateDiagram-v2
    [*] --> Connecting
    Connecting --> Streaming: relay sends ready
    Connecting --> Reconnecting: ready not seen in 16 s, or socket closed
    Streaming --> Reconnecting: socket closed
    Streaming --> RelayRetry: relay sends reconnecting
    RelayRetry --> Streaming: ready on same socket
    RelayRetry --> RestFallback: fallback or 16 s without ready
    RelayRetry --> Reconnecting: socket closed
    Reconnecting --> Connecting: wait 600 ms x attempt (max 2)
    Reconnecting --> RestFallback: more than 2 reconnects, or relay sends fallback, or no ready within 16 s after reconnecting
    Streaming --> Stopped: limit message (180 s) or stop()
    RestFallback --> Stopped: stop()
    note right of RestFallback: one way for the session.<br/>RestVad 1100 ms silence,<br/>MediaRecorder up to 30 s,<br/>POST /api/transcribe
```

- Relay side: three consecutive Gnani failures send `fallback` (`voice_stream.py:193-194`); the retry counter resets on each successful connect. The relay never logs the underlying error.
- Browser side: `reconnectSocket` (max 2 attempts, 600 ms times attempt), `switchToRest` is one-way; `stop()` resets to stream mode (`voiceSession.ts:140-159, 296`).
- For nonempty provider IDs, segment IDs are `{session_id}-{generation}-{gnani_id}` (`voice_stream.py:150, 174`), so a reconnect cannot collide with earlier IDs. REST IDs are `rest-N`.
- REST fallback uses `RestVad` (180 ms minimum loud span), serial MediaRecorder uploads and authenticated `POST /api/transcribe`. FastAPI converts the file using FFmpeg and requests Gnani REST transcription. Successful text re-enters `acceptTranscript`. Missing credentials also prevent REST from succeeding. Failed uploads report errors without retry.
- A browser-to-relay reconnect starts a **new** relay session (new `session_id`, new deduper) and consumes another unit of the 5 per day and 10 per hour voice quota. The client-side `seen` set survives because the queue is reused, but the relay's does not.

### 3.9 Project switch during an active voice session (VERIFIED, with ASSUMED effects)

- `SiteApp` renders `<Editor key={user.id.editorId}>` only when `loadedId === editorId` (`SiteApp.tsx:60, 120`). A switch unmounts the old `App`, whose cleanup calls `voiceSession.stop()` (`App.tsx:451`): the queue is stopped and the running command aborted, REST uploads aborted, timers cleared, socket sent `stop`, mic and `AudioContext` released.
- All scene state is per `App` instance, so nothing from the old project can mutate the new project's scene.
- Not cancelled: typed `/api/plan` requests (no signal), pending `setTimeout`/`requestAnimationFrame` callbacks (harmless), and the late `onAutoName`. `renameDiagram` closes over the old `editorId` and calls `setProjectName(response.name)` when `editorId === id` in its own closure, so the old project's title can be written into shared state while another project is displayed (`SiteApp.tsx:100`). This is a title-display bug, not data loss; the PATCH itself targets the correct project.
- The dashboard back button serializes the scene at click time and deletes the project if that snapshot is empty (`SiteApp.tsx:120`, `hasCanvasContent`). A voice command committed between click and navigation is lost with the project. The window is narrow.
- "New diagram" by voice calls `voiceSession.stop()` and then awaits `onPersist` and `onCreate` without re-checking the abort signal (`App.tsx:331, 396`).

## 4. Serial queue and transcript deduplication

| Property | Behavior | Evidence |
| --- | --- | --- |
| Serialization | `drain()` runs one `apply` at a time; test asserts max concurrency 1 | `voiceLogic.ts:27-39`, `voiceLogic.test.ts:6-15` |
| Dedup by ID | A non-empty ID already in `seen` is rejected. The ID wins over text. | `voiceLogic.ts:17`, `m0Reliability.test.ts` |
| Dedup by text | Only when ID is empty: 2000 ms window, 500 ms for exactly "undo" or "redo" | `voiceLogic.ts:19-20` |
| Eviction | None. `seen` and `recent` live as long as the queue. | `voiceLogic.ts:5-6` |
| Reuse | `stop()` is terminal; a stopped queue rejects everything. `App` creates a new `VoiceSession` per session. | `voiceLogic.ts:24`, `m0Reliability.test.ts` |
| Fragment merge | A text ending in a bare verb, article, or `to/above/below/before/after/under/and/with/of` waits up to 4000 ms for a continuation | `voiceSession.ts:160-186` |

Findings:

- A merged fragment is queued with the **second** segment's ID only. The first fragment's ID is never added to `seen`, so a replay of the first ID is not detected, and a duplicate of the first fragment can cause a spurious repeat prompt before the queue sees it. An incoming "Move the" matches the fresh-command regex, so it replaces the pending fragment. ASSUMED from reading `acceptTranscript`; not covered by a test.
- Whether the relay ever re-sends or renumbers segments after a Gnani reconnect cannot be seen from the frontend. The relay-side IDs include a generation counter, so renumbering does not collide (VERIFIED), but a replay with a new generation would execute twice (ASSUMED; Gnani behavior not observed).

## 5. Cancellation matrix

| Situation | What is cancelled | What is not |
| --- | --- | --- |
| `stopVoiceSession` or unmount | Queue emptied; running command's `AbortSignal` aborted; REST uploads aborted; speech cancelled; mic released | A typed request in flight; pending proposals; `lastApplied` |
| Abort checks inside a command | After the `/api/plan` fetch (`App.tsx:385`) and immediately before `commitPlanned` (`:416`). `execute` is synchronous, so no gap exists between the second check and the commit. | `historyAction`, `accept*` functions, and the new-diagram path do not check the signal |
| Barge-in during a spoken question | `speechSynthesis.cancel()`, then replays 5 buffered frames to STT | Nothing in the scene |
| Backend client disconnect | WebSocket tasks and Gnani stream are cancelled in `finally` (`voice_stream.py:201-224`) | `/api/plan` LLM calls run to their own timeout (ASSUMED httpx cancellation on task cancel) |

For the ordinary planned edit path an abort observed before commit leaves the scene unchanged. Aborting later does not roll back the edit. This guarantee does not cover navigation or other side effects. The design keeps that and adds an explicit rule that user barge-in must not abort a command ([integration-design.md](integration-design.md#5-interruption-versus-cancellation)).

## 6. Race conditions and duplicated responsibilities

| # | Finding | Evidence | Severity |
| --- | --- | --- | --- |
| R1 | A plan that finishes after any scene change is dropped, not rebased, so the user must repeat the command | `App.tsx:386` | Medium (UX), relevant to every RPC path |
| R2 | Uncommitted canvas edits are invisible to the planner and may be overwritten | `applyCommand` never calls `commitCanvas` (ASSUMED overwrite) | Medium |
| R3 | A pending clarification has no scene reference and survives manual edits | `clarificationRef` not touched by `commitCanvas` | Low |
| R4 | Stale closures in the voice callbacks (`logs`, `latest`, `files`, `projectName`, props) | `App.tsx:433-435` | Low |
| R5 | `intent_suggestion` with a type sends a second planner request. Both responses undergo identity checks, but only the second duration reaches the command log | `App.tsx:387-390` | Low |
| R6 | Generated content is validated on a temporary scene then merged by concatenation. The merged snapshot gets no independent whole-project validation before save | `generatedDiagram.ts:28-49` (read, no invalid merge demonstrated) | Low |
| R7 | A no-op action (replayed `ADD_EDGE`) still creates a new scene object and an undo step, which invalidates pending proposals | `m0Reliability.test.ts` | Low |
| R8 | A replayed `ADD_NODE` without an ID creates a second block with the same label | `m0Reliability.test.ts` | Medium for retries |
| R9 | Multiple whole-project PUTs possible per command, last write wins, no version check | `App.tsx:163-166`, `auth.py` `put_diagram` | Medium |
| R10 | Typed commands are unqueued and uncancellable, so a typed command can interleave with an RPC command | `App.tsx:420-425` | Medium for M3 |
| R11 | Timing fields are zeroed on `completed`, so overlapping utterances lose timing | `voiceSession.ts:124-125` | Low |
| R12 | An internally stopped session can block the next start. Deliver a server `limit` event then click Start speaking. The session calls its own stop, but the editor still holds its ref and the start guard returns early. | `voiceSession.ts` limit branch and `App.tsx:427,446-451`. VERIFIED by reading. UI symptom inferred. | Medium |

For R12, manual stop and editor unmount already clear the ref. In M2, clear it on terminal status after checking that the callback belongs to the current session. Test a limit event followed by a fresh start in the same editor.

Duplicated responsibilities:

- Interpretation is split four ways: frontend regex intercepts, backend rules, backend LLM, and client-side re-grounding in `resolvePlannedActions` plus `resolveNode` inside `execute`. Ambiguity can be detected in two places that order candidates differently (x then y in the resolver, scene order in `resolveNode`).
- The "selected word" vocabulary exists in three regexes (`scene.ts:140`, `targetResolver.ts:6-7`, `resolveNode`).
- Staleness is checked in nine places by object identity, each with its own message.
- "What is pending" is spread over five refs (`clarificationRef`, `reviewRef`, `layoutRef`, `visualRef`, `conversionRef`).
- Undo/redo phrases have frontend and backend parsers (`controlCommands.ts`, `history_command`). The backend also recognizes clear and arrange. Review/layout/visual intercepts in `App.tsx` run before the backend, so for example the phrase "arrange the diagram" reaches the layout critique and never the `ARRANGE` action (dataset case `cmd-review_design-005`).

## 7. Integration seams for an agent-to-frontend RPC

These proposed seams reuse existing logic and require new coordination in M3.

| Seam | Today | Minimal change |
| --- | --- | --- |
| Apply actions | The tail of `applyCommand`: `resolvePlannedActions` then `execute` or `replaceLastEdit` then `commitPlanned` (`App.tsx:399-418`) | Extract `applyActions(actions, {expectedRevision, command, selection})`; call it from `applyCommand` and from the RPC handler. `execute` and `resolvePlannedActions` stay pure and unchanged. |
| Get scene context | Built inline in the `/api/plan` body (`App.tsx:383`) plus `readSelection()` | Extract `getSceneContext()` returning the same shape plus `revision`. A related seam, `getKeyTerms`, already exists. |
| Scene revision | None; identity only | A `revisionRef` incremented wherever `sceneRef.current` is assigned (about 12 sites listed in the frontend audit), best done through one `commitScene(next, reason)` helper |
| Idempotency | None | Per-`App` map `commandId → result`, bounded |
| Serialization | `UtteranceQueue` for voice only | Route RPC and typed commands through the same mutex |

Constraints discovered:

- `resolvePlannedActions` behaves differently for an empty or synthetic command text. A brainstorming connection requires words such as "connect" in the command (`targetResolver.ts:187-189`). Forwarding the user's actual transcript preserves behavior; forwarding bare actions does not.
- `UNDO`, `REDO`, `CLEAR`, `ARRANGE` and `NEW_DIAGRAM` must be the only action in a batch (`scene.ts:328`).
- `NEW_DIAGRAM` is intercepted in `App.tsx` (stops voice, persists, creates a project and navigates). An RPC must not execute it blindly.
- The RPC handler must read `sceneRef.current`, not React `scene` state, and should call `commitCanvas()` first.

## 8. Instrumentation inventory and gaps

Browser activity durations use monotonic `performance.now()`. Text deduplication in the browser uses wall time. The relay uses Python monotonic time. Never subtract timestamps across these clock domains.

| Wanted measurement | Existing | Gap |
| --- | --- | --- |
| Speech duration | `speech` in the voice line: first to last frame at `level >= 0.025`, as seen on the main thread | Approximate; not server VAD |
| End of speech to final transcript | `recognition` = `transcriptAt - speechEnd` on the client | Includes VAD silence, server endpointing and network; not split |
| Queue wait | `queue` in the voice line | Excludes time held as a fragment |
| Routing latency | none | Frontend only knows the response `mode` |
| Planning | `plan` (`/api/plan` round trip) | No backend sub-timings; recursive intent call and generate/review/layout/visual are untimed |
| Resolution and validation | merged into `scene` | Not separable from application |
| Scene application | merged into `scene` | same |
| Canvas paint | `view` = commit to second `requestAnimationFrame`, or a 300 ms timer | Measures frame quantization, not Excalidraw paint. See the browser section in [baseline evaluation](baseline-evaluation.md) for measured values. |
| End of speech to canvas | derivable as `total - speech` | not logged as a field |
| Structured output | none; all timings are strings in the activity log (24 kept, 3 shown) | `eval_baseline.py activity` now parses them |
| Server-side timings | none | The `/api/plan` response carries no timing fields; there is no logging in the backend |

## 9. Test coverage

The [baseline evaluation](baseline-evaluation.md) records suite counts. The Vitest suites cover the scene, resolver, containers, project format, queue, VAD, proposal validators and command evaluation. `voiceSession.test.ts` uses fake sockets and audio to exercise browser reconnect, server limits, automatic REST fallback, recording timeout, fragment handling and interruption. Pytest covers planner paths, auth, shares, quotas, relay helpers, replay, dataset checks and reliability scenarios.

The separate browser harness covers typed commands and history. Remaining gaps include project switching during an active session, a delayed plan racing an unfinished drag, the full editor clarification lifecycle after deletion, real PostgreSQL concurrency and streaming recovery with live providers.

## 10. Verified versus assumed register

| Claim | Status |
| --- | --- |
| No scene revision, command ID or idempotency key exists | VERIFIED (code search and `m0Reliability.test.ts`) |
| Plan result is dropped when scene identity changed | VERIFIED (read) |
| Uncommitted canvas edits are not read by `applyCommand` | VERIFIED (read); overwrite on next update ASSUMED |
| Relay renumbers or replays segments after a Gnani reconnect | ASSUMED (not observable) |
| Fragment first-ID not recorded in `seen` | VERIFIED by reading; no test |
| Choosing a deleted candidate by ordinal yields a TypeError | VERIFIED in a direct function probe, see 3.5 |
| Generation undo removes the generated nodes | VERIFIED by appending an Architecture Cache node to a two-node scene and executing one undo. Original nodes were restored. The mixed-context transition in `generatedDiagram.ts:36` saved the pre-merge snapshot. |
| Backend event loop is blocked by quota DB calls | VERIFIED by reading (sync calls in async handlers); latency impact ASSUMED |
| Gnani audio format is PCM16 mono little-endian | ASSUMED (the relay never inspects it; the SDK was not read) |
