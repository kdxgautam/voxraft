#!/usr/bin/env python3
"""Offline command-evaluation runner and baseline benchmark for the Voxraft backend.

Everything here is OFFLINE_DETERMINISTIC: no provider, no network, no .env files. The real backend code
(`main.plan`, the local parser, output validation, context building) runs in-process against a fake
planner client that returns recorded or hand-authored responses from the dataset. A socket guard makes
any accidental network connection raise. Results say nothing about real LLM accuracy and the timings are
in-process offline timings, NOT production latency.

    cd backend
    ./.venv/bin/python eval_baseline.py run --split dev --json dev.json      # default command is "run"
    ./.venv/bin/python eval_baseline.py run --split heldout                  # final evaluation only
    ./.venv/bin/python eval_baseline.py validate                             # dataset integrity only
    ./.venv/bin/python eval_baseline.py wer --hypotheses hyps.json           # WER (no audio -> "no audio available")
    ./.venv/bin/python eval_baseline.py audio-check                          # validate the audio corpus manifest
    ./.venv/bin/python eval_baseline.py selftest                             # guard, validator and WER self-tests

Held-out rule: never tune parsers or prompts against --split heldout results.
"""
import argparse
import asyncio
import hashlib
import importlib.util
import json
import math
import os
import re
import socket
import statistics
import sys
import tempfile
import time
import wave
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parent
REPO_DIR = BACKEND_DIR.parent
EVAL_DIR = REPO_DIR / 'evals' / 'command-eval' / 'v1'
AUDIO_DIR = REPO_DIR / 'evals' / 'audio-corpus'
RESULTS_DIR = REPO_DIR / 'evals' / 'results'
LABEL = 'OFFLINE_DETERMINISTIC / in-process (mocked provider, no network), NOT production latency'
PROVIDER_ENV = ('DATABASE_URL', 'DATABASE_URL_UNPOOLED', 'OPENAI_API_KEY', 'OPENAI_BASE_URL', 'OPENAI_PLANNER_MODEL', 'OPENAI_GENERATION_MODEL',
                'AGENTROUTER_API_KEY', 'AgentRouter_API_KEY', 'AGENTROUTER_BASE_URL', 'AGENTROUTER_MODEL', 'LLM_BASE_URL', 'LLM_API_KEY',
                'LLM_MODEL', 'OPENROUTER_API_KEY', 'GNANI_API_KEY', 'VACHANA_API_KEY')
SECRET_PATTERNS = [re.compile(pattern) for pattern in (
    r'sk-[A-Za-z0-9]{16,}', r'AKIA[0-9A-Z]{12,}', r'-----BEGIN [A-Z ]*PRIVATE KEY-----', r'(?i)bearer\s+[A-Za-z0-9._-]{20,}',
    r'(?i)postgres(?:ql)?://\S+:\S+@', r'(?i)(?:api[_-]?key|secret|password|token)["\']?\s*[:=]\s*["\'][A-Za-z0-9._/+-]{12,}', r'eyJ[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{15,}')]
CORRECTION_RE = re.compile(r'^(?:wait\b[,!:\s]*)?(?:no\b[,!:\s]*|actually\b[,\s]*|i meant\b|sorry\b[,\s]*|instead\b)', re.I)


# ----------------------------------------------------------------------------- offline guard
class NetworkBlocked(RuntimeError):
    """Raised when any code tries to open a network connection while the guard is active."""


class UnexpectedProviderCall(RuntimeError):
    """The fake planner client was called but the case supplied no planner response."""


_guard_installed = False


def install_network_guard() -> None:
    """Make every socket connection and DNS lookup raise. Idempotent. Unix-domain sockets are not touched."""
    global _guard_installed
    if _guard_installed:
        return
    original_connect = socket.socket.connect

    def blocked(*_args, **_kwargs):
        raise NetworkBlocked('network access is disabled by eval_baseline.py')

    def guarded_connect(self, address):
        if self.family in (socket.AF_INET, socket.AF_INET6):
            raise NetworkBlocked(f'network access is disabled by eval_baseline.py (connect to {address!r})')
        return original_connect(self, address)

    socket.socket.connect = guarded_connect  # type: ignore[method-assign]
    socket.socket.connect_ex = lambda self, address: blocked()  # type: ignore[method-assign]
    socket.getaddrinfo = blocked  # type: ignore[assignment]
    socket.create_connection = blocked  # type: ignore[assignment]
    _guard_installed = True


_backend: Any = None
_temp_dir: tempfile.TemporaryDirectory | None = None


def load_backend() -> Any:
    """Import backend/main.py with a scrubbed environment. No .env file is read by this module."""
    global _backend, _temp_dir
    if _backend is not None:
        return _backend
    install_network_guard()
    for name in PROVIDER_ENV:
        os.environ.pop(name, None)
    _temp_dir = tempfile.TemporaryDirectory(prefix='voxraft-eval-')
    os.environ['BOLCANVAS_DB_PATH'] = str(Path(_temp_dir.name) / 'eval.sqlite3')
    os.environ['AUTH_SECRET_KEY'] = 'offline-eval-secret-' * 3
    os.environ['OPENAI_API_KEY'] = 'offline-mock-key'  # routes like a configured production planner; the client is a fake
    os.environ['OPENAI_BASE_URL'] = 'http://offline.invalid/v1'
    sys.path.insert(0, str(BACKEND_DIR))
    import main  # noqa: PLC0415
    _backend = main
    return main


