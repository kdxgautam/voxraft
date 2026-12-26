# M1 · Connection-only rooms

The default remains the existing browser → WebSocket relay → Gnani path, with REST fallback. The optional room mode publishes the microphone and confirms a named worker joined. No speech recognizer, synthesis, planner or action executor runs in the worker. The browser retains its canonical scene. Only one transport runs per editor. Enabling the preview replaces the speaking control with **Connect mic**.

```mermaid
sequenceDiagram
    participant B as Editor
    participant F as FastAPI
    participant D as Account DB
    participant L as LiveKit Cloud
    participant W as Local worker
    B->>F: GET /api/voice/config
    B->>F: POST sessions (cookie, projectId, requestId)
    F->>D: Verify owner, claim project and quota lease
    F->>L: Create dedicated room and named dispatch
    L->>W: Signed session binding
    W->>W: Verify job, issuer, expiry and identities
    W->>L: Join without subscriptions
    F->>D: Recheck account and project
    F-->>B: Scoped 30 s join ticket
    B->>L: Join and publish microphone
    W->>L: Set voxraft.ready after participant arrives
    L-->>B: Agent identity and readiness attribute
    loop Every 5 seconds
        B->>F: Authenticated status heartbeat
    end
    B->>B: Stop microphone and disconnect
    B->>F: DELETE session
    F->>L: Remove participant and delete room
    F->>D: Release matching lease and record outcome
```

## Local setup

From the repository root with Node 22+ and Python 3.12 available, run the following offline setup. Dependencies are pinned in the npm and two uv lockfiles.

```sh
npm ci
uv sync --project backend --python 3.12 --frozen
uv sync --project voice_agent --python 3.12 --frozen
```

Start the unchanged legacy experience with `uv run --directory backend --frozen uvicorn main:app --reload` and `npm run dev` in separate terminals. Supply your existing backend env file explicitly if you need legacy providers. LiveKit settings are optional in legacy mode.

### Configuration

Use ignored local files with restricted permissions. Set the four LIVEKIT variables identically in backend/.env and voice_agent/.env. Keep the worker environment separate from database, account and model credentials. Never use a VITE_ prefix.

| Variable | Meaning |
|---|---|
| VOXRAFT_VOICE_TRANSPORT | FastAPI only. Defaults to legacy. Set livekit for the connection preview. |
| LIVEKIT_URL | Project URL of the form wss://PROJECT.livekit.cloud |
| LIVEKIT_API_KEY | Cloud project key, server and worker only |
| LIVEKIT_API_SECRET | Matching signing secret, minimum 32 characters |
| LIVEKIT_AGENT_NAME | Explicit dispatch name, defaults to voxraft-voice, maximum 256 UTF-8 bytes |
| VOXRAFT_ENV | Optional production or development. STATIC_DIR implies production unless explicitly in local development. K_SERVICE always requires production storage. |
| AUTH_SECRET_KEY, DATABASE_URL | Required in production. Local SQLite is available without a static mount or with explicit development mode. |
| FORWARDED_ALLOW_IPS | Restrict Uvicorn to trusted proxy peers with sanitized forwarded headers. Wildcards and universal CIDRs block startup. Do not override with wildcard CLI flags. |

An authenticated browser receives a scoped participant JWT in memory. LiveKit JWTs use the project key identifier as issuer, visible in the signed payload. No raw credential pair, signing secret or server management token is sent. Treat the short-lived JWT as sensitive. Do not copy network captures into logs or bug reports.

## Contracts and recovery

All endpoints below are relative to /api/voice. No worker can retrieve project contents through these endpoints.

| Operation | Contract |
|---|---|
| GET /config | Returns only the transport. Editor loading failure exposes Retry setup. |
| POST /sessions | Authenticated projectId and UUID requestId only. Returns sessionId, room, identity, agentIdentity, url, token, expiresAt (Unix seconds). Additional fields rejected. |
| GET /sessions/{sessionId} | Owner and project checked. Returns status and expiresAt. A successful active poll refreshes heartbeat. Use no-store. |
| DELETE /sessions/{sessionId} | Owner and project checked. Repeated cleanup is safe. Returns status. Closing means cleanup is pending. |

Server states follow starting → active → closing → ended or failed. Active means provisioning succeeded. The session UUID binds a single account and project to vx-{uuid}, u-{uuid} and a-{uuid}. A partial unique index admits one open session per account and project. A second start while provisioning, a conflicting request or a closed request returns 409. An identical active retry gets the same binding within the original join window. Receipts remain for approximately 24 hours after expiration.

