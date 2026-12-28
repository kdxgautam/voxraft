# Migration roadmap (M0.6)

M5 offline engineering, `SEC-06` closure, cleanup reconciliation, local MLflow tracking, and alternated **N6 PASS** are complete (no external M5 calls, no deployment, M6 not started). See [M5 optimization](m5-optimization.md), [M5 evaluation](m5-evaluation.md), and [readiness](readiness.md).

Approach A first ([integration-design.md](integration-design.md)): the worker owns audio, the frontend owns the scene and the command pipeline. The existing relay and REST fallback stay behind a flag until M7 sign-off. Gate IDs refer to [acceptance-criteria.md](acceptance-criteria.md); finding IDs to [reliability-audit.md](reliability-audit.md).

```mermaid
flowchart LR
    M0[M0 audit and baseline: done] --> M1[M1 infra and authenticated rooms]
    M1 --> M2[M2 streaming STT and command routing]
    M2 --> M3[M3 frontend RPC and reliable mutations]
    M3 --> M4[M4 voice interaction, recovery & reliability: done]
    M4 --> M5[M5 optimization, eval, N6 & SEC-06: offline done]
    M5 --> M6[M6 external validation & release candidate]
    M6 --> M7[M7 production deployment]
    M0 -.blockers B1 B2 B3.-> M2
```

