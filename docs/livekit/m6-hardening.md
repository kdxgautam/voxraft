# Voxraft M6 — Release-Candidate Hardening Report

26 December 2026. M6 hardening ran **strictly offline plus an ephemeral local Docker `postgres:16-alpine` container** (`0` OpenAI calls, `0` LiveKit Cloud rooms, `0` Gnani calls, `0` TTS calls, no deployment, no `git push`). Prior M0–M5 work is checkpointed cleanly on local `main` at commit `492a5a5`. Frozen evaluation files (`evals/command-eval/v1/`, `evals/audio-corpus/manifest.json`, WAVs) were **not** modified, and **zero** tuning was performed against held-out cases.

---

## 1. Dev-Split Planner Prompt & Harness Improvements (No Held-Out Tuning)

Addressing the `dev`-split misses surfaced by the M5.5 live `gpt-5.4-mini` run (`heldout` was already `4/4`):
- **`backend/main.py` (`llm_plan_detail` system prompt):**
  - Clarified `'before'` → `'left'` and `'after'` → `'right'` for `MOVE_NODE` (matches `fallback()` and addresses `cmd-spatial-001`).
  - Clarified `'connect A to B'` direction (`source=A`, `target=B`) and leaving `arrowhead` null unless explicitly asked for an undirected line (addresses `cmd-compound-001`).
  - Preserved `intent_agent.py` and the undecided-canvas 2-step confirmation flow (`cmd-compound-005`).
- **`evals/livekit/m5_planner_eval.py`:**
  - Added 2-step `intent_suggestion` confirmation re-plan inside the `--live` loop (records `intentConfirmedType`, meters any follow-up LLM calls under the same cap).
  - Kept strict `matchedExpected` intact and added `sceneEquivalent` scoring (and partition rollups) for merged single `UPDATE_NODE` (`cmd-compound-003`) and expanded per-ID `MOVE_NODE` for `'these'` (`cmd-selection_reference-004`).
- **Tests:** `evals/livekit/test_m5_eval_harnesses.py::test_m6_dev_prompt_rules_scene_equivalence_and_two_step_intent` verifies all prompt rules, equivalence flags, and 2-step re-plan offline.

---

## 2. Security & Reliability Hardening