# ----------------------------------------------------------------------------- tiny JSON-schema subset validator
def validate_schema(value: Any, schema: dict, root: dict, path: str = '$') -> list[str]:
    """Supports: $ref (#/definitions/..), type (string or list), enum, pattern, minLength, minimum, required, properties, items."""
    if '$ref' in schema:
        target: Any = root
        for part in schema['$ref'].removeprefix('#/').split('/'):
            target = target[part]
        return validate_schema(value, target, root, path)
    errors: list[str] = []
    wanted = schema.get('type')
    if wanted is not None:
        kinds = wanted if isinstance(wanted, list) else [wanted]
        checks = {'null': value is None, 'string': isinstance(value, str), 'boolean': isinstance(value, bool),
                  'integer': isinstance(value, int) and not isinstance(value, bool), 'number': isinstance(value, (int, float)) and not isinstance(value, bool),
                  'array': isinstance(value, list), 'object': isinstance(value, dict)}
        if not any(checks[kind] for kind in kinds):
            return [f'{path}: expected {kinds}, got {type(value).__name__}']
    if 'enum' in schema and value not in schema['enum']:
        errors.append(f'{path}: {value!r} not in {schema["enum"]}')
    if isinstance(value, str):
        if 'pattern' in schema and not re.search(schema['pattern'], value):
            errors.append(f'{path}: {value!r} does not match {schema["pattern"]}')
        if 'minLength' in schema and len(value) < schema['minLength']:
            errors.append(f'{path}: shorter than {schema["minLength"]}')
    if isinstance(value, (int, float)) and not isinstance(value, bool) and 'minimum' in schema and value < schema['minimum']:
        errors.append(f'{path}: below minimum {schema["minimum"]}')
    if isinstance(value, dict):
        for key in schema.get('required', []):
            if key not in value:
                errors.append(f'{path}: missing required field {key!r}')
        for key, sub in schema.get('properties', {}).items():
            if key in value:
                errors.extend(validate_schema(value[key], sub, root, f'{path}.{key}'))
    if isinstance(value, list) and 'items' in schema:
        for index, item in enumerate(value):
            errors.extend(validate_schema(item, schema['items'], root, f'{path}[{index}]'))
    return errors


# ----------------------------------------------------------------------------- dataset loading and integrity
def load_freeze_module():
    spec = importlib.util.spec_from_file_location('voxraft_eval_freeze', EVAL_DIR / 'tools' / 'freeze.py')
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


def load_dataset() -> dict:
    cases: list[dict] = []
    for path in sorted((EVAL_DIR / 'cases').glob('*.json')):
        cases.extend(json.loads(path.read_text(encoding='utf-8'))['cases'])
    fixtures = {}
    for path in sorted((EVAL_DIR / 'fixtures').glob('*.json')):
        spec = json.loads(path.read_text(encoding='utf-8'))
        fixtures[spec['name']] = spec
    schema = json.loads((EVAL_DIR / 'schema.json').read_text(encoding='utf-8'))
    manifest = json.loads((EVAL_DIR / 'manifest.json').read_text(encoding='utf-8'))
    return {'cases': cases, 'fixtures': fixtures, 'schema': schema, 'manifest': manifest}


def scene_of(case: dict, fixtures: dict) -> dict:
    ref = case['initialScene']
    return ref['inline'] if 'inline' in ref else fixtures[ref['fixture']]


def check_integrity(dataset: dict | None = None) -> list[str]:
    """Structural and frozen-state checks over the whole dataset (both splits). Returns a list of issues."""
    issues: list[str] = []
    dataset = dataset or load_dataset()
    cases, fixtures, schema, manifest = dataset['cases'], dataset['fixtures'], dataset['schema'], dataset['manifest']
    issues.extend(load_freeze_module().verify(EVAL_DIR))
    ids = [case['id'] for case in cases]
    for duplicate in sorted(item for item, count in Counter(ids).items() if count > 1):
        issues.append(f'duplicate id {duplicate}')
    if len(cases) < 60:
        issues.append(f'only {len(cases)} cases (need at least 60)')
    categories = set(schema['definitions']['category']['enum'])
    present = Counter(case['category'] for case in cases)
    for missing in sorted(categories - set(present)):
        issues.append(f'category {missing} has no cases')
    for case in cases:
        issues.extend(f"{case['id']}: {error}" for error in validate_schema(case, schema, schema))
        if not case['id'].startswith(f"cmd-{case['category']}-"):
            issues.append(f"{case['id']}: id does not embed category {case['category']}")
        ref = case['initialScene']
        if ('fixture' in ref) == ('inline' in ref):
            issues.append(f"{case['id']}: initialScene needs exactly one of fixture/inline")
        elif 'fixture' in ref and ref['fixture'] not in fixtures:
            issues.append(f"{case['id']}: unknown fixture {ref['fixture']}")
        elif 'inline' in ref:
            issues.extend(f"{case['id']}.inline: {error}" for error in validate_schema(ref['inline'], schema['definitions']['sceneSpec'], schema))
        if case['knownGap'] and not case.get('knownGapNote'):
            issues.append(f"{case['id']}: knownGap without knownGapNote")
        if case['offlineExecutable'] and not case['executableIn']:
            issues.append(f"{case['id']}: offlineExecutable but executableIn is empty")
        says = [step['say'] for step in case['steps'] if 'say' in step]
        responses = case.get('backendResponses', {})
        for text, response in responses.items():
            kinds = [key for key in ('actions', 'error') if key in response]
            if len(kinds) != 1:
                issues.append(f'{case["id"]}: backend response for {text!r} needs exactly one of actions/error')
            issues.extend(f"{case['id']}.backendResponses[{text!r}]: {error}" for error in validate_schema(response, schema['definitions']['backendResponse'], schema))
        used = set(case.get('expectedVoice', {}).get('appliedTexts', [])) | set(says)
        if 'backend' in case['executableIn'] and case['offlineExecutable'] and not any(text in responses for text in used):
            issues.append(f"{case['id']}: executable in backend but has no backend response")
    for fixture_name, spec in fixtures.items():
        issues.extend(f'fixture {fixture_name}: {error}' for error in validate_schema(spec, schema['definitions']['sceneSpec'], schema))
        node_ids = {node['id'] for node in spec.get('nodes', [])}
        for edge in spec.get('edges', []):
            if edge['source'] not in node_ids or edge['target'] not in node_ids:
                issues.append(f'fixture {fixture_name}: edge {edge["id"]} references an unknown node')
    dev = {case['id'] for case in cases if case['split'] == 'dev'}
    heldout = {case['id'] for case in cases if case['split'] == 'heldout'}
    if dev & heldout:
        issues.append(f'dev and heldout overlap: {sorted(dev & heldout)}')
    if not dev or not heldout:
        issues.append('both splits must be non-empty')
    elif not 0.2 <= len(heldout) / len(cases) <= 0.4:
        issues.append(f'heldout fraction {len(heldout) / len(cases):.2f} outside 0.20-0.40')
    if set(manifest['splitAssignment']['dev']) != dev or set(manifest['splitAssignment']['heldout']) != heldout:
        issues.append('manifest splitAssignment disagrees with case files')
    for path in sorted(EVAL_DIR.rglob('*')):
        if path.is_file() and path.suffix in ('.json', '.md', '.py') and 'results' not in path.parts:
            text = path.read_text(encoding='utf-8', errors='replace')
            for pattern in SECRET_PATTERNS:
                if pattern.search(text):
                    issues.append(f'{path.relative_to(REPO_DIR)}: matches secret-looking pattern {pattern.pattern[:30]}')
    return issues


