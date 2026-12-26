# Voxraft evaluation assets

Everything here is offline and deterministic. Nothing calls a provider, uses a key, or reads `.env` files.

| Path | What it is |
| --- | --- |
| `command-eval/v1/` | Frozen dataset of 96 voice/text editing commands with fixtures, schema, manifest, split rule and README. Start with `command-eval/v1/README.md`. |
| `audio-corpus/` | Specification for a future real-speech corpus (schema, template, recording protocol, WER tool). **Contains zero recordings; no speech accuracy has been measured.** |
| `browser-e2e/` | `text-latency.mjs`: headless Chromium against a loopback backend started with a scrubbed environment. Typed commands, local parser only. See below. |
| `results/` | Output of `backend/eval_baseline.py --json` and the browser harness. Git-ignored except `.gitkeep`. |

Runners (not in this directory): `src/commandEval.test.ts` with `src/evalHarness.ts` (vitest, real frontend code) and `backend/eval_baseline.py` with
`backend/tests/test_eval_dataset.py` (real backend routing with a fake planner client).

## Browser end-to-end harness

```bash
npm run build                                       # the harness serves dist/
npm install --prefix /tmp/pw playwright-core        # not a repository dependency; reuses a Chromium Playwright can find
PLAYWRIGHT_CORE_DIR=/tmp/pw node evals/browser-e2e/text-latency.mjs --runs 3
```

It starts `backend/.venv/bin/uvicorn` on a free loopback port with only `PATH`, `HOME`, `STATIC_DIR`, a random `AUTH_SECRET_KEY` and a temporary SQLite path (it refuses to start if any provider-looking variable would be passed), signs up a fresh account per run, types 27 commands (one diagram type selection, 16 component adds, 10 connections), clicks undo and redo three times, and checks the autosaved scene. It records the app's own `plan`, `scene` and `view` timings (`performance.now()`) and the time from the form `submit` event to the Command Activity entry. Results label themselves `BROWSER_E2E` and are not voice and not production latency.

## Real sessions

`backend/eval_baseline.py activity <file>` summarizes copied Command Activity lines (or an exported project JSON) into n, p50 and p95 per metric. Use it for manual microphone sessions; it labels the output `REAL_SESSION` and warns when n is below 20.

What these assets can and cannot show:

- They show whether the deterministic parts (local parser, routing, validation, reference resolution, scene engine, undo, voice queue) behave as specified, and they list the places where they do not (`knownGap` cases).
- They do not show LLM accuracy (planner responses are recorded local-parser output or hand-written mocks), speech-recognition accuracy (no audio), or production latency (timings are in-process with a mocked provider).
