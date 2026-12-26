# M1 evaluation

## Offline gates

Run from the repository root. These checks do not connect to LiveKit Cloud.

| Command | Result |
|---|---|
| `npm run typecheck` | Passed |
| `npm test -- --reporter=dot` | 245 passed across 29 files, including 13 LiveKit adapter tests |
| `npm run build` | Passed, including a separately loaded LiveKit client chunk |
| `backend/.venv/bin/python -m pytest -q backend/tests` | 179 passed, one expected failure, one Starlette TestClient deprecation warning |
| `voice_agent/.venv/bin/python -m pytest -q voice_agent/tests` | 17 passed |
| `backend/.venv/bin/python evals/livekit/verify_dispatch.py` | Passed with real SDK request and signed metadata across the isolated Python environments, Cloud operations mocked |
| `uv sync --project backend --frozen --check` and `uv sync --project voice_agent --frozen --check` | Both lockfiles consistent with installed environments |
| `npm ls --depth=0 livekit-client @livekit/components-react` | 2.26.3 and 2.9.26 resolved |
| `docker build -t voxraft-m1-check .` | Passed |
| Development container `GET /api/health` | Returned `{"status":"ok"}` after startup |
| Container with `STATIC_DIR` and no `DATABASE_URL` | Refused startup with exit code 3, as intended |

The worker's connection, readiness, cancellation and metadata unit tests are mocked. The signed dispatch contract check uses real token encoding and SDK request objects. The Cloud smoke below exercises the real connection path.

## LiveKit Cloud smoke, 19 December 2026

The user approved the isolated `voiceai` LiveKit Cloud project and a three-minute cap. Two short sessions used a temporary local SQLite database, local FastAPI and worker processes, and headless Chromium with a synthetic microphone. The worker ran in connection-only mode. No STT, TTS, LLM, recording or egress provider was initialized. The second run confirmed the first result and captured complete worker cleanup logs. Each run stayed well below the cap.

| Observation from browser click | Run 1 | Run 2 |
|---|---:|---:|
| Session created | 3,544 ms | 2,107 ms |
| Browser CONNECTED | 5,435 ms | 4,061 ms |
| Microphone published | 5,793 ms | 4,253 ms |
| WORKER_READY | 10,498 ms | 9,590 ms |
| Disconnect started | 11,966 ms | 11,249 ms |
| Full local harness elapsed, including cleanup checks | 18.0 s | under 18 s |

The Cloud room API showed exactly two participants in each session: one `STANDARD` browser participant with one `MICROPHONE` track, and one `AGENT` worker participant with no tracks. The browser reached Worker ready after the worker set its matching readiness attribute. After Disconnect, the browser returned to Connect mic, the Cloud room disappeared, the local voice lease count was zero, and the session row eventually reached `ended`. The second run's worker log recorded `worker.connected`, `worker.ready`, `worker.browser_left`, `worker.ending` and `worker.cleanup_complete`. Its backend log recorded `session_created`, `agent_dispatched`, `token_issued` and `cleanup_complete`. The backend logged termination and cleanup twice during the concurrent DELETE and reaper paths; the result remained one ended session with no lease. No worker or backend ERROR was recorded.

The browser console captured an initial 401 during the account setup flow and Excalidraw unload policy warnings. There were no page errors or voice lifecycle failures. These were synthetic microphone connections, so this test does not establish real device permission behavior or audio quality. It also does not cover a closed-tab timeout path or 50 real Cloud cycles.

**Actual usage observed:** two Cloud rooms, each with two participants and one synthetic microphone track, each open for less than 18 seconds of local wall time. Cloud's second-resolution join timestamps imply approximately 7.9 browser participant-seconds plus 4.9 worker participant-seconds in run 2, about 12.8 participant-seconds before billing rounding. The first run did not retain comparable join timestamps. No inference requests were made. Billed participant minutes, transfer and charges were not available from the local CLI, so they are not asserted here. The local wall-time ceiling across both runs was under 72 unrounded participant-seconds (two participants × two runs × less than 18 seconds); actual connected usage was lower.

The reusable harness is [cloud_smoke.py](../../evals/livekit/cloud_smoke.py) with its [browser driver](../../evals/livekit/cloud_smoke.mjs). It reads the named project from the local LiveKit CLI configuration and writes restricted temporary logs. It does not copy credentials into the repository.

## N6 browser comparison, 18 December 2026

This test measures ordinary typed editing with the legacy transport selected. No voice session starts. The primary metric runs from the form submit event to the appearance of its activity entry on the page's monotonic clock. It excludes save completion. It cannot measure LiveKit connection overhead, audio latency, transcription accuracy or production performance.

The control is a fresh archive of `a5a4831`, installed with its locked dependencies and rebuilt on the measurement host. The candidate is the M1 working tree. Both use the same Linux host (i5-12450H, 12 logical CPUs), Node 24.21.0, Python 3.12.16, Chromium 160.0.8195.19, and Playwright Core 1.66.0-alpha-2026-12-10. An earlier control invoked from a different working directory resolved Node 22.23.4. Its 49.5/77.2 ms p50/p95 is excluded from the comparison.