# ----------------------------------------------------------------------------- semantic action matching (mirrors src/evalHarness.ts)
def norm(value: str) -> str:
    value = re.sub(r'\bfront[\s-]?end\b', 'frontend', value.lower())
    value = re.sub(r'^(?:the|a|an)\s+', '', value)
    return re.sub(r'[.,!?]+$', '', re.sub(r'\s+', ' ', value)).strip()


REF_FIELDS = ('target', 'source', 'relativeTo', 'parent', 'container', 'edge')
LABEL_FIELDS = ('label', 'name')


class Canon:
    def __init__(self, spec: dict):
        self.labels = {node['id']: node['label'] for node in spec.get('nodes', [])}
        self.counts = Counter(norm(label) for label in self.labels.values())
        self.edges = {edge['id'] for edge in spec.get('edges', [])}

    def ref(self, value: str) -> str:
        if value in self.edges:
            return f'edge:{value}'
        label = self.labels.get(value)
        if label is None:
            return norm(value)
        return f'#{value}' if self.counts[norm(label)] > 1 else norm(label)


def canonical_action(action: dict, canon: Canon) -> dict:
    result: dict[str, Any] = {}
    for key, value in action.items():
        if value is None or key == 'id':
            continue
        if isinstance(value, str) and key in REF_FIELDS:
            result[key] = canon.ref(value)
        elif isinstance(value, str) and key in LABEL_FIELDS:
            result[key] = norm(value)
        elif isinstance(value, list) and key in ('targets', 'childContainers') and all(isinstance(item, str) for item in value):
            result[key] = sorted(canon.ref(item) for item in value)
        elif isinstance(value, str) and key in ('color', 'direction', 'shape', 'role', 'relation'):
            result[key] = value.lower()
        else:
            result[key] = value
    return result


def match_actions(actual: list[dict], expected: list[dict], canon: Canon, mode: str = 'ordered') -> list[str]:
    errors: list[str] = []
    if len(actual) != len(expected):
        errors.append(f'action count: expected {len(expected)}, got {len(actual)} ({", ".join(a.get("type", "?") for a in actual) or "none"})')
    wanted = [canonical_action(action, canon) for action in expected]
    got = [canonical_action(action, canon) for action in actual]
    normalise = lambda value: sorted(value) if isinstance(value, list) else value  # noqa: E731
    if mode == 'unordered':
        pool = list(got)
        for want in wanted:
            index = next((i for i, have in enumerate(pool) if all(normalise(have.get(k)) == normalise(v) for k, v in want.items())), None)
            if index is None:
                errors.append(f'missing action {want}')
            else:
                pool.pop(index)
        return errors
    for index, want in enumerate(wanted):
        if index >= len(got):
            break
        for key, value in want.items():
            if normalise(got[index].get(key)) != normalise(value):
                errors.append(f'action {index + 1} {key}: expected {value!r}, got {got[index].get(key)!r}')
    return errors


# ----------------------------------------------------------------------------- fake planner client and routing
class FakeResponse:
    def __init__(self, content: str):
        self.content = content

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return {'choices': [{'message': {'content': self.content}}]}


class FakePlannerClient:
    """Stands in for httpx.AsyncClient. Never opens a socket; returns queued planner contents."""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.queue: list[str] = []

    def reset(self, contents: list[str]) -> None:
        self.calls = []
        self.queue = list(contents)

    async def post(self, url: str, headers: dict | None = None, json: Any = None, **_kwargs: Any) -> FakeResponse:
        self.calls.append({'url': url, 'json': json})
        if not self.queue:
            raise UnexpectedProviderCall(f'provider called with no mocked response (call {len(self.calls)})')
        return FakeResponse(self.queue.pop(0))


def build_request(spec: dict, selection: dict | None, text: str, **extra: Any) -> dict:
    selection = selection or {}
    node_ids = {node['id'] for node in spec.get('nodes', [])}
    selected = [item for item in selection.get('nodes', []) if item in node_ids]
    edge_ids = {edge['id'] for edge in spec.get('edges', [])}
    context = spec.get('context', {})
    return {
        'text': text,
        'nodes': [{'id': n['id'], 'label': n['label'], 'x': n['x'], 'y': n['y'], 'width': 220, 'height': 82, 'shape': n.get('shape', 'rectangle')} for n in spec.get('nodes', [])],
        'edges': [{'id': e['id'], 'sourceId': e['source'], 'targetId': e['target'], 'label': e.get('label', ''), 'relation': e.get('relation', 'connection')} for e in spec.get('edges', [])],
        'containers': [{'id': c['id'], 'name': c['name'], 'nodeIds': c['nodeIds'], **({'parentId': c['parentId']} if c.get('parentId') else {})} for c in spec.get('containers', [])],
        'recent_ids': spec.get('recentIds', []),
        'recent_edge_id': spec.get('recentEdgeId'),
        'selected_node_id': selected[0] if len(selected) == 1 else None,
        'selected_node_ids': selected,
        'selected_edge_id': selection.get('edge') if selection.get('edge') in edge_ids else None,
        'diagram_context': {'type': context.get('type'), 'purpose': context.get('purpose', ''), **({'rootId': context['rootId']} if context.get('rootId') else {})},
        **extra,
    }


