# Reliability and security audit (M0.5)

Scope: transcript handling, queueing, cancellation, reconnection, fallback, project switching, stale state, duplicate application, authentication and authorization, credentials, quotas, and cross-account leakage. Method: code reading by three read-only passes, then reproduction by tests added in M0 where practical. Evidence labels are defined in [README.md](README.md). A finding marked **REPRODUCED** has a test that demonstrates it.

No application code was changed to fix any finding. The reproductions are `xfail(strict=True)` tests: when a milestone fixes the gap, the unexpected pass fails the suite and tells the author to remove the marker and update this document.

> **M7 status update (26 December 2026):** Remaining audit items **`SEC-07`** (session cap `10`), **`SEC-08`** (share-link rate limit + `no-store`/`noindex`), **`SEC-09`** (prod CORS/Origin + hardened CSP), **`REL-03`** (bounded Argon2id semaphore `4`), **`REL-05`** (PostgreSQL `pg_advisory_xact_lock` + incremental legacy migration), **`REL-07`** (reconciled `docs/deployment.md` & `.env.example`), **`REL-08`** (`dependabot.yml`, secret scan, worker Docker CI), and **`REL-01` readiness probe** (`GET /api/ready`) are all **FIXED**. See [runbook.md](runbook.md) and [readiness.md](readiness.md).
>
> **M6 status update (26 December 2026):** All 5 original M0 strict xfails (`SEC-01`, `SEC-02`, `SEC-06`, `REL-01`, `REL-12`) are **FIXED** (`0` xfails remaining). M6 also closed **`SEC-03`** (IP-bound sign-in lockout + global-first quota ordering), **`SEC-10` residual** (prod refuses `GNANI_MOCK_TRANSCRIPT`), **`REL-06`** (`BIGINT` timestamps + PostgreSQL `SELECT ... FOR UPDATE` project limit + CI `postgres:16-alpine` job), **`REL-11`** (`X-Request-Id` + redacted structured JSON error logs), **`REL-08` (partial)** (CI dataset freeze + PG16 job), and **`C9`** (sentinel secret scan). See [m6-hardening.md](m6-hardening.md). The original M0 table below is kept for historical reference.

## 1. Summary

