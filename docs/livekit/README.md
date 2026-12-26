# LiveKit migration

Start with the [M5 optimization](m5-optimization.md), [M5 evaluation](m5-evaluation.md), and [production readiness](readiness.md) reports (M5 offline complete, `SEC-06` fixed, `0` xfails, **N6 PASS**; external M5 Cloud/LLM runs await approval; no deployment; M6 not started). Prior milestones: [M4 interaction reliability](m4-interaction-reliability.md), [M4 evaluation](m4-evaluation.md), [M3.2 ablation results](m32-ablation-results.md), [M3.1 reliability report](m31-reliability.md), [M3 handoff](m3-handoff.md), [M2 speech pipeline](m2-speech-pipeline.md), [M2 evaluation](m2-evaluation.md), [M1 infrastructure](m1-infrastructure.md), and [M1 evaluation](m1-evaluation.md). Legacy voice transport remains available as fallback.

The M0 audit and baseline documents below remain the reference for later milestones. M1 and M2 have added an opt-in LiveKit worker while retaining the legacy WebSocket relay and REST fallback.

| Document | Question it answers |
| --- | --- |
| [architecture-audit.md](architecture-audit.md) | How does a command move through the code today, and where are the seams, races and duplicated responsibilities? |
| [integration-design.md](integration-design.md) | Which LiveKit integration approach should we use, and what are the boundaries, contracts and verified SDK facts? |
| [baseline-evaluation.md](baseline-evaluation.md) | What does the evaluation dataset cover, and what did the baseline measure, by evidence class? |
| [reliability-audit.md](reliability-audit.md) | What can go wrong (security, concurrency, deployment), how severe, and in which milestone should it be fixed? |
| [acceptance-criteria.md](acceptance-criteria.md) | What measurable gates must M1 to M7 pass? |
| [migration-roadmap.md](migration-roadmap.md) | What does each milestone deliver, depend on and exit with? |
| [m2-speech-pipeline.md](m2-speech-pipeline.md) | How are authenticated speech events assembled and routed without scene changes? |
| [m2-evaluation.md](m2-evaluation.md) | What was tested offline, and which speech measurements still need consent and approval? |
| [m3-handoff.md](m3-handoff.md) | What is the current M3 state, what evidence exists, and what should the next owner do? |
| [m3-rpc-execution.md](m3-rpc-execution.md) | How do authenticated RPC commands reach and mutate the canonical browser scene? |
| [m3-cloud-smoke.md](m3-cloud-smoke.md) | What happened in the two bounded Cloud/Gnani rooms? |
| [m31-reliability.md](m31-reliability.md) | What changed in M3.1 to prevent misrecognition mutations, adapt Gnani, harden the harness, and plan STT comparisons? |
| [m32-ablation-plan.md](m32-ablation-plan.md) | How are Configs A/B/C, the neutral topic, 9/21 corpus split, challenge set, scorer, and usage estimate prepared for M3.2? |
| [m32-ablation-results.md](m32-ablation-results.md) | What did the 3-arm (15-room) M3.2 generalization & ablation evaluation measure across A, B, and C? |
| [m4-interaction-reliability.md](m4-interaction-reliability.md) | How do M4 voice clarification, consecutive queues, 9-mode session recovery, adaptive endpointing, 8-stage startup instrumentation, and receipt-grounded UX work (no conversational LLM, no TTS)? |
| [m4-evaluation.md](m4-evaluation.md) | What did M4.1–M4.8 close and verify offline, what did the paired 2-room M4 Cloud verification measure, and what remained open for M5? |
| [m5-optimization.md](m5-optimization.md) | What caused the M4 startup bottlenecks and cleanup timeout, and how do M5.1 pooling and M5.2 reconciliation fix them? |
| [m5-evaluation.md](m5-evaluation.md) | What are the M5 N6 alternated benchmark results, MLflow runs, `SEC-06` closure, offline verification counts, and external-test proposals? |
| [readiness.md](readiness.md) | Is Voxraft ready for production, how do hosting options and costs compare, and what gates remain before cutover? |

## Historical December 18 decision

**M0 audit complete. M1 infrastructure design is ready for review. No rollout clearance.** The working tree already contained an untracked December 17 draft. This verification preserved the frozen split and extended the runners, audited contracts and gates. Start with the [new results](baseline-evaluation.md). Historical N6 was exceeded. Match the runtime and instrumentation before accepting a candidate. Five expected failures, seven command gaps and unmeasured real-provider classes remain visible. No production files changed.

## Evidence labels

- **VERIFIED**: read in code or tests, or reproduced by a command listed in the document.
- **MEASURED**: produced by a command in [baseline-evaluation.md](baseline-evaluation.md), with the evidence class stated.
- **ASSUMED**: inferred, or depends on a platform or provider behavior nobody observed.
- **UNVERIFIED** (LiveKit and Cloud Run facts): no lookup in this session confirmed it.

## Reproduce the whole baseline

Run from the repository root. None of these commands calls a paid provider or reads `.env` files.

```bash
npm test -- --exclude src/commandEval.test.ts --exclude src/m0Reliability.test.ts
env -i PATH="$PATH" HOME="$HOME" backend/.venv/bin/python -m pytest -q backend/tests --ignore=backend/tests/test_eval_dataset.py --ignore=backend/tests/test_activity_parser.py --ignore=backend/tests/test_m0_reliability.py
npm run typecheck
npm test
npm run build
env -i PATH="$PATH" HOME="$HOME" backend/.venv/bin/python -m pytest -q backend/tests -rx
python3 evals/command-eval/v1/tools/freeze.py
backend/.venv/bin/python backend/eval_baseline.py selftest
backend/.venv/bin/python backend/eval_baseline.py wer
env -i PATH="$PATH" HOME="$HOME" backend/.venv/bin/python backend/benchmark_latency.py --samples 20
# Legacy exact replay intentionally exits 4 on the current offline baseline
env -i PATH="$PATH" HOME="$HOME" backend/.venv/bin/python backend/replay.py
# Release evaluation only. Use dev during development.
VOXRAFT_EVAL_SPLIT=all node_modules/.bin/vitest run src/commandEval.test.ts
backend/.venv/bin/python backend/eval_baseline.py run --split all --json verify18.json
# This machine's cached playwright-core 1.66.0-alpha-2026-12-10 and Chromium revision 1259
PLAYWRIGHT_CORE_DIR="$HOME/.npm/_npx/31e32ef8478fbf80" node evals/browser-e2e/text-latency.mjs --runs 3
```

For another host use a directory containing node_modules/playwright-core and its matching Chromium. Use the project lockfiles for app dependencies. After authorized recording, run `backend/.venv/bin/python backend/eval_baseline.py activity path/to/export.json`. The [audio protocol](../../evals/audio-corpus/README.md) describes WER evaluation.

See [file inventory](baseline-evaluation.md#files-created). Local reports in evals/results are ignored.