def planner_contents(response: dict) -> list[str]:
    if response.get('provenance') != 'authored_planner_mock':
        return []
    if response.get('plannerContents'):
        return list(response['plannerContents'])
    return [json.dumps({'actions': response.get('actions', []), 'question': response.get('question')})]


async def live_route(planner: FakePlannerClient, request: dict, contents: list[str]) -> dict:
    """Run backend plan() once. Returns path, response/error, provider calls and elapsed milliseconds (perf_counter)."""
    from fastapi import HTTPException
    main = load_backend()
    main.app.state.planner_client = planner
    planner.reset(contents)
    result: dict[str, Any] = {'response': None, 'error': None}
    start = time.perf_counter()
    try:
        result['response'] = await main.plan(main.PlanRequest(**request))
    except HTTPException as exc:
        result['error'] = {'status': exc.status_code, 'detail': exc.detail}
    except UnexpectedProviderCall as exc:
        result['error'] = {'status': None, 'detail': str(exc), 'unmocked': True}
    result['elapsed_ms'] = (time.perf_counter() - start) * 1000
    result['calls'] = list(planner.calls)
    response = result['response']
    if result['error']:
        result['path'] = 'provider_unmocked' if result['error'].get('unmocked') else 'rejected'
    elif response.get('intent_suggestion') is not None:
        result['path'] = 'intent_suggestion'
    elif response.get('question'):
        result['path'] = 'clarification'
    else:
        result['path'] = 'planner' if result['calls'] else 'local_parser'
    return result


def recorded_path(response: dict) -> str:
    if 'error' in response:
        return 'rejected'
    if response.get('question'):
        return 'clarification'
    return 'planner' if response.get('mode') == 'llm' else 'local_parser'


def backend_plan_for(case: dict) -> list[dict]:
    """The backend request this case sends in the backend runner: the final utterance, or a correction pair."""
    says = [step['say'] for step in case['steps'] if 'say' in step]
    responses = case.get('backendResponses', {})
    applied = case.get('expectedVoice', {}).get('appliedTexts')
    if case['channel'] == 'text' and len(says) == 2 and CORRECTION_RE.match(says[1]) and says[0] in responses:
        previous = responses[says[0]]
        return [{'text': says[1], 'revision_of': says[0], 'previous_actions': previous.get('served') or previous.get('actions', [])}]
    return [{'text': applied[-1] if applied else says[-1]}]


# ----------------------------------------------------------------------------- backend case runner
def percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(fraction * len(ordered)) - 1)]


async def run_backend_case(case: dict, fixtures: dict, planner: FakePlannerClient, repeats: int) -> dict:
    result: dict[str, Any] = {'id': case['id'], 'category': case['category'], 'split': case['split'], 'status': 'pass', 'mismatches': [], 'drift': [], 'timings': []}
    spec = scene_of(case, fixtures)
    canon = Canon(spec)
    step = backend_plan_for(case)[0]
    text = step['text']
    responses = case.get('backendResponses', {})
    recorded = responses.get(text)
    if recorded is None:
        result['status'] = 'skipped'
        result['reason'] = f'no backend response recorded for {text!r}'
        return result
    request = build_request(spec, case.get('selection'), **step)
    contents = planner_contents(recorded)
    live = await live_route(planner, request, contents)
    result['path'] = live['path']
    result['mockCalls'] = len(live['calls'])
    result['evidence'] = 'mock' if live['calls'] else 'deterministic'
    result['timings'].append((live['path'], live['elapsed_ms']))
    drift: list[str] = result['drift']
    mismatches: list[str] = result['mismatches']
    # 1) recorded response must still describe what the backend does
    if live['path'] != recorded_path(recorded):
        drift.append(f"recorded path {recorded_path(recorded)}, live path {live['path']} ({live['error'] or live['response']})")
    else:
        if 'error' in recorded:
            if live['error'] and (live['error']['status'] != recorded['error']['status'] or recorded['error']['detail'] not in str(live['error']['detail'])):
                drift.append(f"recorded error {recorded['error']}, live {live['error']}")
        else:
            served = recorded.get('served') or recorded.get('actions', [])
            if live['response']['actions'] != served:
                drift.append(f"recorded actions {json.dumps(served)}, live actions {json.dumps(live['response']['actions'])}")
            if live['response'].get('mode') != recorded.get('mode'):
                drift.append(f"recorded mode {recorded.get('mode')}, live mode {live['response'].get('mode')}")
            if recorded.get('question') and live['response'].get('question') != recorded['question']:
                drift.append(f"recorded question {recorded['question']!r}, live {live['response'].get('question')!r}")
    # 2) provider-call accounting and context building
    expected_calls = len(contents) if recorded.get('provenance') == 'authored_planner_mock' else 0
    if len(live['calls']) != expected_calls:
        drift.append(f"provider calls: expected {expected_calls}, got {len(live['calls'])}")
    if live['calls']:
        payload = live['calls'][0]['json']
        context = json.loads(payload['messages'][1]['content'])
        wanted_ids = sorted(node['id'] for node in spec.get('nodes', []))
        problems = []
        if context.get('command') != text:
            problems.append('command text')
        if sorted(node['id'] for node in context.get('nodes', [])) != wanted_ids:
            problems.append('node ids')
        if context.get('selected_node_id') != request['selected_node_id']:
            problems.append('selected_node_id')
        if context.get('selected_node_ids') != request['selected_node_ids']:
            problems.append('selected_node_ids')
        if context.get('diagram_context', {}).get('type') != request['diagram_context']['type']:
            problems.append('diagram type')
        if 'canvas_facts' not in context:
            problems.append('canvas_facts')
        if step.get('revision_of') and context.get('revision_of') != step['revision_of']:
            problems.append('revision_of')
        if payload.get('response_format', {}).get('json_schema', {}).get('strict') is not True:
            problems.append('strict json_schema response_format')
        if problems:
            drift.append(f"planner context missing or wrong: {', '.join(problems)}")
    # 3) case expectations
    expected_path = case['expectedExecutionPath']
    clarification = case.get('expectedClarification') or {}
    rejection = case.get('expectedRejection') or {}
    backend_expectation = None
    if expected_path in ('local_parser', 'planner'):
        backend_expectation = expected_path
    elif expected_path == 'clarification' and clarification.get('kind') == 'question':
        backend_expectation = 'clarification'
    elif expected_path == 'rejected' and rejection.get('layer') == 'backend':
        backend_expectation = 'rejected'
    if backend_expectation and live['path'] != backend_expectation:
        mismatches.append(f"path: expected {backend_expectation}, got {live['path']}")
    if rejection.get('layer') == 'backend' and live['error'] and rejection.get('messageContains') and rejection['messageContains'].lower() not in str(live['error']['detail']).lower():
        mismatches.append(f"rejection message lacks {rejection['messageContains']!r}: {live['error']['detail']}")
    if clarification.get('kind') == 'question' and live['response'] and clarification.get('questionContains') and clarification['questionContains'].lower() not in str(live['response'].get('question', '')).lower():
        mismatches.append(f"question lacks {clarification['questionContains']!r}")
    before_actions = len(mismatches)
    if 'expectedActions' in case and live['response'] is not None:
        mismatches.extend(match_actions(live['response']['actions'], case['expectedActions'], canon, case.get('actionMatch', 'ordered')))
    elif 'expectedActions' in case and live['response'] is None and case['expectedActions']:
        mismatches.append('expectedActions: backend returned no response')
    if 'expectedActions' in case:
        result['actionsCorrect'] = len(mismatches) == before_actions
    # 4) repeat timing runs (not re-verified, but a differing path counts as a failure sample)
    for _ in range(max(0, repeats - 1)):
        again = await live_route(planner, request, contents)
        result['mockCalls'] += len(again['calls'])
        result['timings'].append((again['path'], again['elapsed_ms']))
        if again['path'] != live['path'] or len(again['calls']) != len(live['calls']):
            drift.append('non-deterministic path or call count across repeats')
            break
    gap = case['knownGap'] and ('backend' in case.get('knownGapIn', case['executableIn']))
    # Frozen M0 responses are historical evidence. A known gap may be repaired
    # without rewriting its recorded response; keep that drift visible, while
    # judging the live route against the original safety expectation.
    repaired_gap_change = gap and not mismatches and case['expectedExecutionPath'] != 'visual_agent'
    if repaired_gap_change and drift:
        result['historicalDrift'] = drift.copy()
        drift.clear()
    if drift:
        result['status'] = 'knownGap' if gap and case['expectedExecutionPath'] == 'visual_agent' and live['path'] == 'rejected' else 'fail'
    elif gap:
        result['status'] = 'knownGap' if mismatches else 'knownGapFixed'
    else:
        result['status'] = 'fail' if mismatches else 'pass'
    return result