| ID | Change | File(s) | Verification |
| --- | --- | --- | --- |
| **`SEC-03`** | Keyed sign-in account lockout by `(email, ip)` (`sign-in-account:{email}:{ip}`, 10/300 s) so an attacker cannot lock out a victim across IPs. Ordered **global buckets before per-user/per-IP buckets** in `sign_up`, `sign_in`, `ai_quota`, `transcription_quota`, `livekit_sessions._claim`, and `voice_stream.voice_stream` so global denials never consume personal quotas. | [auth.py](../../backend/auth.py), [main.py](../../backend/main.py), [livekit_sessions.py](../../backend/livekit_sessions.py), [voice_stream.py](../../backend/voice_stream.py) | `test_sec03_signin_lockout_is_ip_bound_and_global_quota_preserves_user_bucket`, updated `test_stream_reconnects_and_recovers` |
| **`SEC-10` residual** | Refused startup in production if `GNANI_MOCK_TRANSCRIPT` is non-empty (still allowed in `VOXRAFT_ENV=development`). | [auth.py](../../backend/auth.py) | `test_sec10_production_rejects_gnani_mock_transcript` |
| **`REL-06`** | Switched all auth/project/quota/lease timestamp columns from `INTEGER` to `BIGINT` (Y2038-safe on PostgreSQL). Added `SELECT id FROM users WHERE id = ? FOR UPDATE` on PostgreSQL in `create_project()` to serialize per-user `PROJECT_LIMIT = 10` checks atomically. | [auth.py](../../backend/auth.py) | `test_rel06_auth_schema_uses_bigint_timestamps`, live PG16 `test_pg_project_limit_concurrent_and_bigint_columns` (8 threads × 16 creates → exact `10 × 201`, `6 × 429`) |
| **`REL-11`** | Added per-request `X-Request-Id` header (16-hex UUID) and structured JSON error logs (`event`, `requestId`, `method`, `path`, `status`, `durationMs`) on `401/403/413/429/5xx` with share-token path redaction (`/api/shared/[redacted]`, `/share/[redacted]`). | [main.py](../../backend/main.py) | `test_rel11_structured_error_logs_request_id_and_share_token_redaction` |
| **`REL-08` / CI** | Extended `.github/workflows/ci.yml` to run `tests ../evals/livekit`, frozen dataset verification (`freeze.py`, `eval_baseline.py validate`), and a dedicated **`postgres:16-alpine` service container job** gated into `container.needs`. | [ci.yml](../../.github/workflows/ci.yml) | YAML syntax valid; identical PG16 suite executed locally via Docker (`4/4` passed) |
| **`C9` sentinel** | Verified unique sentinel secrets (`GNANI_API_KEY`, `OPENAI_API_KEY`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`, `AUTH_SECRET_KEY`) never leak across `401/403/413/429/502/503/404` responses, headers, `uvicorn.error` logs, or built `dist/` assets. | [test_m6_hardening.py](../../backend/tests/test_m6_hardening.py) | `test_c9_sentinel_secrets_never_leak_across_error_paths_logs_or_dist` |
| **`R5` load (offline)** | 200 concurrent deterministic `plan()` calls completed 200/200 with max single-call stall `< 100 ms`. | [test_m6_hardening.py](../../backend/tests/test_m6_hardening.py) | `test_r5_offline_concurrent_plan_load_200_commands` |

---

## 3. Verification Results

| Check | Exact Result |
| --- | --- |
| `npm run typecheck && npx vitest run && npm run build` | **0 TS errors; 35 passed / 1 skipped (36 files), 293 passed / 1 skipped (294 tests); built in `13.45 s`** |
| `VOXRAFT_EVAL_SPLIT=all npx vitest run src/commandEval.test.ts` | **106 / 106 passed** |
| `node --test evals/livekit/test_m3_mutation_smoke.mjs` | **5 / 5 passed** |
| `backend/.venv/bin/pytest -q backend/tests evals/livekit/` | **244 passed, 4 skipped (PG tests without URL), 0 xfailed** (`18.86 s`) |
| `VOXRAFT_TEST_POSTGRES_URL=... pytest -v backend/tests/test_postgres_integration.py` (`postgres:16-alpine`) | **4 / 4 passed** (`4.76 s`, container removed) |
| `voice_agent/.venv/bin/pytest -q voice_agent/tests` | **55 passed** (`6.55 s`) |
| `backend/.venv/bin/python backend/eval_baseline.py run --split all` | **70 pass, 3 `knownGapFixed`, 2 `knownGap`, 21 skipped, 0 failures, 0 integrity issues** |
| `python3 evals/command-eval/v1/tools/freeze.py` | **dataset frozen and consistent** |
| `backend/.venv/bin/python backend/eval_baseline.py validate` | **dataset integrity OK** |
| `backend/.venv/bin/python backend/eval_baseline.py audio-check` | **30 recording(s) valid** |
| `backend/.venv/bin/python evals/livekit/verify_dispatch.py` | **Offline dispatch passed: signed session accepted, mismatched room rejected.** |

---

## 4. Remaining Optional Checks Before M7 Deployment
1. **Proposal C (M5.3):** record and evaluate the 8 unseen-entity / homophone prompts (`m32_challenge_plan.json`, plus multi-speaker takes when available).
2. **Optional `dev`-only live planner re-check:** confirm the M6 prompt edits fix `cmd-spatial-001` and `cmd-compound-001` (and verify `cmd-compound-005` 2-step confirmation) — requires explicit approval (`≤ 24` requests, `≤ $0.05`; do **not** re-tune on `heldout`).
3. **M7 deployment prep:** finalize hosting (Cloud Run + LiveKit Cloud Agents recommended), reconcile `docs/deployment.md`, add Dependabot / supply-chain scanners, and runbook/rollback steps.
