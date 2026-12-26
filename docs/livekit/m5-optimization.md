# Voxraft M5 — Startup Optimization & Cleanup Reconciliation

21 December 2026. M5.1 and M5.2 address the real-world bottlenecks and cleanup failure observed in the M4 paired Cloud verification (`voiceai`, cold start, zero conversational AI, zero TTS). All M5 code and regression tests ran **strictly offline**; no Cloud rooms, paid calls, or deployments were executed in M5.

---

## 1. M5.1 — Critical-Path Startup Investigation

Using the 8-stage instrumentation added in M4.6, the measured critical path across both M4 Run 2 cold-start rooms was:

| Stage | Room 1 (`adaptive`) | Room 2 (`fixed`) | Classification |
| --- | ---: | ---: | --- |
| API `authMs` | `26.5 ms` | `29.5 ms` | Negligible |
| API **`roomProvisionMs`** (`create_room`) | **`6,965.6 ms`** | **`6,681.2 ms`** | **Major bottleneck** |
| API `dispatchMs` (`create_dispatch` on same connection) | `96.6 ms` | `81.3 ms` | Fast (warm socket!) |
| Browser `sdkImportMs` (parallel with `fetch`) | `34 ms` | `38 ms` | Negligible |
| Browser **`roomConnectMs`** | **`6,690 ms`** | **`5,670 ms`** | **Major bottleneck** |
| Browser `micCreateMs` / `micPublishMs` | `26 / 340 ms` | `16 / 123 ms` | Minor |
| Worker `connect_ms` (after v1 signaling timeout retry) | `12,950.8 ms` | ~`10–12 s` | **Major bottleneck** |
| Browser `workerReadyMs` | **`23,460 ms`** | **`23,345 ms`** | **Sum of cold start + signaling** |
| Worker `micSubscribeMs` / `sttInitMs` | `0.2 / 0.3 ms` | `0.7 / 0.4 ms` | Negligible |
| Worker `firstProviderEventMs` | `8,197.0 ms` | `7,232.7 ms` | Gnani emits first event on speech (not silence) |

### Root-Cause Findings
1. **Cold `LiveKitAPI` session per call (`roomProvisionMs: 6.7–7.0 s` vs. `dispatchMs: 81–97 ms`):** Every `_provision()` and `_remove()` call previously created and destroyed a fresh `api.LiveKitAPI()` (and therefore a fresh `aiohttp.ClientSession`), repeating DNS resolution, dual-stack IPv6 fallback (local host resolves both `AF_INET6` and `AF_INET` addresses for `voiceai-7nzg531k.livekit.cloud`), and TLS handshake. Once connected, the very next RPC (`dispatchMs`) took **81–97 ms** (~75× faster).
2. **Worker v1 signaling timeout retry (`connect_ms: ~10–13 s`):** LiveKit Rust signaling (`livekit_signaling:583`) logged `signal connection failed on v1 path: Timeout("transport timed out")` before succeeding on fallback, adding ~9–10 s to every cold worker join.
3. **No warmed worker process (`VOXRAFT_WORKER_IDLE_PROCESSES=0`):** The worker pool logged `no warmed process available for job` (~1.8–2.4 s fork/init overhead). Kept at `0` by default to avoid continuous paid idle compute without explicit approval.
4. **Why `createLocalAudioTrack()` stays after room binding (`16–26 ms`):** Saving 16–26 ms by opening the mic earlier would request microphone permission before server authorization/room binding completes—not worth the UX or security trade-off.