| ID | Title | Severity | Evidence | Milestone | Regression test |
| --- | --- | --- | --- | --- | --- |
| SEC-01 | Request bodies are buffered before authentication | High | REPRODUCED | M7 (pattern adopted in M1) | `test_unauthenticated_upload_is_rejected_before_the_body_is_buffered` (xfail) |
| REL-01 | Production boot silently falls back to ephemeral SQLite | High | REPRODUCED | M1 and M7 | `test_production_boot_requires_a_database_url` (xfail) |
| SEC-02 | IP-keyed limits are spoofable with `FORWARDED_ALLOW_IPS=*` | Medium | REPRODUCED against uvicorn's middleware | M7 (M1 for the token endpoint) | `test_forwarded_for_cannot_bypass_the_signup_ip_limit` (xfail) |
| SEC-03 | Global and per-email buckets allow targeted lockout and budget exhaustion | Medium | VERIFIED by reading | M1, M6 | none |
| SEC-04 | No audio pacing or audio-seconds cap in the relay | Medium | VERIFIED by reading; Gnani billing ASSUMED | M2 | none |
| SEC-05 | Planner prompt size and cost amplification | Medium | VERIFIED by reading | M3, M4 | none |
| RC-01 | Stale plan results are dropped, not rebased; no scene revision exists | Medium | VERIFIED | M3 | `M0 scene identity and staleness` (vitest) |
| RC-02 | Replayed actions are not idempotent (no ID on `ADD_NODE`, no-op edits still create history) | Medium | REPRODUCED | M3 | `M0 duplicate action application` (vitest) |
| RC-03 | Typed commands bypass the serial queue and cannot be cancelled | Medium | VERIFIED | M3 | none |
| RC-04 | Uncommitted canvas edits are invisible to the planner | Medium | VERIFIED by reading; overwrite ASSUMED | M3 | none |
| REL-02 | Blocking DB calls inside async handlers, one new connection per call | Medium | VERIFIED by reading; latency ASSUMED | M2 | none |
| REL-04 | Cloud Run constraints for sockets and a future worker | Medium | VERIFIED against Google docs | M1 decision, M7 | none |
| REL-06 | SQLite and PostgreSQL parity is untested | Medium | VERIFIED coverage gap | M6 | none |
| REL-09 | `GET /api/projects` deletes empty drafts and builds large previews | Medium | VERIFIED | M3 | none |
| REL-10 | Last-write-wins project saves; no idempotency anywhere | Medium | VERIFIED | M3, M5 | none |
| REL-11 | No application logging or audit trail | Medium | VERIFIED | M6, M7 | none |
| REL-03 | Argon2 memory times thread concurrency against 512 MiB | Medium | ASSUMED (library defaults) | M7 | none |
| SEC-06 | `change-password` has no rate limit | Low | REPRODUCED | M7 | `test_change_password_is_rate_limited` (xfail) |
| REL-12 | Voice lease can leak on an early socket failure | Low | REPRODUCED | M5 | `test_voice_lease_is_released_when_the_socket_dies_early` (xfail) |
| SEC-07 | Session lifecycle gaps (no idle timeout, no cap, sign-out does not close open sockets) | Low | VERIFIED | M1 | partly in `test_expired_revoked_and_mis_scoped_sessions_are_rejected` |
| SEC-08 | Share link hardening (plaintext token, URL in logs, no rate limit, whole objects returned) | Low | VERIFIED | M7 | `test_share_view_is_anonymous_read_only_and_minimal` pins the current shape |
| SEC-09 | CSP, CORS and cross-site GET side effects | Low | VERIFIED | M7 | none |
| REL-05 | `init_db` runs on every cold start and scans legacy data | Low | VERIFIED | M7 | none |
| REL-07 | Documentation drift (voice limit, diagram limit, port, daily quotas) | Low | VERIFIED | M7 | none |
| REL-08 | CI supply chain: pinned actions, but no dependency, container or secret scanning | Low | VERIFIED | M6, M7 | none |
| RC-05 | Fragment merge records only the second segment ID | Low | VERIFIED by reading | M2 | none |
| RC-06 | Stale closures in voice callbacks; late title write into another project | Low | VERIFIED by reading | M3 | none |
| SEC-10 | Provider credentials are server-side only | Info (positive) | VERIFIED | M1 (extend to LiveKit keys) | `test_voice_websocket_requires_session_and_allowed_origin` |
| SEC-11 | Secret-bearing files are git-ignored and untracked | Info (positive) | VERIFIED | M7 | none |
| SEC-12 | WebSocket auth and origin are fail-closed | Info (positive) | VERIFIED | M1 (mirror in token endpoint) | same test |

## 2. Coverage of the requested topics

| Topic | Findings | State today |
| --- | --- | --- |
| Transcript deduplication | RC-05, SEC-04; architecture-audit section 4 | ID-based and text-window dedup work; IDs include a reconnect generation. Replay after a relay restart is not observable |
| Serial queue behavior | RC-03 | Serial for voice only |
| Cancellation and cleanup | architecture-audit section 5, REL-12 | Voice cleanup is thorough (`voiceSession.test.ts`); typed requests and some paths are not cancelled |
| WebSocket reconnection | architecture-audit 3.8 | Client retries twice, then REST. A reconnect starts a new relay session and consumes quota |
| Streaming-to-REST fallback | architecture-audit 3.8, REL-02 | One-way per session; REST uploads serialized |
| Session termination | SEC-07, REL-12 | Open sockets survive sign-out until the 180 second deadline |
| Project switching | RC-06, architecture-audit 3.9 | Unmount stops voice; late rename writes the wrong title; dashboard back can delete a project whose snapshot was empty at click time |
| Stale scene snapshots | RC-01 | Identity check in nine places; no revision |
| Manual edits during planning | RC-01, RC-04 | A manual commit drops the plan; uncommitted edits are invisible |
| Duplicate action application | RC-02 | Not idempotent without an explicit node ID |
| Authentication and project authorization | SEC-07, SEC-08; tests | Cross-account project and share access returns 404 (REPRODUCED as a passing test) |
| Provider credential isolation | SEC-10 | Server-side only; no logging at all |
| Rate limits and quotas | SEC-02, SEC-03, SEC-06, REL-02 | DB-backed and shared across instances; spoofable by IP; charged even on deterministic paths for review, layout, visual and generate |
| Cross-account or cross-project state leakage | SEC-08, and the State bullet under positive controls | No module-level per-user state in the backend; frontend storage is namespaced by account and project. Gap: account storage is cleared only when the sign-out request succeeds, not on session expiry or a 401 |

