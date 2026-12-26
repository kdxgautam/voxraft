# M3 bounded Cloud smokes

## Third approved room (M3.1 retest): accepted, 5/5 intended actions, 0/21 WER

20 December 2026. The user approved one bounded `voiceai` Cloud/Gnani retest with M3.1 `keyterms` + `topic` enabled, no parameter changes during the run, and the same isolated account/project/SQLite setup and 5 hash-verified manifest WAVs (**21.384 s** total playback audio). No TTS or external LLM was initialized; the single authored Redis correction mock fired once (`plannerMockCalls: 1`). Automated harness status: **`accepted`** (`acceptanceErrors: []`, `browserStatus: complete`).

> **Caveat on topic wording:** `DIAGRAM_STT_TOPIC` included the example phrase `"and corrections like 'No, use Redis instead'"` alongside `Redis` in `DEFAULT_STT_KEYTERMS`. This run validates that Gnani Prisma v3.0 respects `keyterms` + `topic`, but **does not generalize** to unseen technical entities or neutral topic wording. Evaluate unseen terms across a larger speaker/utterance sample before claiming broad recall.

| WAV / human reference | Gnani final STT | WER | RPC outcome and action |
| --- | --- | ---: | --- |
| rec-0007 / “add redis” | “Add Redis.” | 0/2 | `applied`, rev 6; created **Redis** directly (no unnecessary clarification) |
| rec-0004 / “connect frontend to auth service” | “Connect frontend to Auth Service.” | 0/5 | `applied`, rev 7; correct Frontend → Auth Service edge |
| rec-0010 / “Move the API Gateway above the database” | “Move the API gateway above the database.” | 0/7 | `applied`, rev 8; API Gateway moved to `y=-60` above Database (`y=100`) |
| rec-0014 / “make this blue” | “Make this blue.” | 0/3 | `clarification_required`, rev 8 (`Select a node, or tell me which node you mean.`) → recovered via typed `Frontend` at rev 9 (`#3b82f6`) |
| rec-0022 / “No, use Redis instead” | “No, use Redis instead.” | 0/4 | `applied`, rev 11 (`plannerMockCalls: 1`); atomically replaced typed `Kafka` (rev 10) with `Redis`; typed `Undo` (rev 12) restored 5-node scene with blue Frontend and single Redis |

### Comparison against M3 Smoke 2

| Metric | M3 Smoke 2 (no `keyterms`/`topic`) | M3.1 Smoke 3 (`keyterms` + `topic`) |
| --- | ---: | ---: |
| Automated harness status | `incomplete` (post-speech `new URL` bug) | **`accepted`** (`acceptanceErrors: []`) |
| Punctuation-normalized WER | 3/21 (14.3%) | **0/21 (0.0%)** |
| Technical entity recall (6 mentions) | 4/6 (66.7%) — Redis 0/2 | **6/6 (100%)** — Redis **2/2 (100%)** |
| Intended action correctness | 2/5 (40%) | **5/5 (100%)** (4 direct + 1 clarified & recovered) |
| Directly applied vs clarification-required | 3 applied (1 wrong), 1 rejected (422), 1 failed (503) | **4 directly applied, 1 genuine clarification (`rec-0014`)** |
| Incorrect mutations | 1/5 (20%) — wrong `raisins` node | **0/5 (0%)** |
| Clarification & correction recovery | Not exercised (`rec-0022` missed mock) | **`rec-0014` → `Frontend` OK; `rec-0022` replaced `Kafka` → `Redis`, `Undo` OK** |
| Replay / conflict probe | Verified (Smoke 1) | `replayed: true` (rev 6, `persistence: "saved"`) & `command_id_conflict` rejected |

### Exact vocabulary and topic configuration

- **Model / language / format:** `prisma-v3.0`, `en-IN`, `transcribe`, 16 kHz mono PCM, `use_streaming=True`.
- **`DIAGRAM_STT_TOPIC` (`voice_agent/worker.py`):** `"Software architecture and diagram editing voice commands. Common actions include add, create, connect, move, rename, color, undo, redo, and corrections like 'No, use Redis instead'. Common components include Frontend, Backend, API Gateway, Auth Service, Database, Redis, Kafka, PostgreSQL, MongoDB, Queue, Cache, Load Balancer, and shapes/colors."`
- **`DEFAULT_STT_KEYTERMS` (37 terms):** `Redis`, `Kafka`, `PostgreSQL`, `MongoDB`, `MySQL`, `RabbitMQ`, `Nginx`, `GraphQL`, `gRPC`, `REST API`, `WebSocket`, `Kubernetes`, `Docker`, `FastAPI`, `Frontend`, `Backend`, `API Gateway`, `Auth Service`, `Authentication Service`, `Order Service`, `Payment Service`, `Load Balancer`, `Database`, `Cache`, `Queue`, `Worker`, `CDN`, `blue`, `green`, `red`, `orange`, `purple`, `yellow`, `rectangle`, `diamond`, `cylinder`, `ellipse`.
- **Dynamic snapshot updates:** `livekitKeyTerms(scene)` returned canvas labels + `TECHNICAL_KEYTERMS` in each `vx.scene.snapshot.v1` response; zero `worker.keyterms_update_failed` warnings occurred.

