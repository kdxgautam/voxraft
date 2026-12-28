# Voxraft Production Readiness & Deployment Assessment (M5.8)

21 December 2026. **No deployment was performed during M5.** This document summarizes security, reliability, database, and hosting readiness for the FastAPI application + separate LiveKit worker.

---

## 1. Security & Reliability Checklist

| Area | Status | Evidence / Notes |
| --- | --- | --- |
| **Credential handling** | **READY** | Provider secrets (`GNANI_API_KEY`, `OPENAI_API_KEY`, `LIVEKIT_API_SECRET`, `AUTH_SECRET_KEY`) remain server-side only. Zero secret leakage in M4 Cloud logs or M5 MLflow/benchmark scans (`CLEAN`). |
| **`SEC-01`, `SEC-02`, `SEC-03`, `SEC-06`, `REL-01`, `REL-12`** | **FIXED (0 xfails)** | All 5 M0 xfails closed plus M6 `SEC-03` (`sign-in-account:{email}:{ip}` lockout + global-first quota ordering across auth/AI/transcribe/LiveKit/legacy WS). Production refuses `GNANI_MOCK_TRANSCRIPT` (`SEC-10` residual). |
| **Structured logging & redaction (`REL-11`)** | **READY** | Every response includes `X-Request-Id` (16-hex); `401/403/413/429/5xx` emit structured JSON error logs with `/api/shared/[redacted]` and `/share/[redacted]` path redaction. `C9` sentinel scan passed across responses, headers, logs, and `dist/`. |
| **PostgreSQL & CI (`REL-06`, `REL-08`)** | **VERIFIED (live PG16 + CI job)** | All timestamp columns migrated to `BIGINT`; `create_project()` uses `SELECT ... FOR UPDATE` on PostgreSQL (`8` concurrent threads → exact `10 × 201`, `6 × 429`). Dedicated `postgres:16-alpine` service job + dataset freeze check wired into [ci.yml](../../.github/workflows/ci.yml). |
| **Project & room authorization** | **READY** | Signed worker claims bind `sessionId`, `projectId`, `room`, `identity`, `agentIdentity`, `exp`, `iat`, `iss`, `aud`. Browser rejects untrusted RPC callers and cross-project requests (`test_livekit_sessions.py`, `livekitSession.test.ts`). |
| **Session quotas & leases** | **READY** | Enforces 2 concurrent voice slots, 5 starts/day, 10 starts/hour, global cap, hard session expiry, and `visibilitychange` + interval heartbeat renewal. |
| **Resource cleanup & restart recovery** | **READY (SQLite, PG16 & Live Cloud 8/8)** | M5.2 verified on SQLite, Docker `postgres:16-alpine` (`3/3`), and **8/8 live Cloud rooms** across Proposal A (`4/4`) + Proposal B (`4/4`): **`ended`, `leases: 0`, `cloudRoomAfter: false`, `emergencyCloudCleanup: false`**, with live `cleanup_deduplicated` verified. |
| **Worker cancellation & safety** | **READY** | `cancelBySession`, `15 s` `pipelineWatchdog`, bounded Gnani stream restart (`VOXRAFT_MAX_STT_RESTARTS=1`), reload `outcome_unknown` tombstones, destructive voice edit guard, legacy fallback retained, and `src/livekitSession.test.ts` deflaked (**20/20 parallel runs passed**). |
| **PostgreSQL compatibility** | **VERIFIED (live PG16)** | Passed `backend/tests/test_postgres_integration.py` (**3/3**, `7.27 s`) against isolated Docker `postgres:16-alpine`: schema + `livekit_open_project` partial unique index, `SEC-06` rate limits, project/share CRUD, voice quotas, and full M5.2 cleanup reconciliation. |
| **AI planner evaluation & credentials** | **VERIFIED (`gpt-5.4-mini`)** | Live 26-case run succeeded (`24/36` req, `$0.020592 / $0.50`, `0` fast-path LLM calls, `0` invalid actions): **`heldout` `4/4` (`100%`)**, `0` incorrect mutations; **`dev` `16/22` (`72.73%`)** exact / `18/22` type match, `5/22` strict incorrect mutations (`2` semantically equivalent encodings, `3` genuine misses). |
| **Startup & endpointing Cloud ABBA** | **VERIFIED (`PASS`)** | Proposal A: `roomProvisionMs` `8,028 ms` mean baseline → `2,773 ms` cold / `1,726 ms` warm (`−65%` to `−78%`); `disconnectToEndedPollMs` `6.0–9.8 s` → `4.0 s`. Proposal B: `4/4` accepted, `129.524 s` room (`≤ 300 s` reconciled & `≤ 150 s` historical), `105.44 / 120.0 s` audio, `final → turn` **`−566.5 ms` p50 (`−55.2%`)**, `speechEnd → canvasPaint` **`−272.7 ms` p50**, `0%` premature/merge. |
| **Fail-closed production config & readiness** | **READY** | Refuses SQLite when `STATIC_DIR` or `K_SERVICE` is set; refuses `GNANI_MOCK_TRANSCRIPT` in production; rejects wildcard `FORWARDED_ALLOW_IPS`; validates LiveKit, cleanup, endpointing, and `VOXRAFT_ARGON2_CONCURRENCY` (`1..16`). `GET /api/ready` verifies DB connectivity (`503` on failure). |
| **M7 hardening (`SEC-07/08/09`, `REL-03/05/07`)** | **FIXED** | `MAX_SESSIONS_PER_USER=10` cap; share-link IP limit (`120/300 s`) + `private, no-store` + `noindex, nofollow`; prod strips `localhost:5173` CORS/Origin + hardened CSP; bounded Argon2id semaphore (`4`); PostgreSQL `pg_advisory_xact_lock` + incremental legacy migration; [deployment.md](../deployment.md) & `.env.example` reconciled. |
| **Containers & supply chain (`REL-08`)** | **VERIFIED** | `voxraft-app:m7-local` **`729 MB`** (`68.96 MiB` idle RSS, UID `10001`); `voxraft-worker:m7-local` **`561 MB`** (`132.5 MiB` idle RSS, UID `10001`). Weekly `.github/dependabot.yml`, secret scan, PG16 job, and worker image build in `.github/workflows/ci.yml`. Operations runbook: [runbook.md](runbook.md). |

