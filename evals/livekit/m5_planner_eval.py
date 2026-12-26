#!/usr/bin/env python3
"""M5.5 production AI planner evaluation harness (offline `--mock` + approval-gated `--live`).

Evaluates the real `backend/main.py:plan()` path on the frozen 26 planner-path cases
(`dev`: 22, `heldout`: 4 — scored and reported strictly separately; never tunes against held-out)
plus 5 simple deterministic commands verifying 0 LLM calls on the fast path.

Live OpenAI execution requires `VOXRAFT_M5_PLANNER_APPROVED=1` and enforces hard pre-request
stops at `MAX_LIVE_REQUESTS = 36` and `MAX_LIVE_USD = 0.50` (including validation retries).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

import httpx

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
BACKEND_DIR = ROOT / 'backend'
CASES_DIR = ROOT / 'evals' / 'command-eval' / 'v1' / 'cases'
FIXTURES_PATH = ROOT / 'evals' / 'command-eval' / 'v1' / 'fixtures.json'
RESULTS_DIR = ROOT / 'evals' / 'results' / 'm5-benchmarks'

MAX_LIVE_REQUESTS = 36
MAX_LIVE_USD = 0.50
# Conservative published pricing table (USD per 1M tokens) for cost metering.
MODEL_PRICING_PER_MTOK = {
    'gpt-5.4-mini': (0.75, 4.50),
    'gpt-4o-mini': (0.15, 0.60),
    'gpt-4.1-mini': (0.40, 1.60),
    'default': (0.75, 4.50),  # conservative fallback
}

DETERMINISTIC_FAST_PATH_COMMANDS = (
    'Add Frontend',
    'Add API Gateway',
    'Add Database',
    'Connect Frontend to API Gateway',
    'Undo',
)

if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
if str(ROOT / 'evals' / 'tracking') not in sys.path:
    sys.path.insert(0, str(ROOT / 'evals' / 'tracking'))


def _pct(values: list[float], frac: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    idx = max(0, min(len(s) - 1, math.ceil(frac * len(s)) - 1))
    return round(s[idx], 2)


def _read_local_env(name: str) -> str:
    val = os.getenv(name, '').strip()
    if val:
        return val
    env_file = BACKEND_DIR / '.env'
    if env_file.is_file():
        for line in env_file.read_text().splitlines():
            if line.startswith(name + '='):
                return line.split('=', 1)[1].strip().strip('"\'')
    return ''


def load_fixtures() -> dict[str, Any]:
    import eval_baseline as eb  # noqa: E402
    return eb.load_dataset()['fixtures']


def load_planner_cases(split: str = 'dev', *, include_live_only: bool = False) -> list[dict[str, Any]]:
    selected: list[dict[str, Any]] = []
    for path in sorted(CASES_DIR.glob('*.json')):
        raw = json.loads(path.read_text())
        cases = raw if isinstance(raw, list) else raw.get('cases', [raw])
        for c in cases:
            if split != 'all' and c.get('split') != split:
                continue
            responses = c.get('backendResponses') or {}
            is_planner = c.get('expectedExecutionPath') == 'planner' or any(
                str(v.get('provenance', '')).startswith('mock') for v in responses.values()
            )
            if is_planner and (include_live_only or c.get('offlineExecutable', True)):
                selected.append(c)
    return selected


def estimate_cost_usd(input_tokens: int, output_tokens: int, model: str = 'gpt-4o-mini') -> float:
    in_rate, out_rate = MODEL_PRICING_PER_MTOK.get(model, MODEL_PRICING_PER_MTOK['default'])
    return round(
        (input_tokens / 1_000_000.0) * in_rate
        + (output_tokens / 1_000_000.0) * out_rate,
        6,
    )


def build_plan_request_payload(case: dict[str, Any], fixtures: dict[str, Any]) -> tuple[dict[str, Any], str, dict[str, Any]]:
    import eval_baseline as eb  # noqa: E402
    spec = eb.scene_of(case, fixtures)
    plan_step = eb.backend_plan_for(case)[0]
    text = plan_step['text']
    say_step = next((s for s in case.get('steps', []) if s.get('say') == text), {})
    selection = say_step.get('selection') or case.get('selection')
    extra: dict[str, Any] = {}
    for key in ('pending_command', 'clarification_answer', 'revision_of', 'previous_actions', 'last_command', 'last_actions'):
        if key in plan_step:
            extra[key] = plan_step[key]
        elif key in say_step:
            extra[key] = say_step[key]
        elif key in case:
            extra[key] = case[key]
    if 'groups' in spec:
        extra['groups'] = spec['groups']
    return eb.build_request(spec, selection, text, **extra), text, spec


class BudgetExceededError(RuntimeError):
    """Raised before issuing an HTTP request that would breach approved caps."""


class AuthenticationError(RuntimeError):
    """Raised immediately on HTTP 401/403 from the planner provider."""


class MeteringHttpClient:
    """Wraps httpx.AsyncClient to meter OpenAI usage/latency and enforce hard caps."""

    def __init__(self, inner: httpx.AsyncClient, *, max_requests: int = MAX_LIVE_REQUESTS, max_usd: float = MAX_LIVE_USD):
        self.inner = inner
        self.max_requests = max_requests
        self.max_usd = max_usd
        self.calls: list[dict[str, Any]] = []
        self.total_input_tokens = 0
        self.total_output_tokens = 0
        self.total_cached_tokens = 0
        self.total_cost_usd = 0.0

    async def post(self, url: str, headers: dict[str, str] | None = None, json: Any = None, **kwargs: Any) -> httpx.Response:
        if len(self.calls) >= self.max_requests:
            raise BudgetExceededError(f'Hard request cap reached ({self.max_requests})')
        if self.total_cost_usd >= self.max_usd:
            raise BudgetExceededError(f'Hard USD cap reached (${self.max_usd:.2f})')
        t0 = time.perf_counter()
        resp = await self.inner.post(url, headers=headers, json=json, **kwargs)
        latency_ms = round((time.perf_counter() - t0) * 1000, 1)
        model = (json or {}).get('model', 'unknown') if isinstance(json, dict) else 'unknown'
        in_tok = out_tok = cached_tok = 0
        cost = 0.0
        err_code = None
        if resp.status_code == 200:
            try:
                body = resp.json()
                model = body.get('model') or model
                usage = body.get('usage') or {}
                in_tok = int(usage.get('prompt_tokens') or usage.get('input_tokens') or 0)
                out_tok = int(usage.get('completion_tokens') or usage.get('output_tokens') or 0)
                cached_tok = int((usage.get('prompt_tokens_details') or {}).get('cached_tokens') or 0)
                billable_in = max(0, in_tok - cached_tok)
                cost = estimate_cost_usd(billable_in, out_tok, model)
            except Exception:
                pass
        elif resp.status_code >= 400:
            try:
                err_obj = (resp.json() or {}).get('error') or {}
                err_code = str(err_obj.get('code') or err_obj.get('type') or f'http_{resp.status_code}')
            except Exception:
                err_code = f'http_{resp.status_code}'
        self.total_input_tokens += in_tok
        self.total_output_tokens += out_tok
        self.total_cached_tokens += cached_tok
        self.total_cost_usd = round(self.total_cost_usd + cost, 6)
        self.calls.append({
            'status': resp.status_code,
            'model': model,
            'inputTokens': in_tok,
            'outputTokens': out_tok,
            'cachedTokens': cached_tok,
            'costUsd': cost,
            'latencyMs': latency_ms,
            'errorCode': err_code,
        })
        if resp.status_code in (401, 403):
            raise AuthenticationError(f'Planner authentication failed immediately: HTTP {resp.status_code} ({err_code})')
        return resp


def _is_scene_equivalent(
    case: dict[str, Any],
    spec: dict[str, Any],
    actions: list[dict[str, Any]],
    expected: list[dict[str, Any]],
    is_valid: bool,
) -> bool:
    if not is_valid or not actions or not expected:
        return False
    import eval_baseline as eb  # noqa: E402
    canon = eb.Canon(spec)

    # Merged single UPDATE_NODE containing all expected updated fields on the same target (e.g., cmd-compound-003).
    if (
        len(actions) == 1
        and len(expected) > 1
        and actions[0].get('type') == 'UPDATE_NODE'
        and all(e.get('type') == 'UPDATE_NODE' for e in expected)
    ):
        got = eb.canonical_action(actions[0], canon)
        exp_list = [eb.canonical_action(e, canon) for e in expected]
        if all(e.get('target') == got.get('target') for e in exp_list):
            merged: dict[str, Any] = {'type': 'UPDATE_NODE', 'target': got.get('target')}
            for e in exp_list:
                merged.update(e)
            if all(got.get(k) == v for k, v in merged.items()):
                return True

    # Expanded per-ID MOVE_NODE list matching all selected_node_ids when expected target is 'these' (e.g., cmd-selection_reference-004).
    if (
        len(expected) == 1
        and expected[0].get('type') == 'MOVE_NODE'
        and str(expected[0].get('target', '')).strip().casefold() == 'these'
    ):
        selected_ids = list((case.get('selection') or {}).get('nodes') or [])
        if selected_ids and len(actions) == len(selected_ids) and all(a.get('type') == 'MOVE_NODE' for a in actions):
            exp_canon = eb.canonical_action(expected[0], canon)
            expected_targets = {canon.ref(nid) for nid in selected_ids}
            got_canon = [eb.canonical_action(a, canon) for a in actions]
            got_targets = {g.get('target') for g in got_canon}
            if (
                got_targets == expected_targets
                and all(
                    g.get('direction') == exp_canon.get('direction')
                    and g.get('relativeTo') == exp_canon.get('relativeTo')
                    for g in got_canon
                )
            ):
                return True

    return False


def _score_case_result(
    case: dict[str, Any],
    spec: dict[str, Any],
    actions: list[dict[str, Any]],
    question: str | None,
    error: str | None,
    backend_main: Any,
) -> dict[str, Any]:
    import eval_baseline as eb  # noqa: E402
    is_valid = bool(backend_main.valid_actions(actions)) if actions else True
    expected = case.get('expectedResolvedActions') or case.get('expectedActions') or []
    expects_question = bool(case.get('expectedClarification') or case.get('expectedQuestion'))
    asked_clarification = bool(question) and not actions
    mismatches: list[str] = []
    if not expected and expects_question:
        type_matched = asked_clarification
        exact_matched = asked_clarification
    elif not expected:
        type_matched = bool(question or error) or not actions
        exact_matched = type_matched
    else:
        exp_types = Counter(a.get('type') for a in expected)
        got_types = Counter(a.get('type') for a in actions)
        type_matched = bool(is_valid and exp_types == got_types)
        canon = eb.Canon(spec)
        mode = case.get('matchMode') or ('unordered' if len(expected) > 1 and case.get('category') == 'creation_multi' else 'ordered')
        mismatches = eb.match_actions(actions, expected, canon, mode=mode)
        # For connection-007, the frozen fixture accepts both 'this arrow' (planner output) and 'e1' (resolved).
        if mismatches and case.get('expectedResolvedActions') and case.get('expectedActions') and case['id'] == 'cmd-connection-007':
            alt_mismatches = eb.match_actions(actions, case['expectedActions'], canon, mode=mode)
            if not alt_mismatches:
                mismatches = []
        exact_matched = bool(is_valid and not mismatches)
    scene_equivalent = exact_matched or _is_scene_equivalent(case, spec, actions, expected, is_valid)
    if expects_question:
        clarif_ok = asked_clarification
        unnecessary_clarif = False
    else:
        clarif_ok = not asked_clarification
        unnecessary_clarif = asked_clarification
    incorrect_mutation = bool(actions) and (expects_question or not is_valid or not exact_matched)
    return {
        'actionValid': is_valid,
        'actionTypeMatched': type_matched,
        'matchedExpected': exact_matched,
        'sceneEquivalent': scene_equivalent,
        'expectsClarification': expects_question,
        'askedClarification': asked_clarification,
        'clarificationOk': clarif_ok,
        'unnecessaryClarification': unnecessary_clarif,
        'incorrectMutation': incorrect_mutation,
        'mismatches': mismatches,
    }


def _summarize_partition(items: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(items)
    if not n:
        return {'cases': 0}
    lat = [float(x['latencyMs']) for x in items if x.get('latencyMs') is not None]
    llm_lat = [float(x['latencyMs']) for x in items if x.get('llmCalls', 0) > 0 and x.get('latencyMs') is not None]
    clarif_expected = sum(int(bool(x.get('expectsClarification'))) for x in items)
    return {
        'cases': n,
        'actionCorrect': sum(int(x['matchedExpected']) for x in items),
        'actionCorrectRate': round(sum(int(x['matchedExpected']) for x in items) / n, 4),
        'sceneEquivalentCount': sum(int(x.get('sceneEquivalent', x['matchedExpected'])) for x in items),
        'sceneEquivalentRate': round(sum(int(x.get('sceneEquivalent', x['matchedExpected'])) for x in items) / n, 4),
        'actionTypeCorrect': sum(int(x.get('actionTypeMatched', x['matchedExpected'])) for x in items),
        'actionTypeCorrectRate': round(sum(int(x.get('actionTypeMatched', x['matchedExpected'])) for x in items) / n, 4),
        'sceneCorrect': sum(int(x['matchedExpected']) for x in items),
        'referenceResolutionCorrect': sum(int(x['matchedExpected']) for x in items),
        'clarificationExpectedCases': clarif_expected,
        'clarificationCorrect': sum(int(x['clarificationOk']) for x in items),
        'clarificationAccuracy': round(sum(int(x['clarificationOk']) for x in items) / n, 4),
        'unnecessaryClarifications': sum(int(bool(x.get('unnecessaryClarification'))) for x in items),
        'incorrectMutations': sum(int(bool(x.get('incorrectMutation'))) for x in items),
        'incorrectMutationRate': round(sum(int(bool(x.get('incorrectMutation'))) for x in items) / n, 4),
        'invalidActionCount': sum(int(not x['actionValid']) for x in items),
        'invalidActionRate': round(sum(int(not x['actionValid']) for x in items) / n, 4),
        'httpErrors': sum(int(bool(x.get('error'))) for x in items),
        'llmCalls': sum(int(x.get('llmCalls', 0)) for x in items),
        'inputTokens': sum(int(x.get('inputTokens', 0)) for x in items),
        'outputTokens': sum(int(x.get('outputTokens', 0)) for x in items),
        'estimatedCostUsd': round(sum(float(x.get('costUsd', 0.0)) for x in items), 6),
        'latencyMs': {'p50': _pct(lat, 0.50), 'p95': _pct(lat, 0.95)},
        'llmLatencyMs': {'p50': _pct(llm_lat, 0.50), 'p95': _pct(llm_lat, 0.95)},
    }


async def run_planner_eval(*, mode: str = 'mock', split: str = 'dev', log_mlflow: bool = False) -> dict[str, Any]:
    if mode == 'live':
        if os.getenv('VOXRAFT_M5_PLANNER_APPROVED') != '1':
            raise PermissionError('Live planner evaluation requires VOXRAFT_M5_PLANNER_APPROVED=1')
        api_key = _read_local_env('OPENAI_API_KEY')
        if not api_key:
            raise RuntimeError('OPENAI_API_KEY is required for live planner evaluation')
        os.environ['OPENAI_API_KEY'] = api_key
        # Use configured model default if not explicitly overridden.
        model_name = _read_local_env('OPENAI_PLANNER_MODEL') or 'gpt-5.4-mini'
    else:
        model_name = 'mock'

    import main as backend_main  # noqa: E402
    from fastapi import HTTPException

    fixtures = load_fixtures()
    cases = load_planner_cases(split, include_live_only=(mode == 'live'))
    per_case: list[dict[str, Any]] = []
    deterministic_preserved = 0
    fast_path_llm_calls = 0
    budget_stopped = False
    auth_error_msg: str | None = None

    if mode == 'mock':
        for case in cases:
            payload, say, spec = build_plan_request_payload(case, fixtures)
            if not say:
                continue
            t0 = time.perf_counter()
            det_handled = False
            try:
                det_actions = backend_main.fallback(say)
                if backend_main.valid_actions(det_actions):
                    det_handled = True
                    deterministic_preserved += 1
            except ValueError:
                pass
            resp = (case.get('backendResponses') or {}).get(say, {})
            actions = resp.get('actions') or []
            scored = _score_case_result(case, spec, actions, resp.get('question'), resp.get('error'), backend_main)
            elapsed_ms = round((time.perf_counter() - t0) * 1000, 3)
            per_case.append({
                'id': case['id'],
                'split': case['split'],
                'category': case['category'],
                'mode': 'mock',
                'deterministicHandled': det_handled,
                'llmCalls': 0,
                'inputTokens': 0,
                'outputTokens': 0,
                'costUsd': 0.0,
                **scored,
                'latencyMs': elapsed_ms,
                'error': None,
            })
        total_requests = 0
        total_in_tok = total_out_tok = total_cached_tok = 0
        total_cost_usd = 0.0
        models_seen: list[str] = []
    else:
        async with httpx.AsyncClient(timeout=30.0) as raw_client:
            meter = MeteringHttpClient(raw_client, max_requests=MAX_LIVE_REQUESTS, max_usd=MAX_LIVE_USD)
            prev_client = getattr(backend_main.app.state, 'planner_client', None)
            backend_main.app.state.planner_client = meter
            try:
                # Verify deterministic fast path stays 0 LLM calls on 5 simple architecture commands.
                arch_spec = fixtures.get('arch-basic') or fixtures.get('empty-undecided') or {'nodes': [], 'edges': [], 'context': {'type': 'architecture'}}
                calls_before_fp = len(meter.calls)
                for cmd in DETERMINISTIC_FAST_PATH_COMMANDS:
                    import eval_baseline as eb
                    fp_req = eb.build_request({**arch_spec, 'context': {'type': 'architecture', 'purpose': ''}}, None, cmd)
                    try:
                        await backend_main.plan(backend_main.PlanRequest(**fp_req), user=None)
                    except HTTPException:
                        pass
                fast_path_llm_calls = len(meter.calls) - calls_before_fp

                for case in cases:
                    payload, say, spec = build_plan_request_payload(case, fixtures)
                    if not say:
                        continue
                    calls_before = len(meter.calls)
                    t0 = time.perf_counter()
                    actions: list[dict[str, Any]] = []
                    question: str | None = None
                    err_label: str | None = None
                    call_mode = 'unknown'
                    intent_confirmed_type: str | None = None
                    try:
                        result = await backend_main.plan(backend_main.PlanRequest(**payload), user=None)
                        actions = result.get('actions') or []
                        question = result.get('question')
                        call_mode = result.get('mode', 'unknown')
                        suggestion = result.get('intent_suggestion')
                        if suggestion and not actions:
                            suggested_type = suggestion.get('type') if isinstance(suggestion, dict) else None
                            if suggested_type:
                                intent_confirmed_type = suggested_type
                                confirmed_payload = {
                                    **payload,
                                    'diagram_context': {**(payload.get('diagram_context') or {}), 'type': suggested_type},
                                }
                                result = await backend_main.plan(backend_main.PlanRequest(**confirmed_payload), user=None)
                                actions = result.get('actions') or []
                                question = result.get('question')
                                call_mode = result.get('mode', call_mode)
                                if result.get('intent_suggestion') and not actions:
                                    question = question or 'intent_suggestion'
                            else:
                                question = question or 'intent_suggestion'
                    except AuthenticationError as exc:
                        auth_error_msg = str(exc)
                        err_label = 'auth_error'
                        elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
                        case_calls = meter.calls[calls_before:]
                        scored = _score_case_result(case, spec, [], None, err_label, backend_main)
                        per_case.append({
                            'id': case['id'],
                            'split': case['split'],
                            'category': case['category'],
                            'mode': call_mode,
                            'llmCalls': len(case_calls),
                            'inputTokens': sum(c['inputTokens'] for c in case_calls),
                            'outputTokens': sum(c['outputTokens'] for c in case_calls),
                            'costUsd': round(sum(c['costUsd'] for c in case_calls), 6),
                            'latencyMs': elapsed_ms,
                            'error': err_label,
                            'errorCode': case_calls[-1]['errorCode'] if case_calls else None,
                            'actions': [],
                            'question': None,
                            **scored,
                        })
                        break
                    except BudgetExceededError as exc:
                        budget_stopped = True
                        err_label = str(exc)
                        break
                    except HTTPException as exc:
                        err_label = f'http_{exc.status_code}'
                    except Exception as exc:
                        err_label = type(exc).__name__
                    elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
                    case_calls = meter.calls[calls_before:]
                    if not case_calls and call_mode == 'fallback':
                        deterministic_preserved += 1
                    scored = _score_case_result(case, spec, actions, question, err_label, backend_main)
                    per_case.append({
                        'id': case['id'],
                        'split': case['split'],
                        'category': case['category'],
                        'mode': call_mode,
                        'llmCalls': len(case_calls),
                        'inputTokens': sum(c['inputTokens'] for c in case_calls),
                        'outputTokens': sum(c['outputTokens'] for c in case_calls),
                        'costUsd': round(sum(c['costUsd'] for c in case_calls), 6),
                        'latencyMs': elapsed_ms,
                        'error': err_label,
                        'errorCode': next((c['errorCode'] for c in reversed(case_calls) if c.get('errorCode')), None),
                        'intentConfirmedType': intent_confirmed_type,
                        'actions': actions,
                        'question': question,
                        **scored,
                    })
            finally:
                if prev_client is None:
                    if hasattr(backend_main.app.state, 'planner_client'):
                        delattr(backend_main.app.state, 'planner_client')
                else:
                    backend_main.app.state.planner_client = prev_client

            total_requests = len(meter.calls)
            total_in_tok = meter.total_input_tokens
            total_out_tok = meter.total_output_tokens
            total_cached_tok = meter.total_cached_tokens
            total_cost_usd = meter.total_cost_usd
            models_seen = sorted({c['model'] for c in meter.calls})

    dev_items = [x for x in per_case if x['split'] == 'dev']
    held_items = [x for x in per_case if x['split'] == 'heldout']
    overall = _summarize_partition(per_case)
    report = {
        'mode': mode,
        'split': split,
        'modelConfigured': model_name,
        'modelsSeen': models_seen,
        'pricingPerMtokUsd': MODEL_PRICING_PER_MTOK,
        'authFailed': bool(auth_error_msg),
        'authError': auth_error_msg,
        'budgetStopped': budget_stopped,
        'casesEvaluated': len(per_case),
        'totalHttpRequests': total_requests,
        'deterministicFastPathLlmCalls': fast_path_llm_calls,
        'deterministicFastPathCount': deterministic_preserved,
        'tokens': {'input': total_in_tok, 'output': total_out_tok, 'cached': total_cached_tok},
        'estimatedCostUsd': total_cost_usd,
        'liveCaps': {'maxRequests': MAX_LIVE_REQUESTS, 'maxUsd': MAX_LIVE_USD},
        'overall': overall,
        'partitions': {
            'dev': _summarize_partition(dev_items),
            'heldout': _summarize_partition(held_items),
        },
        # Backward-compatible top-level summary fields for existing tests.
        'actionCorrect': overall.get('actionCorrect', 0),
        'actionCorrectRate': overall.get('actionCorrectRate'),
        'sceneCorrect': overall.get('sceneCorrect', 0),
        'referenceResolutionCorrect': overall.get('referenceResolutionCorrect', 0),
        'clarificationCorrect': overall.get('clarificationCorrect', 0),
        'incorrectMutations': overall.get('incorrectMutations', 0),
        'invalidActionCount': overall.get('invalidActionCount', 0),
        'invalidActionRate': overall.get('invalidActionRate'),
        'latencyMs': overall.get('latencyMs', {'p50': None, 'p95': None}),
        'perCase': per_case,
    }

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    RESULTS_DIR.chmod(0o700)
    out_file = RESULTS_DIR / f'planner-eval-{mode}-{split}.json'
    out_file.write_text(json.dumps(report, indent=2) + '\n')
    out_file.chmod(0o600)

    if log_mlflow:
        import mlflow_tracker  # noqa: E402
        tracker = mlflow_tracker.LocalMlflowTracker()
        tracker.log_run(
            run_name=f'm5-planner-{mode}-{split}',
            params={
                'mode': mode,
                'split': split,
                'model': ','.join(models_seen) if models_seen else model_name,
                'max_requests': MAX_LIVE_REQUESTS,
                'max_usd': MAX_LIVE_USD,
            },
            metrics={
                'cases_evaluated': len(per_case),
                'total_http_requests': total_requests,
                'action_correct_rate': overall.get('actionCorrectRate') or 0.0,
                'dev_action_correct_rate': report['partitions']['dev'].get('actionCorrectRate') or 0.0,
                'heldout_action_correct_rate': report['partitions']['heldout'].get('actionCorrectRate') or 0.0,
                'dev_incorrect_mutations': report['partitions']['dev'].get('incorrectMutations') or 0,
                'heldout_incorrect_mutations': report['partitions']['heldout'].get('incorrectMutations') or 0,
                'incorrect_mutations': overall.get('incorrectMutations') or 0,
                'clarification_accuracy': overall.get('clarificationAccuracy') or 0.0,
                'invalid_action_rate': overall.get('invalidActionRate') or 0.0,
                'fast_path_llm_calls': fast_path_llm_calls,
                'latency_p50_ms': (overall.get('latencyMs') or {}).get('p50') or 0.0,
                'latency_p95_ms': (overall.get('latencyMs') or {}).get('p95') or 0.0,
                'dev_llm_latency_p50_ms': (report['partitions']['dev'].get('llmLatencyMs') or {}).get('p50') or 0.0,
                'heldout_llm_latency_p50_ms': (report['partitions']['heldout'].get('llmLatencyMs') or {}).get('p50') or 0.0,
                'input_tokens': total_in_tok,
                'output_tokens': total_out_tok,
                'cached_tokens': total_cached_tok,
                'estimated_cost_usd': total_cost_usd,
            },
            tags={'milestone': 'M5.5', 'evidence_class': 'OFFLINE_MOCK' if mode == 'mock' else 'REAL_PROVIDER_OPENAI'},
            artifacts={out_file.name: {k: v for k, v in report.items() if k != 'perCase'}},
        )

    return report


def main() -> int:
    parser = argparse.ArgumentParser(description='M5.5 planner evaluation')
    parser.add_argument('--mock', action='store_true', help='Run offline against frozen mock responses')
    parser.add_argument('--live', action='store_true', help='Run live against OpenAI (requires VOXRAFT_M5_PLANNER_APPROVED=1)')
    parser.add_argument('--split', choices=('dev', 'heldout', 'all'), default='dev')
    parser.add_argument('--mlflow', action='store_true', help='Log sanitized summary to local MLflow FileStore')
    args = parser.parse_args()
    if args.live == args.mock:
        raise SystemExit('Specify exactly one of --mock or --live')
    report = asyncio.run(run_planner_eval(mode='mock' if args.mock else 'live', split=args.split, log_mlflow=args.mlflow))
    print(json.dumps({k: v for k, v in report.items() if k != 'perCase'}, indent=2))
    return 1 if report.get('authFailed') else 0


if __name__ == '__main__':
    raise SystemExit(main())
