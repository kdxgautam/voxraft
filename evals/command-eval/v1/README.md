# Voxraft command evaluation dataset v1

Version **1.0.0**, created 2026-12-17, **frozen** (`manifest.json` records SHA-256 of every case file, fixture and the schema).
96 cases in 17 categories for voice and text editing commands on the canvas.

Everything in this directory runs **offline**. No case calls a provider. Two kinds of backend response are stored with the cases and
are labelled in the data (`provenance`):

- `recorded_local_parser`: the actual output of the backend's deterministic code (`backend/main.py` `plan()` and its local parsers) for that
  input. `backend/eval_baseline.py` re-runs the real backend on every run and fails if the stored response has drifted.
- `authored_planner_mock`: a response **written by hand** to look like what an LLM planner could return. It exercises validation, post-processing,
  context building and scene application. **It is not LLM output and says nothing about LLM accuracy.** No real-LLM accuracy number may be quoted from this dataset.

Cases with `offlineExecutable: false` define the expected outcome only; they need a live provider and have no result.

## Run it

```bash
# frontend: real scene engine, target resolver, control commands, voice session and queue
npx vitest run src/commandEval.test.ts                           # dev split (default)
VOXRAFT_EVAL_SPLIT=all npx vitest run src/commandEval.test.ts    # dev + heldout
VOXRAFT_EVAL_SPLIT=heldout npx vitest run src/commandEval.test.ts

# backend: real plan() routing, local parser, validation, context building, fake planner client, latency
cd backend
./.venv/bin/python eval_baseline.py run --split dev --json dev.json      # JSON goes to evals/results/ (git-ignored)
./.venv/bin/python eval_baseline.py run --split heldout                  # final evaluation only
./.venv/bin/python eval_baseline.py validate                             # integrity only
./.venv/bin/python -m pytest -q tests/test_eval_dataset.py

# verify the frozen state from the repository root (standard library only)
python3 evals/command-eval/v1/tools/freeze.py
```

`npx vitest run` (the normal gate) runs the dev split plus integrity checks. Known gaps are reported, never failing.

## Held-out rule (read before tuning anything)

- The split is recorded in every case (`split`: `dev` or `heldout`) and in `manifest.json` (`splitAssignment`).
- **Never use held-out cases or their results to tune parsers, prompts, regexes, key terms or thresholds.** Do not read held-out failure details while iterating.
  Develop against `--split dev` (the default of both runners). Run `heldout` once per candidate release, for the final number.
- Assignment rule (deterministic, independent of any model or parser): per category with `n` cases, `k = max(1, (3n+5)//10)` cases (and at least 2 when `n >= 5`)
  with the smallest `sha256("voxraft-command-eval-v1:" + id)` are held out. `tools/freeze.py` implements and checks it; a pytest checks it again.
- Dev is 65 of 96 cases and held-out is 31 (about 32 percent). Every category has at least one held-out case, and categories with five or more cases have at least two.
- Both runners print dev and held-out results separately.

## Layout

| Path | Content |
| --- | --- |
| `cases/*.json` | The cases, grouped into six files: `creation`, `editing`, `references`, `structure`, `dialogue`, `speech`. Each file is `{"schemaVersion","group","cases":[...]}`. |
| `fixtures/*.json` | Reusable starting scenes (nodes by id, label and position; edges; containers; diagram type). Cases may instead carry an `inline` scene. |
| `schema.json` | JSON Schema for a case, scene and backend response. Checked by `eval_baseline.py` with a built-in subset validator. |
| `manifest.json` | Version, created date, `frozen: true`, split rule, SHA-256 and size per file, counts, explicit split assignment. |
| `tools/freeze.py` | Verify (default) or, for authors only, rewrite the manifest and assign splits. |

## Case anatomy