---

## 2. Deployment Alternatives & Estimated Monthly Cost

Voxraft runs **two separate server processes**:
1. **FastAPI + static React frontend** (request-driven HTTPS + REST/WS fallback; connects to Neon Postgres).
2. **LiveKit voice worker** (`voice_agent/worker.py`, long-running outbound WebSocket to LiveKit Cloud + Gnani streaming STT).

Estimates assume light-to-moderate early production usage (~100 voice sessions/month, ~3 min avg = ~300 voice-min/month, `0` TTS, minimal planner calls), excluding variable provider fees (Gnani STT, OpenAI planner, Neon storage/compute beyond free tier, LiveKit Cloud minutes above free quota):

| Option | FastAPI Hosting | LiveKit Worker Hosting | Est. Idle Cost / mo | Est. Light Prod / mo | Drain & Cold-Start Behavior | Recommendation |
| --- | --- | --- | ---: | ---: | --- | --- |
| **A. Cloud Run + LiveKit Cloud Agents** | Google Cloud Run (`asia-south1`, `min=0`, `1 vCPU`, `512 MiB`) | LiveKit Cloud managed worker (autoscaled, co-located with LiveKit SFU) | **~$0–$5** (scale-to-zero API) | **~$5–$25** (+ provider usage) | API cold-starts ~1–3 s; worker runs close to SFU (lowest signaling latency, avoids local v1 timeout retries) | **Recommended** |
| **B. Cloud Run + Cloud Run Worker Pool** | Google Cloud Run (`min=0`) | Cloud Run Worker Pool (`min=1` for readiness) | **~$20–$40** | **~$25–$55** (+ provider usage) | Single GCP bill & Secret Manager; 10 s SIGTERM drain window requires graceful cleanup | Good GCP-only fallback |
| **C. Single VM / Fly.io** | Container on small VM (`1–2 vCPU`, `1–2 GiB`) | Co-located container (`num_idle_processes=0..1`) | **~$7–$15** | **~$10–$25** (+ provider usage) | Warm API + warm worker, predictable latency; manual OS/TLS/failover ops | Lowest fixed-cost always-on option |

*(Estimates are directional infrastructure figures only; confirm current regional pricing in GCP, LiveKit Cloud, Fly.io, and Neon before provisioning.)*

---

## 3. Production Readiness Recommendation

**Verdict: GO for M7 Production Cutover (Release Candidate Ready) — awaiting live provisioning approval.**

All M0–M7 offline, PostgreSQL 16, security, container-build, N6, live planner (`gpt-5.4-mini`), Proposal A, and Proposal B gates are **CLOSED** (`0` xfails, `8/8` Cloud rooms cleaned up without emergency deletion, legacy transport preserved as a 1-env-var rollback fallback). See [runbook.md](runbook.md) for staged cutover steps.

What remains **optional / non-blocking** before or after initial release:
1. **Proposal C — M5.3 8-prompt challenge set & multi-speaker audio** (when consented recordings for [m32_challenge_plan.json](../../evals/livekit/m32_challenge_plan.json) are ready).
2. **Optional `dev`-only live planner re-check** (approval required, `≤ 24` req / `≤ $0.05`) to measure the M6 prompt edits (`before→left`/`after→right`, edge direction/arrowhead).
3. **Optional SLM benchmark** (e.g., SIE Serverless on `dev` split only, per later decision).
4. **Live Cloud Run + LiveKit Cloud Agents provisioning** (follow [deployment.md](../deployment.md) and [runbook.md](runbook.md)). *(No live deployment performed.)*