## 3. Findings

### High

#### SEC-01 · Request bodies are buffered before authentication

- **Evidence.** `RequestSizeLimitMiddleware` (`main.py:42-67`) accumulates up to 16 MB (`/api/transcribe`) or 3.5 MB (everything else under `/api/`) into a `bytearray` before routing. Authentication is a route dependency and therefore runs afterward. The M0 test drives the ASGI app with 12 chunks of 1 MB and no cookie: **12,000,000 bytes were consumed** before the 401. `docs/deployment.md` sets 512 MiB of memory and concurrency 40.
- **Existing safeguards.** A `Content-Length` precheck rejects declared oversize bodies; the streaming check stops at the limit. Tested for 413 on `/api/plan` only.
- **Mitigation.** Validate the session before consuming large bodies (presence alone is insufficient) before buffering and reject anonymous writes except sign-up and sign-in with a small limit (64 KB). Keep 16 MB only for authenticated `/api/transcribe`. Add a body-read timeout and a lower Cloud Run concurrency for that route. The new token endpoint must follow the same pattern.
- **Milestone.** Pattern in M1; fix in M7.

#### REL-01 · Production boot silently falls back to ephemeral SQLite

- **Evidence.** `connect()` uses SQLite when `DATABASE_URL` is empty (`auth.py:47-56`). `secret_key()` refuses to start without `AUTH_SECRET_KEY` when `STATIC_DIR` is set, but nothing equivalent exists for the database. The M0 test sets `STATIC_DIR` and a secret with no `DATABASE_URL`: `init_db()` **did not raise**. CI's container smoke test also runs without a database URL (`ci.yml:67-70`), so it cannot detect a missing secret mapping.
- **Impact.** A missing or misspelled Secret Manager mapping yields a working app whose accounts, sessions, projects, quotas and voice leases live on each instance's ephemeral disk. With `max-instances 2` a session on one instance is invalid on the other, and quotas are per instance.
- **Mitigation.** Fail startup when `STATIC_DIR` is set and `DATABASE_URL` is empty, unless an explicit `ALLOW_SQLITE=1` is present. Expose the active backend in a readiness check.
- **Milestone.** M1, because token minting, leases and quotas rely on a shared store; confirm in M7.

### Medium

#### SEC-02 · IP-keyed limits are spoofable with `FORWARDED_ALLOW_IPS=*`

- **Evidence.** `docs/deployment.md:54` sets the value. In the installed uvicorn 0.54.0 the proxy middleware returns the **left-most** `X-Forwarded-For` entry when all hosts are trusted (`proxy_headers.py:176-177`), and that entry is client controlled. The M0 test wraps the app in that middleware, sends six sign-ups with distinct left-most entries and the same last hop, and gets **six 201 responses** where the per-IP limit is five.
- **Assumption.** That Cloud Run appends the real client address to the right of any client-supplied entries was not verified.
- **Existing safeguards.** `sign-up:global` (100 per hour), `sign-in-account:{email}` (10 per 5 minutes), `sign-in:global`, and Argon2 cost.
- **Mitigation.** Derive the client IP from the right-most untrusted hop, or use Cloud Run's trusted address helper. Keep `x-forwarded-proto` trust (HSTS and the Origin check depend on `request.url.scheme`).
- **Milestone.** M7; M1 if the token endpoint adds IP limits.

#### SEC-03 · Targeted lockout and budget exhaustion

