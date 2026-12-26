# Voxraft Production Readiness & Deployment Assessment (M5.8)

21 December 2026. **No deployment was performed during M5.** This document summarizes security, reliability, database, and hosting readiness for the FastAPI application + separate LiveKit worker.

---

## 1. Security & Reliability Checklist

| Area | Status | Evidence / Notes |
| --- | --- | --- |
| **Credential handling** | **READY** | Provider secrets (`GNANI_API_KEY`, `OPENAI_API_KEY`, `LIVEKIT_API_SECRET`, `AUTH_SECRET_KEY`) remain server-side only. Zero secret leakage in M4 Cloud logs or M5 MLflow/benchmark scans (`CLEAN`). |
| **`SEC-06` (`change-password` rate limit)** | **FIXED (0 xfails)** | Added per-IP (`20 / 300 s`) and per-user (`10 / 300 s`) rate limits **before** password verification in [backend/auth.py](../../backend/auth.py). Removed `@pytest.mark.xfail` from `test_change_password_is_rate_limited`; verified by `test_sec06_change_password_rate_limits_user_and_ip`. |
| **Project & room authorization** | **READY** | Signed worker claims bind `sessionId`, `projectId`, `room`, `identity`, `agentIdentity`, `exp`, `iat`, `iss`, `aud`. Browser rejects untrusted RPC callers and cross-project requests (`test_livekit_sessions.py`, `livekitSession.test.ts`). |
| **Session quotas & leases** | **READY** | Enforces 2 concurrent voice slots, 5 starts/day, 10 starts/hour, global cap, hard session expiry, and `visibilitychange` + interval heartbeat renewal. |
| **Resource cleanup & restart recovery** | **READY (SQLite, PG16 & Live Cloud 8/8)** | M5.2 verified on SQLite, Docker `postgres:16-alpine` (`3/3`), and **8/8 live Cloud rooms** across Proposal A (`4/4`) + Proposal B (`4/4`): **`ended`, `leases: 0`, `cloudRoomAfter: false`, `emergencyCloudCleanup: false`**, with live `cleanup_deduplicated` verified. |
| **Worker cancellation & safety** | **READY** | `cancelBySession`, `15 s` `pipelineWatchdog`, bounded Gnani stream restart (`VOXRAFT_MAX_STT_RESTARTS=1`), reload `outcome_unknown` tombstones, destructive voice edit guard, legacy fallback retained, and `src/livekitSession.test.ts` deflaked (**20/20 parallel runs passed**). |
| **PostgreSQL compatibility** | **VERIFIED (live PG16)** | Passed `backend/tests/test_postgres_integration.py` (**3/3**, `7.27 s`) against isolated Docker `postgres:16-alpine`: schema + `livekit_open_project` partial unique index, `SEC-06` rate limits, project/share CRUD, voice quotas, and full M5.2 cleanup reconciliation. |
| **AI planner evaluation & credentials** | **VERIFIED (`gpt-5.4-mini`)** | Live 26-case run succeeded (`24/36` req, `$0.020592 / $0.50`, `0` fast-path LLM calls, `0` invalid actions): **`heldout` `4/4` (`100%`)**, `0` incorrect mutations; **`dev` `16/22` (`72.73%`)** exact / `18/22` type match, `5/22` strict incorrect mutations (`2` semantically equivalent encodings, `3` genuine misses). |
| **Startup & endpointing Cloud ABBA** | **VERIFIED (`PASS`)** | Proposal A: `roomProvisionMs` `8,028 ms` mean baseline → `2,773 ms` cold / `1,726 ms` warm (`−65%` to `−78%`); `disconnectToEndedPollMs` `6.0–9.8 s` → `4.0 s`. Proposal B: `4/4` accepted, `129.524 s` room (`≤ 300 s` reconciled & `≤ 150 s` historical), `105.44 / 120.0 s` audio, `final → turn` **`−566.5 ms` p50 (`−55.2%`)**, `speechEnd → canvasPaint` **`−272.7 ms` p50**, `0%` premature/merge. |
| **Fail-closed production config** | **READY** | Refuses SQLite when `STATIC_DIR` or managed runtime (`K_SERVICE`) is set; rejects wildcard `FORWARDED_ALLOW_IPS`; validates LiveKit URL/key/secret, timeout/retry/backoff bounds, endpointing strategy, and `VOXRAFT_WORKER_SINGLE_PEER_CONNECTION`. |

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

**Verdict: Conditional GO for M6 Release-Candidate Testing — NOT yet approved for public production rollout.**

What is **closed now**:
- `src/livekitSession.test.ts` deflaked (**20/20 parallel runs**, full Vitest **293/293 passed**).
- Live PostgreSQL 16 integration verified (**3/3 passed** on isolated `postgres:16-alpine`, incl. `SEC-06`, partial unique index, and M5.2 cleanup reconciliation without emergency deletion).
- **26-case live `gpt-5.4-mini` planner eval COMPLETE** (`24/36` req, `$0.020592 / $0.50`, `0` fast-path LLM calls, `0` invalid actions, `heldout` `4/4`).
- **Proposal A startup & cleanup ABBA PASS** (`4/4` clean without emergency delete, `roomProvisionMs` `−65%` to `−78%`, `cleanup_deduplicated` verified live).
- **Proposal B 4-room ABBA endpointing PASS** (`4/4` accepted, `16/16` actions, `129.524 s` room, `105.44 s` audio, `final → turn` `−566.5 ms` p50, `0%` premature/merge).
- **N6 PASS** (`45.2 / 61.3 ms` vs historical `48.3 / 67.1 ms`), **`0` xfails**, **9** sanitized runs in local MLflow (`CLEAN`).
- Legacy voice transport remains available as an immediate fallback.

What **remains before public production cutover**:
1. **Proposal C — M5.3 8-prompt challenge set & multi-speaker audio** (pending consented recordings for [m32_challenge_plan.json](../../evals/livekit/m32_challenge_plan.json) + additional speakers).
2. **Optional dev-split planner follow-ups (no held-out tuning):** review `"before"` spatial direction (`cmd-spatial-001`), compound edge direction/arrowhead (`cmd-compound-001`), undecided `intent_agent` interception (`cmd-compound-005`), and the known regex-fallback gap (`cmd-creation_multi-002`).
3. **Production hosting recommendation:** deploy worker co-located on LiveKit Cloud Agents (to avoid local-network v1/v0 signaling timeout retries seen in Proposals A & B) with `VOXRAFT_LIVEKIT_POOL_HTTP=1`, `VOXRAFT_LIVEKIT_FORCE_IPV4=1`, and `VOXRAFT_ENDPOINT_STRATEGY=adaptive`. *(No deployment performed; M6 not started.)*