# ----------------------------------------------------------------------------- stage latency (in-process, offline)
def timed(function, samples: int) -> tuple[list[float], int]:
    durations, failures = [], 0
    for _ in range(samples):
        start = time.perf_counter()
        try:
            function()
        except Exception:
            failures += 1
        durations.append((time.perf_counter() - start) * 1000)
    return durations, failures


def stage_row(name: str, durations: list[float], failures: int) -> dict:
    return {'stage': name, 'n': len(durations), 'p50_ms': round(statistics.median(durations), 4) if durations else None,
            'p95_ms': round(percentile(durations, 0.95), 4) if durations else None, 'failures': failures}


def micro_stages(dataset: dict, cases: list[dict], samples: int) -> list[dict]:
    main = load_backend()
    fixtures = dataset['fixtures']
    local_texts, contents, requests = [], [], []
    for case in cases:
        if 'backend' not in case['executableIn'] or not case['offlineExecutable']:
            continue
        step = backend_plan_for(case)[0]
        recorded = case.get('backendResponses', {}).get(step['text'])
        if not recorded:
            continue
        spec = scene_of(case, fixtures)
        requests.append(main.PlanRequest(**build_request(spec, case.get('selection'), **step)))
        if recorded.get('provenance') == 'recorded_local_parser' and 'actions' in recorded and recorded.get('mode') == 'fallback':
            local_texts.append(step['text'])
        for content in planner_contents(recorded)[:1]:
            contents.append(content)
    rows = []
    parseable = []
    for text in local_texts:
        try:
            main.fallback(text)
            parseable.append(text)
        except ValueError:
            pass  # e.g. "undo undo" is answered by history_command() before fallback() is reached
    local_texts = parseable
    if local_texts:
        durations, failures = [], 0
        for text in local_texts:
            part, bad = timed(lambda text=text: main.fallback(text), samples)
            durations += part
            failures += bad
        rows.append(stage_row('local parser: fallback(text)', durations, failures))
    valid_contents = []
    for content in contents:
        try:
            main.parse_plan(content)
            valid_contents.append(content)
        except (ValueError, KeyError, TypeError):
            pass  # deliberately invalid planner output (negative test) is not a latency sample
    contents = valid_contents
    if contents:
        durations, failures = [], 0
        for content in contents:
            part, bad = timed(lambda content=content: main.parse_plan(content), samples)
            durations += part
            failures += bad
        rows.append(stage_row('output validation: parse_plan()+valid_actions()', durations, failures))
    if requests:
        durations, failures = [], 0
        for request in requests:
            part, bad = timed(lambda request=request: main.canvas_facts(request.nodes, request.edges, request.containers, request.diagram_context), samples)
            durations += part
            failures += bad
        rows.append(stage_row('context building: canvas_facts()', durations, failures))
        durations, failures = [], 0
        for request in requests:
            part, bad = timed(lambda request=request: main.align_planned_actions(request, [{'type': 'ADD_NODE', 'label': 'front end'}]), samples)
            durations += part
            failures += bad
        rows.append(stage_row('post-processing: align_planned_actions()', durations, failures))
    return rows