```jsonc
{
  "id": "cmd-selection_reference-003",        // cmd-<category>-NNN, unique
  "category": "selection_reference",           // one of 17, see schema.json
  "difficulty": "medium",                      // easy | medium | hard
  "split": "dev",                              // dev | heldout (frozen, see manifest)
  "description": "...",
  "source": "backend/replay_cases.json#...",   // where the scenario came from, or null
  "channel": "text",                           // text | voice (voice drives the real VoiceSession and UtteranceQueue)
  "initialScene": {"fixture": "arch-basic-undecided"},   // or {"inline": {...scene...}}
  "selection": {"nodes": ["front", "gate"], "edge": null},
  "steps": [{"say": "Make these green"}],      // say, waitMs (voice timing), manualEdit, manualEditDuringPlanning, select, proposal
  "backendResponses": {"Make these green": {"provenance": "recorded_local_parser", "mode": "fallback", "actions": [...]}},
  "expectedExecutionPath": "local_parser",
  "expectedActions": [...],                    // backend level, semantic (checked by eval_baseline.py against the live backend)
  "expectedResolvedActions": [...],            // client level, after reference resolution (checked by the vitest runner)
  "expectedSceneInvariants": [...],            // scene facts after the last command (vitest runner)
  "expectedClarification": {"required": false},
  "expectedRejection": {"layer": "frontend", "messageContains": "..."},
  "expectedVoice": {"appliedTexts": [...], "errorsContain": [...]},
  "requiresExternalProvider": false,           // the full feature needs a real model/agent in production
  "offlineExecutable": true,                   // can be verified here with local code and recorded/mock responses
  "executableIn": ["frontend", "backend"],     // which runner verifies it
  "knownGap": false, "knownGapIn": ["frontend"], "knownGapNote": "..."
}
```

### Execution paths (`expectedExecutionPath`)

Paths describe production routing with a planner configured (the backend runner sets a fake key so that routing matches production, with a fake client that records every provider call).

| Path | Meaning |
| --- | --- |
| `local_parser` | Backend answered with `mode: fallback`; zero provider calls. |
| `planner` | Backend called the planner (`mode: llm`); the dataset supplies an authored response. |
| `frontend_local` | Handled in the browser (undo, redo, purpose correction, proposal apply or discard) without `/api/plan`. |
| `review_agent`, `layout_agent`, `visual_agent` | Routed by `App.tsx` to the dedicated agent endpoints. Only the routing is verified. |
| `clarification` | The user is asked something (a node choice, or a planner question) and nothing is changed yet. |
| `rejected` | Refused with a message and no scene change (`expectedRejection.layer` says whether backend or client refused). |
| `dedup_dropped` | The last delivered segment was ignored (same segment id, repeat within the window, or empty). |
| `fragment_wait` | The last segment was held as an incomplete fragment and never reached the planner. |
| `proposal_stale` | A result computed for an older canvas version was refused because the canvas changed. |

### Two action layers

- `expectedActions` is what `/api/plan` returns. References are the user's words or node ids. Compared semantically: case, articles and "front end" vs "Frontend" are ignored; ids are mapped to labels (to `#id` when a label is duplicated); extra fields are ignored; order matters unless `actionMatch` is `unordered`.
- `expectedResolvedActions` is what the client sends to the scene engine after `resolvePlannedActions` (`this` bound to the selection, labels resolved to ids).

### Scene invariants (`op`)

`nodeCount`, `edgeCount`, `hasNode`, `noNode`, `nodeLabels` (exact multiset), `hasEdge`, `noEdge`, `relative` (`left_of`, `right_of`, `above`, `below` by block centre), `noOverlap`,
`nodeProp` (`color`, `shape`, `label`, `role`), `delta` (moved by dx, dy), `position`, `positionUnchanged`, `unchanged`, `canUndo`, `canRedo`, `pastDepthDelta`,
`containerMembers`, `containerParent`, `noContainer`, `contextPurpose`. Node references are labels, or fixture ids when labels repeat. Random generated ids never appear in expectations.

### Known gaps

`knownGap: true` marks a case whose intended outcome the current code does not meet. The case never fails the build while it keeps failing in the documented way;
`knownGapNote` says why. When all expectations start to pass the runners print `knownGapFixed`; then bump the dataset version and clear the flag (do not edit v1).
`knownGapIn` limits the gap to one runner when the other runner correctly passes. Gaps are findings about the product, not defects of the dataset: expectations were
never adjusted to match behaviour.

## Semantic contract behind the expectations

Expected outcomes come from these rules. Each is stated in the product's own prompts, docs or tests, or is the plain reading of the feature.