Each command below starts its own loopback FastAPI process, a temporary SQLite database and headless Chromium. The benchmark sets `VOXRAFT_ENV=development` to permit temporary SQLite under the static server. It sets no provider credentials. Each of three fresh browser contexts starts from an empty diagram, selects Architecture, adds 16 blocks and connects 10 pairs. Each then undoes and redoes three edits outside the latency sample. The two harness copies have identical SHA-256 digest `8b335db2550d7f2086f66dcd7738992788832cf3fb093a179a083620a48f3c85`.

## Measurements

| Build | n | Failures | p50 ms | p95 ms | Session 1 p50/p95 | Session 2 p50/p95 | Session 3 p50/p95 |
|---|---:|---:|---:|---:|---:|---:|---:|
| Control | 81 | 0 | 55.1 | 87.4 | 60.6 / 95.7 | 56.6 / 95.1 | 49.7 / 75.0 |
| M1 legacy | 81 | 0 | 55.0 | 91.2 | 61.8 / 94.6 | 53.0 / 71.5 | 51.6 / 82.7 |

[N6](acceptance-criteria.md) requires at least 81 samples, zero failures, p50 ≤ 48.3 ms and p95 ≤ 67.1 ms. The December 18 session envelope of 51.7/73.8 ms provides context only. Compare absolute compliance and the candidate minus control difference separately. Three contexts per side do not establish statistical equivalence.

Both builds exceed the historical absolute thresholds. The matched candidate differs from the control by -0.1 ms at p50 and +3.8 ms at p95. Session p50 ranges are 49.7–60.6 ms for control and 51.6–61.8 ms for candidate. Session p95 ranges are 75.0–95.7 ms and 71.5–94.6 ms respectively. The observed p95 difference is smaller than the run-to-run spread. No causal regression is established. N6 remains open under its original absolute thresholds. A future acceptance decision should use further alternated pairs on the same host or a revised threshold justified with a larger control distribution.

The full reports are in ignored local files `evals/results/browser-e2e-2026-12-19T05-40-26-857Z.json` in the control and `evals/results/browser-e2e-2026-12-19T05-41-00-954Z.json` in the candidate. Each recorded 81 successful local-parser commands, zero planner routes, zero page errors and correct final scene and undo/redo counts in all three sessions. The first canvas draw proxy was 28.7/62.7 ms in control and 31.5/52.2 ms in candidate at p50/p95. It does not establish display presentation time.

## Acceptance status

| M1 requirement | Status |
|---|---|
| Locked frontend, API and isolated worker dependencies | Passed |
| Legacy voice default and no LiveKit configuration required | Passed locally |
| Authenticated project-scoped room creation and cleanup | Passed with mocked Cloud operations |
| Cross-account, duplicate start, quota and failure handling | Passed in focused API tests |
| Worker metadata validation and lifecycle | Passed in worker tests and cross-environment contract check |
| Browser states, microphone cleanup and 50 cycles | Passed in adapter tests |
| Existing diagram tests and deterministic evaluation | Passed, four existing development known gaps remain |
| Matched typed-command browser run | Completed, 81/81 on each side |
| Historical N6 absolute thresholds | Open, both control and candidate exceed them |
| Real LiveKit Cloud room, worker, microphone and cleanup smoke | Passed twice with a synthetic microphone; billed usage unverified |

The M1 connection path passed its capped Cloud smoke. N6 remains open under its existing thresholds. M2 remains unstarted pending the further N6 evaluation planned for M6 and a separate decision to begin M2.

## Reproduction

Create a separate checkout at `a5a4831` for the control. In each checkout use the same Node version, run `npm ci`, `npm run build` and `uv sync --directory backend --python /usr/bin/python3.12 --frozen`. Copy the candidate's [browser harness](../../evals/browser-e2e/text-latency.mjs) to the identical relative path in the control. Use the same browser cache. From the M1 root set `CONTROL` to the absolute control directory and pin the Node executable before launching either side.

```bash
export PLAYWRIGHT_CORE_DIR="$HOME/.npm/_npx/31e32ef8478fbf80"
VOXRAFT_NODE_BIN="$(node -p 'process.execPath')"
"$VOXRAFT_NODE_BIN" "$CONTROL/evals/browser-e2e/text-latency.mjs" --runs 3
"$VOXRAFT_NODE_BIN" evals/browser-e2e/text-latency.mjs --runs 3
```

The cache path is specific to the measurement host. Elsewhere use a directory containing `node_modules/playwright-core` with the specified revision. Inspect the `environment` fields in each checkout's `evals/results/browser-e2e-*.json` before comparing. Compute percentiles by nearest rank on all 81 commands per side, then separately on each consecutive group of 27. Preserve every session, including slow runs.
