# Deploy Voxraft (M7 Production Guide)

Voxraft runs as **two separate server processes**:

1. **FastAPI + static React frontend (`Dockerfile`)** on **Google Cloud Run** (`asia-south1`, HTTPS single origin, scale-to-zero). Serves `/api/plan`, `/api/transcribe`, `/api/voice/stream` (legacy fallback), `/api/voice/sessions` (LiveKit), `/api/health`, `/api/ready`, and the compiled React SPA. FFmpeg is included for recorded-audio transcription.
2. **LiveKit voice worker (`voice_agent/Dockerfile`)** on **LiveKit Cloud Agents** *(recommended)* so the worker runs co-located with the LiveKit SFU (eliminating the local-network v1/v0 signaling timeout retries observed in M4/M5 Cloud verification). Alternative options: Cloud Run Worker Pool or small VM/Fly.io (see [readiness.md](livekit/readiness.md)).

**Current status:** Deployment preparation, container builds, security hardening, CI gates, and operations runbook ([livekit/runbook.md](livekit/runbook.md)) are complete. **No production host has been provisioned yet.**

---

## 1. Measured Container Footprint (Local Docker Verification)

| Image | Build Context | Image Size | Non-root UID | Idle Memory (RSS) | Sizing Recommendation |
| --- | --- | ---: | ---: | ---: | --- |
| `voxraft-app` | Root `Dockerfile` | **`729 MB`** | `10001` | **`68.96 MiB`** | `512 MiB` min (`~325 MiB` peak with `VOXRAFT_ARGON2_CONCURRENCY=4`) or `1 GiB` for extra margin |
| `voxraft-worker` | `voice_agent/Dockerfile` | **`561 MB`** | `10001` | **`132.5 MiB`** | `512 MiB–1 GiB` per worker process (`VOXRAFT_WORKER_IDLE_PROCESSES=0` default) |

Local SQLite is for development only. Production refuses to boot without `DATABASE_URL`, `AUTH_SECRET_KEY`, or if `GNANI_MOCK_TRANSCRIPT` or wildcard `FORWARDED_ALLOW_IPS` is set.

---

## 2. One-Time Google Cloud & Secret Manager Setup

In project `voxraft-production`:

1. Enable Cloud Run Admin, Cloud Build, Artifact Registry, and Secret Manager APIs.
2. Create service account `voxraft-runner` without a downloaded key.
3. Grant **Secret Manager Secret Accessor** on pinned numeric versions of:
   - `AUTH_SECRET_KEY` (≥ 32 chars)
   - `DATABASE_URL` (Neon pooled URL for app traffic)
   - `DATABASE_URL_UNPOOLED` (Neon direct URL for schema init with advisory locks)
   - `GNANI_API_KEY`
   - `OPENAI_API_KEY`
   - `LIVEKIT_URL` (`wss://<project>.livekit.cloud`)
   - `LIVEKIT_API_KEY`
   - `LIVEKIT_API_SECRET` (≥ 32 chars; shared with worker)
4. Connect `kdxgautam/voxraft` through Cloud Build, branch `^main$`, building `/Dockerfile`, and switch the generated trigger to **Manual invocation** so releases only run after GitHub CI passes.

Never store provider keys in Git, ordinary environment variables, or `VITE_`-prefixed variables. Leave `GNANI_MOCK_TRANSCRIPT` **unset** in production.

---

## 3. Cloud Run Service Settings (FastAPI + Frontend)

Service `voxraft` in `asia-south1`, public unauthenticated HTTPS access, request-based billing:

| Setting | Value |
| --- | --- |
| Runtime service account | `voxraft-runner` |
| Container port | `8080` *(image defaults to `PORT=8000` locally and honors injected `PORT` on Cloud Run)* |
| CPU | `1` |
| Memory | `512 MiB` (minimum; `1 GiB` recommended if expecting concurrent bursts) |
| Request timeout | `360 seconds` |
| Maximum concurrency | `40` |
| Minimum / Maximum instances | `0` / `2` |
| Session affinity | Enabled (best effort for legacy WS fallback) |

Ordinary environment variables:

