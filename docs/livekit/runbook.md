# Voxraft Production Operations Runbook (M7)

26 December 2026. This runbook covers staged production cutover, instant rollback, graceful draining, secret rotation, and incident triage for the two-process Voxraft architecture (**Google Cloud Run** for FastAPI + React SPA, **LiveKit Cloud Agents** recommended for `voice_agent/`).

---

## 1. Pre-Release Checklist

All gates below must be green on the release commit before running a manual deployment trigger:

| Gate | Requirement | Command / Evidence |
| --- | --- | --- |
| **CI** | All 4 GitHub Actions jobs pass (`frontend`, `backend`, `postgres`, `container` incl. worker image & secret scan) | `.github/workflows/ci.yml` |
| **N1–N4** | Zero TS errors, all Vitest/pytest/worker tests green, `0` xfails, frozen dataset & corpus valid | `npm run typecheck && npx vitest run && npm run build`; `freeze.py`; `audio-check` |
| **N6** | Local command path within historical `48.3 / 67.1 ms` | `evals/browser-e2e/text-latency.mjs` (passed at `45.2 / 61.3 ms`) |
| **C1–C10** | Revision/idempotency/auth/cleanup/sentinel scan clean | `test_m6_hardening.py`, `test_m7_deployment.py`, `test_m5_reliability.py` |
| **PG16** | Live PostgreSQL 16 integration suite green (`BIGINT`, partial unique index, `FOR UPDATE` limit, advisory lock, M5.2 cleanup) | `backend/tests/test_postgres_integration.py` |
| **Live Cloud** | Proposal A (`4/4` clean teardown) and Proposal B (`4/4` accepted, `adaptive` default) passed | `evals/results/m5-benchmarks/` |

---

## 2. Staged Cutover Order

1. **Neon Postgres & Secret Manager:**
   - Ensure `AUTH_SECRET_KEY` (≥ 32 chars), `DATABASE_URL` (pooled), `DATABASE_URL_UNPOOLED` (direct), `GNANI_API_KEY`, `OPENAI_API_KEY`, `LIVEKIT_URL`, `LIVEKIT_API_KEY`, and `LIVEKIT_API_SECRET` (≥ 32 chars) are stored as pinned numeric versions in Secret Manager.
   - Leave `GNANI_MOCK_TRANSCRIPT` **unset** (production startup refuses to boot if set).
2. **Deploy LiveKit worker (`voice_agent/Dockerfile`) first:**
   - Deploy to **LiveKit Cloud Agents** (recommended so the worker sits co-located with the SFU and avoids local-network v1/v0 signaling timeout retries).
   - Required worker env: `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`, `LIVEKIT_AGENT_NAME=voxraft-voice`, `VOXRAFT_SPEECH_MODE=gnani`, `VOXRAFT_LIVEKIT_MUTATIONS=1`, `GNANI_API_KEY`, `GNANI_STT_LANGUAGE=en-IN`, `VOXRAFT_STT_ADAPTATION=keyterms_topic`, `VOXRAFT_ENDPOINT_STRATEGY=adaptive`, `VOXRAFT_WORKER_IDLE_PROCESSES=0` (raise to `1` only after measuring traffic & cost).
   - Confirm the worker registers with LiveKit Cloud under `voxraft-voice`.
3. **Deploy Cloud Run API revision (`Dockerfile`):**
   - Start with `VOXRAFT_VOICE_TRANSPORT=legacy` on the very first boot if verifying web/auth/DB independently, then roll out a revision with:
     - `VOXRAFT_VOICE_TRANSPORT=livekit`
     - `VOXRAFT_SPEECH_MODE=gnani`
     - `VOXRAFT_LIVEKIT_MUTATIONS=1`
     - `VOXRAFT_LIVEKIT_POOL_HTTP=1`
     - `VOXRAFT_LIVEKIT_FORCE_IPV4=1`
     - `VOXRAFT_LIVEKIT_API_TIMEOUT_SECONDS=12.0`
     - `VOXRAFT_LIVEKIT_CLEANUP_ATTEMPTS=3`
     - `VOXRAFT_LIVEKIT_CLEANUP_BACKOFF_MS=250`
     - `VOXRAFT_ARGON2_CONCURRENCY=4`
     - `VOICE_ALLOWED_ORIGINS=https://<exact-service-origin>`
     - `FORWARDED_ALLOW_IPS=<explicit-trusted-proxy-ips>` (wildcards block startup)
4. **Post-cutover smoke:**
   - `GET /api/health` → `{"status":"ok"}`.
   - `GET /api/ready` → `{"status":"ok","database":"postgres","voiceTransport":"livekit"}`.
   - Sign in, run one typed command + Undo, start one voice session, speak one simple command (`Add Redis`), verify persistence and clean disconnect (`leases: 0`).