- **Evidence.** `sign-in-account:{email}` is 10 per 5 minutes with no IP binding, so anyone can keep a known email locked out (`auth.py:236`). Global buckets (`ai-day:global` 200 per day, `ai:global` 300 per hour, `voice-start:global` 60 per hour, `sign-in:global` 300 per 5 minutes) can be exhausted by a handful of spoofed accounts (with SEC-02). `ai_quota` consumes the per-user bucket before checking the global one, so a global denial still costs the user quota.
- **Mitigation.** Key lockout by (email, IP) or add a challenge; check global buckets first or refund on denial; alert at 80 percent of the global daily budget; require email verification before granting AI quota.
- **Milestone.** M1 for token quotas; M6 for abuse tests.

#### SEC-04 · No audio pacing or audio-seconds cap in the relay

- **Evidence.** `read_browser` accepts any number of 1,024-byte frames per second (`voice_stream.py:67-80`). The 180 second cap is wall-clock, not audio time, so a scripted client could push audio faster than real time. Quotas bound sessions (5 per day, 10 per hour, 2 concurrent) but not audio volume. The effect on Gnani billing is ASSUMED.
- **Mitigation.** Count frames times 32 ms and close above about 1.25 times real time; set a small WebSocket maximum message size. With LiveKit the SFU paces media, but keep per-room audio-seconds metering and a hard session timer in the worker.
- **Milestone.** M2.

#### SEC-05 · Planner prompt size and cost amplification

- **Evidence.** `PlanRequest` caps `text` (1,000), `nodes` (500), `edges` (1,000) and `recent_ids` (5), but leaves `selected_node_ids`, `groups`, `containers`, `previous_actions`, `last_actions` and `diagram_context` unbounded and `nodes` items as free `dict`s. The whole context is serialized into the prompt (`main.py:766`). The only cap is the 3.5 MB body limit, and the validation retry can double the provider calls for one quota unit. The measured prompt for a small scene is already about 8,300 characters of system text plus about 1,700 of context plus an 8,300 character strict schema.
- **Mitigation.** Add `max_length` to every list and typed models for node and edge items; cap the serialized prompt (for example 64 KB); count both attempts against the quota.
- **Milestone.** M3 for plan requests; M4 for tool arguments.

#### RC-01 · Stale plan results are dropped, and no revision exists