| Milestone | Deliverables | Depends on | Exit gates | Findings addressed |
| --- | --- | --- | --- | --- |
| **M1** LiveKit infrastructure and authenticated rooms | LiveKit project and credentials in Secret Manager; hosting decision recorded (LiveKit Cloud-hosted worker first); `POST /api/livekit/token` with cookie auth, Origin check, project ownership, quotas, lease, one room per session, short TTL; worker skeleton that validates identity from job metadata and exits cleanly; `LiveKitVoiceSession` stub behind a flag; webhook or TTL lease release; fail-closed `DATABASE_URL` check | Spikes S2, S4, S5, S6, S8, S9; privacy note on audio processing | C2, C7 (partial), C8 (REL-01), C9, C10; N1 to N6 | SEC-07, SEC-10, SEC-12, REL-01, REL-04 decision |
| **M2** Streaming STT and command routing | Gnani plugin (`prisma-v3.0`, key terms) in the worker; Silero VAD and turn detection; `on_user_turn_completed` forwards final text; preemptive generation disabled; LLM request count per turn measured; hard session timer and audio metering; backend overall planner deadline; quota DB calls moved off the event loop; decision on losing interim captions; recorded audio corpus | M1; B1 and B3 started; spikes S1, S3 | L1, L2, L6, A4, C10; N-gates | SEC-04, REL-02, RC-05 |
| **M3** Frontend RPC and reliable mutations | `applyActions`, `getSceneContext`, `commitScene` with `sceneRevision`; shared mutex for voice, typed and RPC; `vx.command.submit` v1 with `commandId` cache and structured results; `commitCanvas()` before each command; `expectedRevision` for tool actions; project and session guards; App-level tests (none exist today); request size caps on `PlanRequest`; bounded list previews; true paint measurement | M2; App-level test harness first | C1, C3, C4, C5, L3, L7; N-gates | RC-01 to RC-04, RC-06, SEC-05, REL-09, REL-10 |
| **M4** Voice interaction, recovery and reliability *(revised non-conversational scope; offline complete)* | M4.1 corpus annotation addendum (`annotations-v1.1.json`) & mock matcher normalization; M4.2 zero-LLM voice clarification state machine (`src/clarification.ts`, TTL/revision/project/candidate guards, replacement detection); M4.3 bounded serial RPC & gateway FIFO queues; M4.4 9-mode session recovery (`pipeline_reconnecting`, 15 s watchdog, bounded STT restart, `visibilitychange` lease renewal, `cancelBySession`, reload tombstones); M4.5 configurable endpointing (`adaptive` default); M4.6 8-stage startup instrumentation; M4.7 receipt-grounded UX states; M4.8 15-scenario reliability suite. **No conversational LLM, no conversational memory, no TTS.** | M3 | 15-scenario offline suite green; bounded Cloud verification awaiting separate approval | REL-10 (recovery), RC-05 (endpointing), UX grounding |
| **M5** Evaluation and performance optimization *(complete; Proposal C pending audio)* | M5.1 HTTP session pooling + IPv4 & worker `single_peer_connection` controls; M5.2 idempotent verified cleanup, retries, backoff, dedup, orphan-lease sweep, `reconcile_startup()`; M5.3/M5.4 partition-separated speech & ABBA endpointing harnesses (**Proposal B PASS**); M5.5 **live `gpt-5.4-mini` planner eval** (`heldout` `4/4`, `$0.020592`); M5.6 **N6 PASS** (`45.2/61.3 ms` vs `48.3/67.1 ms`); M5.7 local MLflow FileStore; M5.8 **`SEC-06` fixed (`0` xfails)**, live PG16 verified; **Proposal A PASS** (`4/4` clean) | M4 | N6 PASS, 0 xfails, Proposal A & B PASS, live planner baseline recorded | SEC-06, REL-10/12 (reconciliation), N6 |
| **M6** Release-candidate hardening *(offline + PG16 complete)* | Dev-split planner prompt fixes (`before→left`/`after→right`, edge direction/arrowhead), 2-step `intent_suggestion` & `sceneEquivalent` eval support; `SEC-03` IP-bound lockout & global-first quotas; `SEC-10` prod `GNANI_MOCK_TRANSCRIPT` guard; `REL-06` `BIGINT` timestamps & PG `FOR UPDATE` project-limit lock + CI `postgres:16-alpine` job; `REL-11` `X-Request-Id` & redacted structured JSON error logs; `C9` sentinel scan; offline `R5` 200-command load check. See [m6-hardening.md](m6-hardening.md). | M5 | `244` backend/eval + `4/4` PG16 + `55` worker + `293` frontend + `0` xfails | SEC-03, SEC-10, REL-06, REL-08 (CI PG/freeze), REL-11, C9 |
| **M7** Production deployment preparation *(complete; live provisioning pending)* | Closed `SEC-07/08/09`, `REL-03/05/07/08`, added `GET /api/ready`, `voice_agent/Dockerfile`, `.github/dependabot.yml`, secret scan & worker CI job, measured container RSS (`app: 68.96 MiB`, `worker: 132.5 MiB`), reconciled [deployment.md](../deployment.md), and wrote [runbook.md](runbook.md) (legacy kept as 1-env-var rollback fallback). | M6 | Both Docker images built & smoke-tested; `5/5` PG16; `0` xfails; runbook complete | SEC-07, SEC-08, SEC-09, REL-03, REL-05, REL-07, REL-08 |

## Cross-cutting rules

- Each milestone starts by running the N-gates and ends with a short report that restates the baseline numbers it compared against.
- The frontend scene stays canonical. The worker never holds scene state beyond a cached summary tied to a `revision`.
- Do not remove the current relay or the REST fallback before M7 sign-off.
- Tune parsers, prompts and thresholds only against the dev split; run held-out once per release candidate.
- Any new LLM call on the command path needs a documented reason and a measured request count (L6).

## Readiness and open work

The infrastructure scope is ready to plan. Resolve hosting and data handling before provisioning. Keep M2 transcript forwarding in shadow mode until M3 receipt and revision gates pass. Repeat N6 on matched controls before accepting any runtime change. B1 to B3 constrain voice and planner comparisons, and can run independently of isolated room work.

1. Decide whether to approve the planner run in [baseline-evaluation.md](baseline-evaluation.md#4-class-3-real-provider-not-run) (36 initial requests, proposed $0.50 stop may truncate retries).
2. Collect the B1 real-voice baseline (30 or more utterances) with the existing app and `eval_baseline.py activity`.
3. Decide the hosting and credential trade-off (LiveKit Cloud-hosted worker versus self-hosted) so M1 can proceed.
4. Triage the seven known gaps and the five xfail findings into milestones, or accept them as-is.