---

## 3. Instant Rollback Procedure

**Keep `VOXRAFT_VOICE_TRANSPORT=legacy` available for at least one full production release.**

- **Fast voice rollback (no code revert):** Update `VOXRAFT_VOICE_TRANSPORT=legacy` on Cloud Run (keeping `VOXRAFT_LIVEKIT_MUTATIONS=0` if disabling LiveKit fully) and shift traffic to the new revision. Active LiveKit sessions expire/drain cleanly within `180 s` max lifetime (and rooms carry `empty_timeout=35`, `departure_timeout=15`).
- **Full revision rollback:** Shift 100% traffic back to the previous pinned Cloud Run revision in Console / `gcloud run services update-traffic`.
- **Database safety:** Schema migrations are additive (`CREATE TABLE IF NOT EXISTS`, `BIGINT` timestamps, incremental legacy migration), so rolling back the app revision requires no destructive DB rollback.
- **Retiring legacy:** Requires a separate explicit decision after one clean production release cycle.

---

## 4. Graceful Drain & Rollout Behavior (`R4`)

- **Cloud Run API:** Sends `SIGTERM` followed by `SIGKILL` after `10 s`. In-flight `/api/voice/sessions` cleanup relies on M5.2 durable `closing` state; the next booting instance runs `livekit_sessions.reconcile_startup()` automatically to clear any `closing` rows, expired sessions, or orphaned leases.
- **LiveKit Cloud Agents worker:** On rollout/SIGTERM, the worker stops accepting new jobs and drains active sessions cleanly. If a worker drops mid-session, the browser triggers its `15 s` `pipelineWatchdog` / disconnect UX and preserves canonical local scene state (with `outcome_unknown` reload tombstones preventing duplicate mutations).
- **HTTP/WS fallback:** Clients can continue editing via typed commands or legacy relay transport whenever LiveKit is disabled or unavailable.

---

## 5. Secret Rotation Procedures

Always pin numeric Secret Manager versions so rotation happens via explicit revision rollout:

| Secret | Rotation steps | Impact |
| --- | --- | --- |
| `OPENAI_API_KEY` | Create new key → add new Secret Manager version → deploy new Cloud Run revision → verify 1 complex command → revoke old key. | Zero downtime; deterministic fast path unaffected. |
| `GNANI_API_KEY` | Add new version → update worker secret + Cloud Run secret (for REST fallback) → redeploy worker & API → revoke old key. | Existing audio streams finish before drain. |
| `LIVEKIT_API_SECRET` | Update **both** Cloud Run and worker together (must match for HS256 dispatch claims; `≥ 32` chars). Drain active rooms first during a brief maintenance window. | Mismatched secrets reject dispatches fail-closed. |
| `AUTH_SECRET_KEY` | Add new version (`≥ 32` chars) → deploy API revision. | Invalidates existing browser cookies (users sign in again). |
| `DATABASE_URL` / `_UNPOOLED` | Rotate Neon password → update both secrets → roll out API revision → confirm `GET /api/ready` returns `200`. | Brief reconnect during rollout. |

---

## 6. Incident Triage

| Symptom / Log Event | Meaning | Action |
| --- | --- | --- |
| `http.error` (`status: 503` on `/api/ready`) | Database unreachable or misconfigured | Check Neon status, `DATABASE_URL`, and `X-Request-Id` logs. |
| `http.error` (`status: 429`) | Rate limit or quota hit (`ai-day`, `voice-day`, `sign-in-account`, `shared-ip`) | Confirm whether abuse or legitimate cap; global buckets protect per-user buckets (`SEC-03`). |
| `cleanup_pending` | LiveKit Cloud deletion timed out after `3` retries | Check LiveKit Cloud status; periodic `5 s` reaper retries automatically and checks `list_rooms` before releasing leases. |
| `worker.connection_failed` / signaling timeout | Network/signaling timeout between worker and SFU | Prefer LiveKit Cloud Agents co-location; verify `VOXRAFT_WORKER_SINGLE_PEER_CONNECTION` (`auto` \| `false`). |
| `http.error` (`status: 502` on `/api/plan`) | OpenAI/planner upstream error or expired key | Check `OPENAI_API_KEY` validity & billing; deterministic edits continue working without the LLM. |
| Startup crash: `GNANI_MOCK_TRANSCRIPT` / `DATABASE_URL` / `FORWARDED_ALLOW_IPS` | Fail-closed production guard triggered | Fix env config — never bypass production guards. |