| Variable | Recommended Value |
| --- | --- |
| `FORWARDED_ALLOW_IPS` | Explicit trusted ingress IPs only (wildcards block startup) |
| `VOICE_ALLOWED_ORIGINS` | Exact `https://…run.app` origin (comma-separated, no trailing slash) |
| `VOXRAFT_VOICE_TRANSPORT` | `livekit` *(keep `legacy` ready for instant 1-env-var rollback during release 1)* |
| `VOXRAFT_SPEECH_MODE` | `gnani` *(must match worker)* |
| `VOXRAFT_LIVEKIT_MUTATIONS` | `1` *(must match worker)* |
| `VOXRAFT_LIVEKIT_POOL_HTTP` | `1` |
| `VOXRAFT_LIVEKIT_FORCE_IPV4` | `1` |
| `VOXRAFT_LIVEKIT_API_TIMEOUT_SECONDS` | `12.0` |
| `VOXRAFT_LIVEKIT_CLEANUP_ATTEMPTS` | `3` |
| `VOXRAFT_LIVEKIT_CLEANUP_BACKOFF_MS` | `250` |
| `VOXRAFT_ARGON2_CONCURRENCY` | `4` *(bounds concurrent Argon2id hashes inside container memory)* |
| `GNANI_LANGUAGE` | `en-IN` |
| `GNANI_MODEL` / `GNANI_STREAM_MODEL` | `prisma-v3.0` |

See [voice_agent/README.md](../voice_agent/README.md) and [livekit/runbook.md](livekit/runbook.md) for the LiveKit worker deployment environment and staged cutover order.

---

## 4. Quotas, Limits & Security Defaults (`REL-07`)

- **Body size limits (enforced before parsing):** `3.5 MB` general `/api/`, `16 KB` public auth & `/api/voice/*`, `16 MB` authenticated `/api/transcribe`.
- **Auth & session caps:** `10` active sessions per user (oldest pruned); `sign-up` `5/hr` per IP & `100/hr` global; `sign-in` `10/5 min` per `(email, ip)`, `30/5 min` per IP, `300/5 min` global; `change-password` `10/5 min` per user & `20/5 min` per IP.
- **Diagrams & sharing:** **`10` diagrams per account** (`PROJECT_LIMIT = 10`, serialized with `SELECT ... FOR UPDATE` on PostgreSQL); share links rate-limited (`120/5 min` per IP) with `Cache-Control: private, no-store` and `X-Robots-Tag: noindex, nofollow`.
- **AI & planner quotas (global checked first):** `20/day` & `60/hr` per account; `200/day` & `300/hr` global. Local deterministic parser commands do not consume AI quota (only `600/hr` diagram command limit).
- **Voice quotas (shared across LiveKit and legacy WS):** **`5` starts/day**, **`10` starts/hr**, **`2` concurrent slots**, **`180 s` (`3 min`) max per session** (`VOICE_SESSION_SECONDS = 180`), `60/hr` global.
- **REST transcription:** `60/hr` per account, `300/hr` global.
- **Security headers & logging:** `HSTS` (HTTPS), `X-Content-Type-Options: nosniff`, `Referrer-Policy`, `Permissions-Policy`, hardened CSP (`base-uri 'self'; object-src 'none'; form-action 'self'; frame-ancestors 'none'`), `X-Request-Id`, and redacted JSON error logs on `401/403/413/429/5xx`. Production rejects `http://localhost:5173` CORS/Origin writes and refuses `GNANI_MOCK_TRANSCRIPT`.

---

## 5. CI, Supply Chain & Release Flow

GitHub Actions (`.github/workflows/ci.yml`) runs **4 required jobs** on every push/PR to `main`, plus weekly **Dependabot** updates (`.github/dependabot.yml`) across `npm`, `uv` (`backend` & `voice_agent`), `docker` (`/` & `/voice_agent`), and `github-actions`:

1. **Frontend checks:** `npm ci`, `typecheck`, `test`, `build`.
2. **Backend checks:** frozen `uv` backend + `evals/livekit` pytest, frozen dataset integrity (`freeze.py`, `eval_baseline.py validate`), isolated `voice_agent` pytest, cross-env dispatch verification, and repo secret pattern scan.
3. **PostgreSQL 16 integration:** live `postgres:16-alpine` service container running `tests/test_postgres_integration.py` (schema, `BIGINT`, advisory locks, partial unique index, concurrent `PROJECT_LIMIT`, `SEC-06`, M5.2 cleanup reconciliation).
4. **Container build:** builds root `Dockerfile` (probing `/api/health` + `/api/ready`) and `voice_agent/Dockerfile` (verifying imports & defaults).

---

## 6. Local Production Container Check

```bash
docker build -t voxraft-app .
docker run --rm -p 127.0.0.1:8000:8000 \
  -e VOXRAFT_ENV=development \
  -e AUTH_SECRET_KEY=replace-with-a-random-secret-at-least-32-characters \
  voxraft-app
```

- `GET http://127.0.0.1:8000/api/health` → `{"status":"ok"}`
- `GET http://127.0.0.1:8000/api/ready` → `{"status":"ok","database":"sqlite","voiceTransport":"legacy"}` (returns `postgres` + `livekit` in production; `503` if DB is unreachable).

For cutover, rollback, drain behavior, secret rotation, and incident triage, follow [livekit/runbook.md](livekit/runbook.md).