The shared relay quotas allow five starts per day per account, ten per hour, sixty globally per hour, and two concurrent leases per account across projects. Provision failures consume start budget. The 180 s cap includes provisioning. Credentials are validated at startup when enabled. Provisioning has a 15 s deadline. The signed dispatch uses HS256, issuer voxraft, audience voxraft-worker, iat and exp, with no user email or diagram text. Both the job request and execution validate the binding. The worker has a 30 s participant wait and leaves at the signed expiry.

The editor follows idle → connecting → connected → worker ready, optionally reconnecting, then disconnecting → disconnected or failed. It verifies the room and local identity. Worker ready requires successful microphone publication and a matching agent participant with voxraft.ready equal to the session UUID. The connect timeout is 30 s and reconnect timeout 20 s. Polling failures stop the session after three transient errors. Explicit denial ends it immediately. Retry starts a fresh session. The preview never displays Listening.

Unmount, project switch and pagehide stop the browser session. A late receipt is released and a late microphone grant is stopped. Logout and password changes mark all LiveKit sessions for that account closing. Project deletion revokes its sessions. A five-second sweep checks for missing projects, expired leases, closing sessions and 35 s of missed heartbeats. Cloud removal and deletion are retried on failure. The lease token protects a reused slot. A never-joined bearer may remain usable until its original 30 s TTL. It cannot dispatch another worker. Validate revocation on Cloud before rollout. The sweep requires a running API process with scheduled CPU. A production serverless deployment will need independently reliable cleanup.

M3 reserves command IDs, scene revisions, request receipts and caller verification. M1 grants microphone publication only, with no subscription, data publishing, participant metadata updates or canvas RPC.

## Observability and real smoke test

The approved `voiceai` Cloud project passed two connection-only smoke sessions on 19 December 2026. The browser published a synthetic microphone, the named local worker joined and signaled readiness, and Disconnect removed the room and lease. Both runs finished within 18 seconds of local wall time. See [measured timings, usage and limitations](m1-evaluation.md#livekit-cloud-smoke-19-december-2026).

For a repeat using local LiveKit CLI credentials, set `PLAYWRIGHT_CORE_DIR` to a directory containing `node_modules/playwright-core`, build the frontend, and run `backend/.venv/bin/python evals/livekit/cloud_smoke.py PROJECT_NAME` from the repository root. The harness starts local backend and worker processes with a temporary SQLite database, uses a fake browser microphone, and enforces a 170-second local timeout before emergency room cleanup. Keep the test project separate from production.

Local workers and browsers may consume WebRTC participant minutes and transfer. One 180 s session with two participants represents up to roughly six connected participant-minutes before rounding or reconnects. Check [Cloud pricing](https://livekit.io/pricing/) and remaining plan allowance before a future run. No LiveKit Inference or external model is requested.

1. Set the variables above and enable livekit in backend/.env. Use a fresh local database and an isolated Cloud project without automatic agents.
2. In three terminals at the repository root run the commands below.
3. Open http://localhost:5173, sign in, create or open an owned project and choose Connect mic. Permit microphone access. Confirm the browser shows Connected, then Worker ready with transcription off.
4. In the Cloud room inspector verify the vx room has exactly the corresponding u and a participants. Confirm only the browser publishes a microphone track. Compare the UUID with the API session_created, agent_dispatched, token_issued and worker.ready events. Confirm no transcript or diagram action.
5. Browser console voice.livekit events use performance.now elapsedMs from start. Record the first CONNECTED and first WORKER_READY separately. Readiness includes microphone permission time. The worker records its own monotonic elapsed_ms. Never subtract clocks across processes.
6. Choose Disconnect. Confirm the microphone indicator clears, DELETE ends the session, the worker reports cleanup_complete and Cloud removes the room. Check the API cleanup_complete event and zero remaining voice leases for this test account. Repeat with a closed tab and allow heartbeat grace plus a sweep and network time.
7. For a failure, retain only correlation ID, event names, state, timing and sanitized error type. Do not retain JWTs, raw audio or credentials.

```sh
uv run --directory backend --frozen --env-file .env uvicorn main:app --host 127.0.0.1 --port 8000
uv run --project voice_agent --frozen --env-file voice_agent/.env python voice_agent/worker.py start
npm run dev
```

## Rollback

Disconnect active previews, leave FastAPI running until cleanup completes, verify no open rooms, then stop the worker. Set VOXRAFT_VOICE_TRANSPORT=legacy, restart FastAPI and reload editors. Preserve session rows for diagnostics. If Cloud was unavailable, reconcile outstanding closing rooms with the same project credentials before disabling the sweep. No scene migration is needed.

References include [token grants](https://docs.livekit.io/frontends/reference/tokens-grants/), [explicit dispatch](https://docs.livekit.io/agents/server/agent-dispatch/), [room lifecycle](https://docs.livekit.io/intro/basics/connect/) and [worker setup](../../voice_agent/README.md).