### Implemented Optimizations (Evaluated Individually)
- **Shared pooled `aiohttp.ClientSession` ([backend/livekit_sessions.py](../../backend/livekit_sessions.py)):** `_get_http_session()` reuses one `aiohttp.ClientSession` per event loop with `TCPConnector(ttl_dns_cache=300, keepalive_timeout=60)`, closed cleanly in `lifespan` via `close_http_client()`. Eliminates repeated DNS/TLS handshakes across sessions and during cleanup.
- **Optional IPv4 forcing (`VOXRAFT_LIVEKIT_FORCE_IPV4`, default `0`):** When set to `1`, configures `socket.AF_INET` on the connector to eliminate IPv6 fallback stalls in dual-stack environments where IPv6 routing drops packets.
- **Configurable worker peer-connection mode (`VOXRAFT_WORKER_SINGLE_PEER_CONNECTION`, default `auto`):** Allows controlled A/B testing (`auto` | `true` | `false`) passed to `ctx.connect(...)` in [voice_agent/worker.py](../../voice_agent/worker.py) without breaking existing SDK defaults or offline mocks.
- **Expected live impact (unmeasured until approved Cloud smoke):** Eliminating cold DNS/TLS on reuse is expected to drop steady-state `roomProvisionMs` from `~6.8 s` toward `~100–300 ms` (matching observed `dispatchMs`). No latency reduction is claimed until measured in an approved Cloud test.

---

## 2. M5.2 — Cleanup Reliability & Session Reconciliation

In M4 Run 2 Room 1 (`adaptive`), `DELETE /api/voice/sessions/{sid}` triggered `_remove(sid)` with a hardcoded `6 s` `asyncio.wait_for(..., 6)` timeout. Because LiveKit Cloud API latency was `~6.9 s`, `_remove(sid)` timed out, logged `cleanup_pending`, and left the local SQLite row in `closing` with `leases: 1` (even though emergency Cloud cleanup removed the room).

### Strengthened Cleanup Design ([backend/livekit_sessions.py](../../backend/livekit_sessions.py), [backend/main.py](../../backend/main.py))
- **Configurable external timeout & retry budget:**
  - `VOXRAFT_LIVEKIT_API_TIMEOUT_SECONDS` (default `12.0`, bounds `1.0..30.0`)
  - `VOXRAFT_LIVEKIT_CLEANUP_ATTEMPTS` (default `3`, bounds `1..5`)
  - `VOXRAFT_LIVEKIT_CLEANUP_BACKOFF_MS` (default `250`, bounds `0..5000`, exponential backoff `backoff * 2^(attempt-1)`)
- **External room absence verification:** `_remove(sid)` now executes `remove_participant` (ignoring `NOT_FOUND`), `delete_room` (ignoring `NOT_FOUND`), and `list_rooms([room])`. If the room is still present externally, it raises `room_still_present` so bounded retry/backoff runs before local state is released.
- **Concurrent-cleanup protection:** `_active_cleanups: set[str]` deduplicates concurrent `DELETE /api/voice/sessions/{sid}` and background `reap()` invocations for the same `sid` (emitting `cleanup_deduplicated`).
- **Idempotent durable state & orphaned lease sweep:** `_finish(sid)` atomically deletes the matching `voice_sessions` lease and marks `livekit_sessions` as `ended` or `failed` (`lease = NULL`). `_due()` additionally deletes orphaned expired `voice_sessions` leases whose session already ended or disappeared.
- **API restart recovery (`reconcile_startup()`):** `lifespan` in `backend/main.py` invokes an immediate startup reconciliation sweep before starting the periodic `sweep_voice_sessions()` loop (5 s cadence), clearing any `closing` or expired `active` sessions left by a previous process crash/restart.

### Regression Tests ([backend/tests/test_m5_reliability.py](../../backend/tests/test_m5_reliability.py))
- `test_m4_cleanup_timeout_is_retried_verified_absent_and_releases_lease` — reproduces the exact M4 Room 1 timeout failure on attempt 1, retries with backoff, verifies `list_rooms` returns empty, and asserts `status == 'ended'` and `leases == 0`.
- `test_room_still_present_retries_and_exhaustion_reconciles_on_next_reap` — verifies retry exhaustion leaves the row durably in `closing` and the next `reap()` sweep reconciles it to `ended` with `leases == 0`.
- `test_concurrent_close_deduplicates_external_cleanup` — confirms 3 concurrent `_close(sid)` calls execute external deletion exactly once.
- `test_reconcile_startup_recovers_closing_expired_and_orphaned_leases` — verifies recovery after API restart.
- `test_shared_http_session_reused_and_closed` & `test_livekit_cleanup_and_network_config_validation`.
- `test_livekit_sessions_sql_is_postgresql_compatible` — AST audit confirming zero SQLite-only syntax in `livekit_sessions.py`.