- **Evidence.** `if(sceneRef.current!==current)throw …` at `App.tsx:386`. The scene has no version field (`m0Reliability.test.ts` asserts the absence). Staleness is object identity in nine places. Every manual commit, undo, no-op edit or proposal acceptance changes identity.
- **Effect.** Correct (no stale application) but lossy: the user repeats the command. For an RPC caller there is no way to express "apply against revision N".
- **Mitigation.** `sceneRevision` counter and `expectedRevision` on tool-supplied actions; report `stale` and replan once ([integration-design.md](integration-design.md#44-stale-scene-versions)).
- **Milestone.** M3.

#### RC-02 · Replayed actions are not idempotent

- **Evidence (REPRODUCED in `m0Reliability.test.ts`).** `ADD_NODE` with an explicit ID rejects a replay and leaves the scene unchanged. `ADD_NODE` without an ID creates a second block with the same label. `ADD_EDGE` is idempotent on the graph but still creates a new scene object and an extra undo step. A failing action leaves the original scene unchanged (batches are atomic).
- **Mitigation.** A per-editor `commandId → result` cache; avoid creating history for no-op results.
- **Milestone.** M3.

#### RC-03 and RC-04 · Typed commands and uncommitted canvas edits

- **Evidence.** `run()` passes no `AbortSignal` and bypasses the queue (`App.tsx:420-425`). `applyCommand` never calls `commitCanvas()` before reading `sceneRef.current`, and commits happen on pointer-up, key-up and blur, plus a 300 ms image timer. Normal UI guards block typed submission while voice is active and block voice start while planning. An RPC would need equivalent guards.
- **Mitigation.** One mutex for voice, typed and RPC commands; call `commitCanvas()` at the start of every command.
- **Milestone.** M3.

#### REL-02 · Blocking DB calls inside async handlers

- **Evidence.** `check_rate_limit` (a DELETE, an upsert and a SELECT on a new connection each call), `reserve_voice` and `release_voice` are synchronous and are called directly in `async def plan`, in `llm_plan_detail` through `ai_quota`, and in the WebSocket handler (`main.py:803-807, 714, 931`; `voice_stream.py:114-140, 213`). A model-backed `/api/plan` performs seven connection opens on the normal authenticated path (one auth lookup and six quota operations of three statements each). SQLite uses a 10 second lock timeout, so contention stalls the whole event loop. The benchmark in [baseline-evaluation.md](baseline-evaluation.md) uses local SQLite and cannot show the Neon cost (ASSUMED).
- **Mitigation.** `asyncio.to_thread` or a pooled async driver; batch the four AI-quota updates into one statement.
- **Milestone.** M2 (latency), M7 (load).

#### REL-04 · Cloud Run constraints

- **Evidence (Google documentation, 2026-12-17).** A WebSocket stream is a long-running request bound by the request timeout (default 5 minutes, maximum 60). Session affinity is best effort. An instance with an open WebSocket is billed as instance-based. `SIGTERM` is followed by `SIGKILL` after 10 seconds. Worker pools exist for always-on background work with manual scaling. The documented target, with no live deployment verified, uses minimum instances 0, maximum 2, concurrency 40, 512 MiB, timeout 360 s. The container port differs between `docs/deployment.md` (8080) and the image (`PORT=8000`); the image honors the injected PORT.
- **Impact.** A rollout or scale-in drops relay sockets and leaves a lease row for up to 180 seconds, blocking the user (2 slots only).
- **Mitigation.** See the hosting options in [integration-design.md](integration-design.md#7-hosting-recommendation-to-be-confirmed-in-m1-and-m7).
- **Milestone.** M1 decision, M7 deployment.

#### REL-06 · SQLite and PostgreSQL parity is untested

- **Evidence.** The only Postgres test mocks the connection (`test_auth.py:71-87`). Risks: the count-then-insert project limit (`INSERT … SELECT … WHERE (SELECT count(*) …) < ?`) is a check-then-act race under READ COMMITTED; `INTEGER` epoch columns overflow on PostgreSQL `int4` in 2038; `execute()` replaces every `?` with `%s`, which breaks on a literal `%`; SQLite runs without WAL.
- **Mitigation.** A PostgreSQL service container in CI for auth, share, quota and project tests; `BIGINT` timestamps; enforce the project limit with a lock or constraint.
- **Milestone.** M6.

#### REL-09, REL-10 and REL-11

- **REL-09.** `GET /api/projects` loads and parses every project body (up to 10 times 3 MB), deletes empty drafts, and returns a full node/edge preview per item. A GET with a write side effect is reachable cross-site through Lax cookies on top-level navigation (response unreadable). Test `test_diagrams.py:81` pins the deletion as intended behavior.
- **REL-10.** `put_diagram` overwrites the body with no version or ETag; a second tab or device wins silently; `updated_at` has one-second resolution; the frontend serializes saves per tab only. Inferred race on PostgreSQL: save between the empty draft read and DELETE within one timestamp second. The timestamp guard could still match and delete populated content.
- **REL-11.** No `logging` use in `backend/*.py`: no record of auth failures, quota hits, 413/403 rejections, voice session start or stop, or provider errors. The relay swallows the exception text. Share tokens appear in request URLs and therefore in access logs. Positive: nothing logs secrets or transcripts.
- **Mitigation and milestone.** Move draft cleanup out of the GET and bound previews (M3). Add `base_revision` or `If-Match` to saves (M3, M5). Structured JSON logging with redaction and a request ID (M6 for metrics, M7 for audit).

#### REL-03 · Argon2 memory times concurrency

`PasswordHash.recommended()` (Argon2id, about 64 MiB per hash by library default, ASSUMED) runs in sync routes on a thread pool of about 40 threads; 40 concurrent hashes would need about 2.5 GiB against 512 MiB. Cap concurrent hashes with a semaphore, raise memory, or lower the cost deliberately. M7.

### Low

- **SEC-06 (REPRODUCED).** `change_password` calls no `check_rate_limit` (`auth.py:262-271`). Eleven wrong-password calls return 401 each; none returns 429. Add `change-pw:{user}` and `change-pw:{ip}`. M7.
- **REL-12 (REPRODUCED).** After `reserve_voice`, the missing-key and early-stop paths send and close before releasing the lease, outside any `try/finally` (`voice_stream.py:121-141`). If `send_json` raises because the client is gone, the lease stays until it expires. The test shows `release_voice` is never called. Wrap everything after `reserve_voice` in one `try/finally`. M5.
- **SEC-07.** Fixed 7-day sessions, no idle timeout, no per-user session cap, expired rows deleted only in `set_session`, no sign-out-everywhere, no `__Host-` prefix, `authenticate` swallows a secret misconfiguration as 401, an open WebSocket survives sign-out or password change until its 180 second deadline (authentication runs at connect only). For LiveKit, use short token TTLs and remove the participant on revocation. M1.
- **SEC-08.** Share tokens are 256-bit (`secrets.token_urlsafe(32)`), validated against a strict 43-character pattern, owner-only create and revoke, deleted with the project. Gaps: stored in plaintext, present in URLs and logs, no rate limit on `GET /api/shared/{token}`, whole node and extras objects returned (any private field on a node is public to a link holder), no `Cache-Control` or `X-Robots-Tag`. M7.
- **SEC-09.** CSP is only `frame-ancestors 'none'`; CORS and the Origin check hard-code `localhost:5173` in every environment; writes with no `Origin` header pass. M7.
- **REL-05.** `init_db` runs nine DDL statements and scans the legacy `projects` table with `json.loads` on every start; concurrent first starts can race on `CREATE TABLE` in PostgreSQL (ASSUMED). M7.
- **REL-07.** `docs/deployment.md` says voice sessions last five minutes (code: 180 seconds, `auth.py:27`) and accounts hold 50 diagrams (code: `PROJECT_LIMIT = 10`, `auth.py:28`), omits the daily quotas (20 AI, 5 voice, 200 global AI per day), and the evaluation doc says the AI quota returned 429 after 60 requests (the daily per-user cap is 20; 60 is the hourly bucket). M7.
- **REL-08.** Actions are pinned to commit SHAs, permissions are read-only, `persist-credentials: false`, lockfiles are frozen, and deploys are manual. Missing: Dependabot, `npm audit`, `pip-audit`, container scanning, secret scanning, digest-pinned base images, and a PostgreSQL job. M6 and M7.
- **RC-05.** A merged fragment is queued under the second segment's ID only. M2 (the turn detector may make fragment merge unnecessary).
- **RC-06.** Stale closures in `onExecute` (`logs`, `latest`, `files`, `projectName`, props); `renameDiagram` writes the old project's title into shared state; the dashboard back button deletes a project whose click-time snapshot was empty; "new diagram" by voice does not re-check the abort signal after its awaits. M3.

### Positive controls to preserve

- **Credentials (SEC-10).** `GNANI_API_KEY` and all LLM keys are read server-side only and sent only in server-to-provider headers; no `VITE_` or `import.meta.env` use in `src/`; no `logging` of secrets. Residual: `GNANI_MOCK_TRANSCRIPT` is honored in production if set (documented, not enforced; add a startup guard when `STATIC_DIR` is set); the shared `httpx.AsyncClient` has a cookie jar.
- **Secret files (SEC-11).** `backend/.env`, `.env.local`, `.neon`, `.codex/` and `.aws/` are git-ignored; only `backend/.env.example` is tracked; a names-only scan of tracked files for common key shapes found nothing. Git history was not scanned. `.dockerignore` lacks `.neon` and `tmp` (defense in depth only, because the Dockerfile copies an allowlist).
- **WebSocket (SEC-12).** Authentication and an exact-match origin allowlist run before `accept()`; the origin check fails closed. Origin and Host are browser-only protections, so authentication is the real control.
- **Authorization.** Every project route filters by `user_id`; account B receives 404 for every operation on account A's project and share (passing test).
- **Sessions.** Server-side revocation by `jti`, Argon2id, a constant-time path for unknown emails, change-password invalidates every session.
- **Quotas.** DB-backed and shared across instances (when the database is shared; see REL-01).
- **State.** Atomic scene batches; staleness checks by identity; no module-level per-user state in the backend; frontend storage namespaced by `accountId.projectId` and cleared on sign-out (only when the sign-out request succeeds).

## 4. New risks the LiveKit design introduces

| Risk | Mitigation (milestone) |
| --- | --- |
| A new token endpoint is a new place to mint credentials and spend money | Same cookie auth, Origin check and quotas; project ownership check; short TTL; request-size pattern from SEC-01 (M1) |
| Guessable or reusable room names | Opaque `vx-{uuid}` per session; identity bound to user and session; worker verifies the linked participant matches job metadata (M1) |
| Another participant calling RPC | Hidden participants cannot call RPC; handlers check the caller identity equals the expected agent identity and the `sessionId` and `projectId` match (M3) |
| Prompt injection through scene labels or transcripts when an LLM is in the worker | Treat labels as data; validate tool arguments with typed schemas; keep destructive actions (`CLEAR`, `DELETE_NODE`) out of the conversational tool set until confirmation exists (M4) |
| Provider keys spread to a third-party host | If the worker runs on LiveKit Cloud, the Gnani key lives in LiveKit secrets; record the decision (M1) |
| Audio and transcripts leave the current trust boundary (LiveKit processes media) | Document in the privacy notes; no recording or egress enabled by default (M1) |
| Long or stuck sessions burn minutes | Hard session timer in the worker, `delete_room_on_close`, lease TTL (M2) |
| Forged LiveKit webhooks releasing leases | Verify webhook signatures with the server SDK before acting (M1, API name unverified) |
| Duplicate execution on reconnect | `commandId` cache, retry only transport errors (M3, M5) |

## 5. Regression tests added in M0

| Test | File | Result today |
| --- | --- | --- |
| `test_projects_http_cross_account_isolation` | `backend/tests/test_m0_reliability.py` | pass |
| `test_share_view_is_anonymous_read_only_and_minimal` | same | pass |
| `test_expired_revoked_and_mis_scoped_sessions_are_rejected` (expired row, wrong audience, `alg=none`) | same | pass |
| `test_voice_websocket_requires_session_and_allowed_origin` (no cookie, bad origin, no quota row, no lease, Gnani never constructed) | same | pass |
| `test_voice_lease_is_released_when_the_socket_dies_early` | same | xfail, REL-12 |
| `test_change_password_is_rate_limited` | same | xfail, SEC-06 |
| `test_forwarded_for_cannot_bypass_the_signup_ip_limit` | same | xfail, SEC-02 |
| `test_unauthenticated_upload_is_rejected_before_the_body_is_buffered` | same | xfail, SEC-01 |
| `test_production_boot_requires_a_database_url` | same | xfail, REL-01 |
| `M0 transcript deduplication`, `M0 duplicate action application`, `M0 scene identity and staleness` | `src/m0Reliability.test.ts` (14 tests) | pass; they pin current behavior, including gaps labeled `gap:` |

I confirmed with `pytest --runxfail` that each xfail fails for the stated reason, not through a test error. Two further tests proposed during the audit are deferred to M6 because they need infrastructure: a sentinel-key scan of responses and static files across every provider failure path, and a real PostgreSQL CI job.

## Additional checks on December 18

| Finding and severity | Evidence and safeguard | Mitigation and milestone |
| --- | --- | --- |
| Replayed transcript after reconnect, medium | Same-ID suppression works within one generation. Reconnect prefixes change and the text window does not protect ID-bearing segments. Replay across generations is an inferred risk. | Preserve logical turn IDs and reconcile receipts before replay in M3/M5. |
| Retry loop after readiness, medium | A successful connect resets server attempts and browser ready resets browser retries. Repeated post-ready failures may avoid REST until deadline or quota. REST also needs a working Gnani credential. | M2 track failures over elapsed time and offer text input on shared provider failure. |
| Deleted clarification candidate, medium | Ask about duplicate labels, delete one candidate manually, then resolve the pending reference. Reproduced a TypeError in clarifyActions. Initial candidate IDs constrain the answer but can expire. | M3 bind pending questions to revision and revalidate IDs. M5 ask again if invalid. |