| Rule | Source |
| --- | --- |
| Each named component becomes one block; list separators (commas, Oxford comma, "and") never merge two components. "front end" and "Frontend" are one name. | `llm_plan_detail` prompt; `docs/evaluation-2026-11-15.md` replay table |
| "before" is left of, "after" is right of; above and below are literal. | `fallback()` and `targetResolver.test.ts` |
| A reference that matches several blocks is never guessed: ask, list the candidates, change nothing. | planner prompt; `targetResolver.ts` |
| "this" is the single selected block; "these" is the multi-selection; "that" is the last edited block; conflicting pronouns ask. | `scene.ts`, `targetResolver.ts` |
| Undecided or Mixed canvases create neutral rectangles; databases become cylinders only on a confirmed Architecture canvas. | planner prompt |
| One spoken command is one undo step; undo and redo are exact; a new edit clears redo. | `scene.ts execute`, `scene.test.ts` |
| A correction replaces the previous command (full replacement plan) and only applies to an unchanged scene. | planner prompt; `App.tsx` `replaceLastEdit` |
| Incomplete speech is held up to 4 s and joined with the next segment, or the user is asked to repeat. It never reaches the planner alone. | `voiceSession.ts`; `docs/evaluation-2026-11-15.md` |
| The same segment id is applied once; same text without an id within 2 s (0.5 s for undo/redo) is a duplicate. | `voiceLogic.ts` |
| A result computed for an older scene is not applied over a newer canvas. | `App.tsx` `applyCommand` |
| Negated commands, requests with no diagram meaning, and invalid planner output change nothing. | `fallback()`; `parse_plan()` |
| Removing a connection by naming both ends removes the edge, not a block. A move must not leave blocks overlapping. | plain reading of the feature (flagged as gaps where unmet) |

## Coverage (dataset 1.0.0)

| Category | Total | dev | heldout | easy / medium / hard | offlineExecutable | requiresExternalProvider | knownGap |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| ambiguous_reference | 5 | 3 | 2 | 0 / 2 / 3 | 4 | 1 | 0 |
| compound | 5 | 3 | 2 | 0 / 1 / 4 | 4 | 5 | 0 |
| concurrent_edit | 4 | 3 | 1 | 0 / 2 / 2 | 4 | 3 | 0 |
| connection | 9 | 6 | 3 | 3 / 5 / 1 | 9 | 5 | 1 |
| correction | 5 | 3 | 2 | 1 / 1 / 3 | 5 | 2 | 0 |
| creation_multi | 8 | 6 | 2 | 0 / 5 / 3 | 7 | 3 | 1 |
| creation_simple | 5 | 3 | 2 | 3 / 2 / 0 | 5 | 1 | 0 |
| duplicate_delivery | 4 | 3 | 1 | 2 / 2 / 0 | 4 | 0 | 0 |
| duplicate_labels | 4 | 3 | 1 | 0 / 1 / 3 | 4 | 3 | 0 |
| fragment | 4 | 3 | 1 | 0 / 3 / 1 | 4 | 0 | 0 |
| nested_containers | 6 | 4 | 2 | 1 / 4 / 1 | 6 | 0 | 0 |
| rename_style | 6 | 4 | 2 | 2 / 4 / 0 | 6 | 3 | 0 |
| review_design | 6 | 4 | 2 | 3 / 3 / 0 | 6 | 4 | 2 |
| selection_reference | 8 | 6 | 2 | 3 / 3 / 2 | 8 | 1 | 0 |
| spatial | 6 | 4 | 2 | 3 / 3 / 0 | 6 | 2 | 1 |
| undo_redo | 6 | 4 | 2 | 4 / 1 / 1 | 6 | 0 | 0 |
| unsupported | 5 | 3 | 2 | 1 / 3 / 1 | 5 | 3 | 2 |
| **All** | 96 | 65 | 31 | 26 / 45 / 25 | 93 | 36 | 7 |

The manifest holds the authoritative counts; `tests/test_eval_dataset.py` checks them against the files.

## Adding or changing cases

v1.0.0 is frozen: do not edit case files, fixtures or the schema in place. To extend the dataset, create `evals/command-eval/v2/` (copy v1, bump `datasetVersion`),
keep every existing case's `split` unchanged (re-running the hash rule on a larger category would move cases between dev and held-out and contaminate the held-out set),
and assign splits only to the new cases with the same hash rule.

When authoring: use unique ids `cmd-<category>-NNN`; reference an existing fixture or an inline scene; write expectations from the semantic contract, never from what the
code currently returns; record `recorded_local_parser` responses only by running the backend, and label hand-written planner responses `authored_planner_mock`; mark a
disagreement between expectation and code as `knownGap` with a note; never put real keys, tokens, user text or personal data in cases (the integrity test scans for secret-looking strings).

## Limits

- Offline results measure the deterministic pipeline (parser, routing, validation, scene engine, target resolver, voice queue). They do not measure planner quality, speech recognition or rendering.
- Frontend routing predicates for review, layout, visual and correction phrases are read from `src/App.tsx` source text because they are not exported; the staleness and proposal guards are small
  inline checks in `App.tsx` that the harness models (cases say so). If those lines are refactored, `src/evalHarness.ts` fails loudly.
- Latency printed by `eval_baseline.py` is in-process, mocked-provider, single-threaded: **not** production latency.