### Stage-level latency and lifecycle

- **Startup from browser navigation (`CONNECTING` = 0 ms):** `session_created` 2.600 s, `CONNECTED` 4.254 s, `microphone_published` 4.651 s, `WORKER_READY` 13.032 s (worker job `elapsed_ms: 4656`), initial `LISTENING` 16.145 s, `DISCONNECTING` 47.953 s. Connection-to-worker readiness: **8.778 s**; readiness-to-Listening: **3.113 s**.
- **Browser `voice.turn` → `voice.command` receipt intervals:** `643.3, 550.0, 652.9, 435.9, 440.5 ms` (in recording order).
- **Gateway execution (`queueMs` / `executionMs` / `totalMs`):** `0 / 17.4 / 17.4`, `0 / 24.3 / 24.3`, `0 / 22.5 / 22.5`, `0 / 16.2 / 16.2`, `0 / 16.4 / 16.4 ms`.
- **Uninstrumented stages:** audio-end → final STT recognition latency, acoustic endpointing latency, and actual visual paint latency remain uninstrumented (do not add across evidence classes).

### Usage, persistence, and cleanup

- **Caps:** `roomSeconds: 43.699` (< 90 s), `participantSecondsUpperBound: 87.398` (< 180 participant-s), `workerAudioFrames: 1821` × 20 ms = **`36.42 s`** submitted audio including silence/padding (< 90 s), `elapsedSeconds: 57.827`, `hardCapFired: false`.
- **Persistence:** `stored: {status: 200, revision: 12, nodes: 5, edges: 1}` matched `finalScene` (revision 12, 5 nodes: blue `Frontend`, `API Gateway` at `y=-60`, `Database` at `y=100`, `Auth Service`, single `Redis`; 1 edge; `past: 9`).
- **Cleanup:** `sessionStatus: ended`, `sessionRows: 1`, `leases: 0`, `cloudRoomAfter: false`, `emergencyCloudCleanup: false`, `workerStreamSummaryPresent: true` (`stream_instances: 1`, `final_segments: 6`, `completed_turns: 5`, `termination: disconnected`), `replayChecks: 1`.
- **Non-blocking warnings/errors:** pre-login HTTP 401, Excalidraw unload policy warning, cold worker startup warning, and unknown FFI handle warning at teardown. Zero worker speech/RPC/keyterm errors.
- **Private report:** `/tmp/voxraft-m3-smoke-voj9qp53/report.json` (local evidence, not committed).
- **Authorization status:** This third one-room approval is exhausted. Do not start the full 30-recording evaluation or M4 without fresh explicit approval.

## Second approved room: five turns, incomplete final harness check

20 December 2026. The user approved a second bounded `voiceai` room with a new isolated account, project and local SQLite database. The same five manifest WAVs passed hash verification and totalled 21.384 seconds per playback. No TTS or LLM provider was initialized; the authored browser planner mock was called zero times.

The corrected pairing captured **five distinct completed turns and five matched RPC receipts**. The harness then failed at its final persistence poll because `new URL(location.pathname)` lacked a base URL. This was a harness exception after the speech results. The isolated SQLite project was verified offline at revision 10 with five nodes and one edge. The URL expression is fixed and syntax checked, but no third room was run. The browser result remains `incomplete` rather than full automated acceptance.

| WAV / human reference | Gnani final STT | WER | RPC outcome and intended action |
| --- | --- | ---: | --- |
| rec-0007 / “add redis” | “Add raisins.” | 1/2 | `applied`, revision 6; wrong **raisins** node |
| rec-0004 / “connect frontend to auth service” | Exact words | 0/5 | `applied`, revision 7; correct edge |
| rec-0010 / “Move the API Gateway above the database” | “Move the. API gateway above the database.” | 0/7 | `applied`, revision 8; correct placement |
| rec-0014 / “make this blue” | “Make this believe.” | 1/3 | `rejected`, no color edit; HTTP 422 reason surfaced |
| rec-0022 / “No, use Redis instead” | “No. Use radix instead.” | 1/4 | `failed`, no correction; backend HTTP 503 because the transcript missed the authored Redis mock and no LLM provider was configured |

Punctuation-normalized WER was **3/21 = 14.3%**. Redis recall was **0/2**; the other four named components in these references were transcribed correctly, giving **4/6 exact technical-entity mentions** overall. Intended action correctness was **2/5**. Turn completion was **5/5**, with **0 duplicate turns**. The pauses in rec-0010 and rec-0022 did not split into extra completed turns. Premature endpointing was not observed in those two clips; the other clips do not establish a general rate.

Browser-observed final-turn-event to command-receipt intervals were **291.0, 186.7, 238.8, 470.1 and 355.9 ms** in recording order. Gateway totals were **33.2, 20.9, 25.2, 29.6 and 23.7 ms**. These are distinct stages and must not be added. Audio-end to final-transcript recognition latency, endpointing latency and paint latency were not reliably instrumented. Startup from page navigation: room connected 3.303 s, microphone published 3.454 s, worker ready 9.998 s, initial Listening 12.310 s. Connection-to-worker readiness was 6.695 s; readiness-to-Listening was 2.312 s.