# ----------------------------------------------------------------------------- reporting
STATUSES = ('pass', 'fail', 'knownGap', 'knownGapFixed', 'skipped')


def summarize(results: list[dict]) -> list[str]:
    rows = [f"{'category':22}{'split':9}" + ''.join(f'{status:14}' for status in STATUSES) + 'total', '-' * 100]
    for key in sorted({(r['category'], r['split']) for r in results}):
        subset = [r for r in results if (r['category'], r['split']) == key]
        rows.append(f'{key[0]:22}{key[1]:9}' + ''.join(f"{sum(r['status'] == s for r in subset):<14}" for s in STATUSES) + str(len(subset)))
    for split in ('dev', 'heldout'):
        subset = [r for r in results if r['split'] == split]
        if subset:
            rows.append(f"{'TOTAL':22}{split:9}" + ''.join(f"{sum(r['status'] == s for r in subset):<14}" for s in STATUSES) + str(len(subset)))
    return rows


def resolve_results_path(name: str) -> Path:
    path = Path(name)
    path = path if path.is_absolute() else RESULTS_DIR / path
    path = path.resolve()
    if RESULTS_DIR.resolve() not in path.parents:
        raise SystemExit(f'--json must be inside {RESULTS_DIR}')
    return path


async def run_command(args: argparse.Namespace) -> int:
    dataset = load_dataset()
    issues = check_integrity(dataset)
    print(f'{LABEL}')
    print(f"dataset {dataset['manifest']['datasetVersion']} (frozen={dataset['manifest']['frozen']}) split={args.split} repeats={args.repeats}")
    print(f'integrity: {"OK" if not issues else f"{len(issues)} issue(s)"}')
    for issue in issues[:20]:
        print('  INTEGRITY', issue)
    selected = [case for case in dataset['cases'] if args.split == 'all' or case['split'] == args.split]
    planner = FakePlannerClient()
    results: list[dict] = []
    for case in selected:
        if not case['offlineExecutable'] or 'backend' not in case['executableIn']:
            results.append({'id': case['id'], 'category': case['category'], 'split': case['split'], 'status': 'skipped', 'reason': 'not executable in backend runner (frontend-only or not offline)', 'mismatches': [], 'drift': [], 'timings': []})
            continue
        try:
            results.append(await run_backend_case(case, dataset['fixtures'], planner, args.repeats))
        except Exception as exc:  # a crash in the harness or backend counts as a failure, never as a pass
            results.append({'id': case['id'], 'category': case['category'], 'split': case['split'], 'status': 'fail', 'mismatches': [f'exception: {exc!r}'], 'drift': [], 'timings': []})
    print()
    print('\n'.join(summarize(results)))
    shown = [r for r in results if r['status'] in ('fail', 'knownGap', 'knownGapFixed')]
    if shown:
        print()
    for item in shown:
        print(f"  [{item['status']}] {item['id']}")
        for line in (item['drift'] + item['mismatches'])[:4]:
            print(f'      {line}')
    timing_rows = []
    by_path: dict[str, list[float]] = defaultdict(list)
    failures_by_path: Counter = Counter()
    by_evidence = {}
    for split in ('dev', 'heldout'):
        for evidence in ('deterministic', 'mock'):
            batch = [r for r in results if r['split'] == split and r.get('evidence') == evidence]
            if batch:
                key = f'{split}/{evidence}'
                rated = [r['actionsCorrect'] for r in batch if 'actionsCorrect' in r]
                by_evidence[key] = {'cases': dict(Counter(r['status'] for r in batch)),
                                    'actionsCorrect': sum(rated), 'actionsRated': len(rated),
                                    'mockCallsIncludingRepeats': sum(r['mockCalls'] for r in batch)}
                print(key, by_evidence[key])
    for item in results:
        for path, elapsed in item['timings']:
            key = f"{item['evidence']}/{path}"
            by_path[key].append(elapsed)
            if item['status'] == 'fail':
                failures_by_path[key] += 1
    for path, values in sorted(by_path.items()):
        timing_rows.append({**stage_row(f'backend plan() end to end, path={path}', values, failures_by_path[path])})
    stages = [] if args.no_latency else micro_stages(dataset, selected, max(5, args.repeats * 10))
    if not args.no_latency:
        print(f'\nLATENCY  [{LABEL}]')
        print(f"{'stage':62}{'n':>7}{'p50 ms':>11}{'p95 ms':>11}{'failures':>10}")
        for row in timing_rows + stages:
            print(f"{row['stage']:62}{row['n']:>7}{row['p50_ms']:>11.4f}{row['p95_ms']:>11.4f}{row['failures']:>10}")
        print('p95 = nearest-rank (ceil(0.95 n)-th sorted sample). Timer: time.perf_counter. Samples are in-process, mocked-provider, single-threaded.')
    counts = Counter(r['status'] for r in results)
    print(f"\nrun totals: {dict(counts)}; failures={counts.get('fail', 0)}; integrity issues={len(issues)}")
    if args.json:
        output = {
            'label': LABEL, 'datasetName': dataset['manifest']['datasetName'], 'datasetVersion': dataset['manifest']['datasetVersion'], 'split': args.split,
            'generatedAtUtc': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'python': sys.version.split()[0], 'repeats': args.repeats,
            'integrity': {'ok': not issues, 'issues': issues},
            'totals': dict(counts),
            'byEvidence': by_evidence,
            'bySplit': {split: dict(Counter(r['status'] for r in results if r['split'] == split)) for split in ('dev', 'heldout') if any(r['split'] == split for r in results)},
            'cases': [{k: v for k, v in r.items() if k != 'timings'} for r in results],
            'latency': {'label': LABEL, 'endToEnd': timing_rows, 'stages': stages},
            'limitations': ['Planner responses are recorded local-parser outputs or hand-authored mocks; no real LLM was called.',
                            'Frontend scene-engine checks live in src/commandEval.test.ts and are not part of this report.',
                            'Latency is in-process with a mocked provider; it excludes network, STT, model and rendering time.'],
        }
        path = resolve_results_path(args.json)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(output, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
        print(f'wrote {path}')
    return 1 if counts.get('fail', 0) or issues else 0


# ----------------------------------------------------------------------------- audio corpus
def load_wer_module():
    spec = importlib.util.spec_from_file_location('voxraft_wer', AUDIO_DIR / 'wer.py')
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


def audio_check(manifest_path: Path) -> list[str]:
    """Validate the corpus manifest against its schema and, for each recording, the WAV format and links to command cases."""
    schema = json.loads((AUDIO_DIR / 'manifest.schema.json').read_text(encoding='utf-8'))
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    issues = [f'manifest: {error}' for error in validate_schema(manifest, schema, schema)]
    case_ids = {case['id'] for case in load_dataset()['cases']}
    seen: set[str] = set()
    for item in manifest.get('recordings', []):
        if item['id'] in seen:
            issues.append(f"duplicate recording id {item['id']}")
        seen.add(item['id'])
        if item.get('caseId') not in case_ids:
            issues.append(f"{item['id']}: caseId {item.get('caseId')} is not in the command dataset")
        if not item.get('consent', {}).get('speakerConsentGiven'):
            issues.append(f"{item['id']}: speaker consent is not recorded")
        wav = (manifest_path.parent / item['file']).resolve()
        if not wav.is_file():
            issues.append(f"{item['id']}: audio file {item['file']} not found")
            continue
        if hashlib.sha256(wav.read_bytes()).hexdigest() != item.get('sha256'):
            issues.append(f"{item['id']}: sha256 mismatch")
        try:
            with wave.open(str(wav), 'rb') as handle:
                if (handle.getframerate(), handle.getnchannels(), handle.getsampwidth()) != (16000, 1, 2):
                    issues.append(f"{item['id']}: expected 16 kHz mono PCM16, got {handle.getframerate()} Hz, {handle.getnchannels()} ch, {handle.getsampwidth() * 8}-bit")
        except wave.Error as exc:
            issues.append(f"{item['id']}: not a readable WAV ({exc})")
    return issues


def wer_command(args: argparse.Namespace) -> int:
    wer = load_wer_module()
    manifest = json.loads(Path(args.manifest).read_text(encoding='utf-8'))
    if not manifest.get('recordings'):
        print(wer.NO_AUDIO_MESSAGE)
        return 0
    issues = audio_check(Path(args.manifest))
    if issues:
        print('\n'.join(f'AUDIO MANIFEST ISSUE {issue}' for issue in issues))
        return 1
    hypotheses = json.loads(Path(args.hypotheses).read_text(encoding='utf-8')).get('hypotheses', {}) if args.hypotheses else {}
    result = wer.evaluate(manifest, hypotheses)
    print(json.dumps(result, indent=2))
    if args.json:
        path = resolve_results_path(args.json)
        path.write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
    return 0


# ----------------------------------------------------------------------------- Command Activity parser (real browser or voice sessions)
VOICE_LINE = re.compile(r'Voice (?P<mode>stream|rest) · total ~(?P<total>\d+) ms · speech (?P<speech>\d+) ms · recognition (?P<recognition>\d+) ms · queue (?P<queue>\d+) ms · command \+ view ~(?P<command_view>\d+) ms')
COMMAND_LINE = re.compile(r'(?P<command>.+?) · (?P<path>local parser|AI planner) · plan (?P<plan>\d+) ms · scene (?P<scene>\d+) ms · view ~(?P<view>\d+) ms')
ACTIVITY_LABEL = 'REAL_SESSION / manually captured Command Activity lines (App.tsx performance.now); not reproducible without a human or recorded audio'


def activity_lines(path: Path) -> list[str]:
    """Accept raw copied activity text, or an exported project JSON whose logs[].text holds the lines."""
    raw = path.read_text(encoding='utf-8')
    try:
        data = json.loads(raw)
    except ValueError:
        return [line.strip() for line in raw.splitlines() if line.strip()]
    logs = data.get('logs') if isinstance(data, dict) else data
    return [str(item.get('text', '')) if isinstance(item, dict) else str(item) for item in logs or []]


def stats_row(values: list[float], failures: int = 0) -> dict:
    if not values:
        return {'n': 0, 'failures': failures, 'p50': None, 'p95': None}
    return {'n': len(values), 'failures': failures, 'p50': percentile(values, 0.5), 'p95': percentile(values, 0.95), 'min': min(values), 'max': max(values)}


def summarize_activity(lines: list[str]) -> dict:
    voice: list[dict] = []
    commands: list[dict] = []
    unparsed: list[str] = []
    for line in lines:
        if match := VOICE_LINE.search(line):
            item = {key: (int(value) if value.isdigit() else value) for key, value in match.groupdict().items()}
            item['end_of_speech_to_canvas'] = item['total'] - item['speech']
            voice.append(item)
        elif match := COMMAND_LINE.fullmatch(line.strip()):
            commands.append({key: (int(value) if value.isdigit() else value) for key, value in match.groupdict().items()})
        else:
            unparsed.append(line)
    voice_metrics = ('total', 'speech', 'recognition', 'queue', 'command_view', 'end_of_speech_to_canvas')
    return {
        'label': ACTIVITY_LABEL,
        'voice': {mode: {metric: stats_row([item[metric] for item in voice if item['mode'] == mode]) for metric in voice_metrics} for mode in ('stream', 'rest')},
        'commands': {path: {metric: stats_row([item[metric] for item in commands if item['path'] == path]) for metric in ('plan', 'scene', 'view')} for path in ('local parser', 'AI planner')},
        'unparsedLines': len(unparsed),
        'caveats': ['p95 below n=20 is not meaningful', 'speech start needs a detected loud frame; utterances without it have no voice line',
                    'a failed or no-op command writes no voice line, so this file cannot give failure rates; record those from the Activity error entries separately'],
    }


def activity_command(args: argparse.Namespace) -> int:
    summary = summarize_activity(activity_lines(Path(args.file)))
    print(ACTIVITY_LABEL)
    for mode, metrics in summary['voice'].items():
        for metric, row in metrics.items():
            if row['n']:
                print(f"voice[{mode}].{metric:<26} n={row['n']:<4} p50={row['p50']} p95={row['p95']}{'  (n<20: p95 not meaningful)' if row['n'] < 20 else ''}")
    for path, metrics in summary['commands'].items():
        for metric, row in metrics.items():
            if row['n']:
                print(f"command[{path}].{metric:<8} n={row['n']:<4} p50={row['p50']} p95={row['p95']}{'  (n<20: p95 not meaningful)' if row['n'] < 20 else ''}")
    if not any(row['n'] for metrics in summary['voice'].values() for row in metrics.values()) and not any(row['n'] for metrics in summary['commands'].values() for row in metrics.values()):
        print('no Command Activity lines found in the input')
    if args.json:
        path = resolve_results_path(args.json)
        path.write_text(json.dumps(summary, indent=2) + '\n', encoding='utf-8')
        print(f'wrote {path}')
    return 0


def selftest() -> list[str]:
    failures: list[str] = []
    install_network_guard()
    try:
        socket.create_connection(('example.com', 80), timeout=1)
        failures.append('network guard did not block create_connection')
    except NetworkBlocked:
        pass
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.connect(('93.184.216.34', 80))
            failures.append('network guard did not block socket.connect')
        finally:
            s.close()
    except NetworkBlocked:
        pass
    sample = {'type': 'object', 'required': ['a'], 'properties': {'a': {'type': 'integer', 'minimum': 1}, 'b': {'type': ['string', 'null'], 'enum': ['x', None]}}}
    if validate_schema({'a': 2, 'b': None}, sample, sample):
        failures.append('validator rejected a valid document')
    if len(validate_schema({'a': 0, 'b': 'y'}, sample, sample)) != 2 or len(validate_schema({}, sample, sample)) != 1:
        failures.append('validator missed an invalid document')
    canon = Canon({'nodes': [{'id': 'a', 'label': 'Database'}, {'id': 'b', 'label': 'Database'}, {'id': 'c', 'label': 'Frontend'}]})
    if match_actions([{'type': 'DELETE_NODE', 'target': 'b'}], [{'type': 'DELETE_NODE', 'target': 'b'}], canon):
        failures.append('matcher rejected identical duplicate-label actions')
    if not match_actions([{'type': 'DELETE_NODE', 'target': 'a'}], [{'type': 'DELETE_NODE', 'target': 'b'}], canon):
        failures.append('matcher confused two nodes with the same label')
    if match_actions([{'type': 'ADD_NODE', 'label': 'front end'}], [{'type': 'ADD_NODE', 'label': 'Frontend'}], canon):
        failures.append('matcher did not canonicalise front end')
    if percentile([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 0.95) != 10 or percentile([5], 0.95) != 5:
        failures.append('percentile is not nearest-rank')
    failures.extend(f'wer: {item}' for item in load_wer_module().selftest())
    return failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command')
    run = sub.add_parser('run', help='verify dataset, run backend-side offline cases, measure in-process latency (default)')
    run.add_argument('--split', choices=('dev', 'heldout', 'all'), default='dev', help='default dev; use heldout only for final evaluation')
    run.add_argument('--repeats', type=int, default=5, help='timing repeats per case (default 5)')
    run.add_argument('--json', help=f'write results as JSON under {RESULTS_DIR}')
    run.add_argument('--no-latency', action='store_true', help='skip latency tables')
    sub.add_parser('validate', help='dataset integrity checks only')
    wer = sub.add_parser('wer', help='word error rate from a hypotheses file (reports "no audio available" when the corpus is empty)')
    wer.add_argument('--manifest', default=str(AUDIO_DIR / 'manifest.json'))
    wer.add_argument('--hypotheses')
    wer.add_argument('--json')
    check = sub.add_parser('audio-check', help='validate the audio corpus manifest')
    check.add_argument('--manifest', default=str(AUDIO_DIR / 'manifest.json'))
    sub.add_parser('selftest', help='run guard, validator, matcher and WER self-tests (synthetic text only)')
    activity = sub.add_parser('activity', help='summarize copied Command Activity lines or an exported project JSON from a real browser or voice session')
    activity.add_argument('file', help='text file of copied activity lines, or a project JSON export with logs[].text')
    activity.add_argument('--json', help=f'write the summary as JSON under {RESULTS_DIR}')
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] not in ('run', 'validate', 'wer', 'audio-check', 'selftest', 'activity', '-h', '--help'):
        argv.insert(0, 'run')
    args = parser.parse_args(argv)
    if args.command == 'run':
        if args.repeats < 1 or args.repeats > 200:
            parser.error('--repeats must be between 1 and 200')
        return asyncio.run(run_command(args))
    if args.command == 'validate':
        issues = check_integrity()
        print('\n'.join(f'INTEGRITY {issue}' for issue in issues) or 'dataset integrity OK')
        return 1 if issues else 0
    if args.command == 'wer':
        return wer_command(args)
    if args.command == 'activity':
        return activity_command(args)
    if args.command == 'audio-check':
        manifest = json.loads(Path(args.manifest).read_text(encoding='utf-8'))
        issues = audio_check(Path(args.manifest))
        print('\n'.join(f'AUDIO MANIFEST {issue}' for issue in issues) or ('no audio available: manifest is valid and contains zero recordings' if not manifest.get('recordings') else f"{len(manifest['recordings'])} recording(s) valid"))
        return 1 if issues else 0
    failures = selftest()
    print('\n'.join(f'FAIL {failure}' for failure in failures) or 'selftest passed (network guard, schema validator, action matcher, percentile, WER on synthetic text)')
    return 1 if failures else 0


if __name__ == '__main__':
    sys.exit(main())