The worker summary recorded **1,654 × 20 ms = approximately 33.08 submitted audio seconds**, including silence and padding, one provider stream, seven final segments and five completed turns. The browser exception occurred before the planned disconnect log, so exact connected-room seconds are unavailable. The entire orchestration lasted **51.124 s**, a conservative upper bound on room connection; **102.248 participant-seconds** is a conservative two-participant upper bound. Both are below the approved 90/180 caps. Cloud billing and Gnani billed usage were unavailable locally.

The API session ended, lease count was zero, Cloud room was absent, one worker speech summary was present, and browser, worker and API processes exited. An initial Cloud cleanup query returned a transient `ServerError`; the later query returned room absent, so no emergency delete was used. Worker warnings concerned cold process startup and an unknown FFI handle during teardown. Browser errors included pre-login 401, Excalidraw unload policy, HTTP 422 and HTTP 503. No worker speech failure or RPC transport error was logged. The HTTP 503 receipt's generic `ApiError` reason remains a UX issue.

The second one-room authorization is exhausted. Five-turn transport coverage is demonstrated, but **semantic acceptance fails** because both Redis mentions were misrecognized and only two actions matched intent. Do not start the full 30-recording evaluation or M4. N6 remains open for M6.

## First approved room: partial turn coverage

20 December 2026. The first approved disposable `voiceai` room used a new isolated account, project and local SQLite database. Browser, API and worker used LiveKit Cloud RPC and one Gnani streaming STT connection. No TTS or LLM provider was initialized; the authored planner mock was called zero times. The five WAV inputs came from the verified manifest, with hashes checked immediately before playback. They include synthetic silence padding.

The browser harness returned `complete`, but its per-slot attribution was wrong: it counted the rejected changed-payload replay probe as the next recording's receipt. It then disconnected before the fifth recording's turn completed. **This first room had partial turn coverage.** The corrected turn-ID pairing was exercised in the second room above.

| WAV / human reference | Actual final STT | WER | RPC and intended action |
| --- | --- | ---: | --- |
| rec-0007 / “add redis” | “Add radish.” | 1/2 | `applied`, revision 6, but created **radish** instead of Redis |
| rec-0004 / “connect frontend to auth service” | Exact words | 0/5 | `applied`, revision 7, correct edge |
| rec-0010 / “Move the API Gateway above the database” | “Move the. API gateway above the database.” | 0/7 after punctuation normalization | `applied`, revision 8, correct placement |
| rec-0014 / “make this blue” | “Make this believe.” | 1/3 | `failed`, no intended color edit; backend returned HTTP 422 |
| rec-0022 / “No, use Redis instead” | No completed turn captured | Not scorable | WAV played; harness disconnected before final transcript or receipt |

Across the four completed turns, WER was **2/17 = 11.8%**; intended action was correct for **2/4**. Redis technical entity recall was **0/1 observed occurrence**. The fifth clip is excluded from these denominators. No correction or clarification answer was exercised. The mistaken Redis mutation shows why this path remains opt-in.

One identical-payload RPC replay returned `replayed:true` with the original committed revision and no duplicate node. Reusing its ID with changed payload returned `command_id_conflict`. Gateway execution for the four real turn receipts was 7.9, 9.2, 10.0 and 6.5 ms, respectively. Queue time rounded to zero in this run. Turn-to-snapshot, STT recognition, RPC round-trip, endpointing and paint latencies were **not reliably measured**; structured turn/receipt timestamps were added after this run for the next attempt. The fifth turn has no endpointing outcome.

Lifecycle from browser start: session created 3.946 s, room connected 5.680 s, microphone published 6.091 s, worker ready 10.799 s, initial Listening 13.253 s, disconnecting 34.514 s. Room connection to worker readiness was 5.119 s; readiness to Listening was 2.454 s. Connected room duration was **28.834 s**, under the 90-second cap. The two-participant upper bound is **57.668 participant-seconds**, under 180. Worker summary recorded **1,218 audio frames × 20 ms = approximately 24.36 submitted audio seconds**, including silence and padding. Cloud billing and Gnani billed usage were not exposed by the local tooling.

The worker emitted one speech summary and terminated its provider stream. The API session ended, its lease count was zero, the Cloud room was absent, and browser, worker and API processes exited. No emergency room deletion was needed. The isolated SQLite project eventually persisted revision 10 with five nodes and one edge; the browser's immediate read saw revision 9, exposing a save-race in the harness. It now waits for persisted revision before disconnecting. Errors observed were a pre-login HTTP 401, an Excalidraw unload-policy warning, and the HTTP 422 for “Make this believe.” Worker warnings concerned a cold worker process and an unknown FFI handle during teardown; there was no logged speech failure or RPC transport error.

The 422 is now mapped to a `rejected` receipt with a reason in the browser gateway and was verified in the second room. The first room exposed the turn-attribution error addressed above. Full 30-recording evaluation and M4 remain outside these runs. N6 stays open for M6 under its existing thresholds.
