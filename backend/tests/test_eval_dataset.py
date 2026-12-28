"""Integrity tests for the frozen command-eval dataset (evals/command-eval/v1) and the offline eval tooling.

Nothing here imports backend/main.py or touches the network. Checks that need the network guard or the real
backend run in a subprocess so the guard and the scrubbed environment never leak into other tests.
"""
import hashlib
import importlib.util
import json
import re
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import eval_baseline as eb  # noqa: E402

BACKEND = Path(__file__).resolve().parents[1]
EVAL = eb.EVAL_DIR
SCHEMA = json.loads((EVAL / 'schema.json').read_text())
REQUIRED = SCHEMA['required']


@pytest.fixture(scope='module')
def dataset():
    return eb.load_dataset()


def run_tool(*args: str, timeout: int = 180) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(BACKEND / 'eval_baseline.py'), *args], cwd=BACKEND, capture_output=True, text=True, timeout=timeout)


def test_dataset_passes_every_integrity_check(dataset):
    assert eb.check_integrity(dataset) == []


def test_size_ids_and_required_fields(dataset):
    cases = dataset['cases']
    assert len(cases) >= 60
    ids = [case['id'] for case in cases]
    assert len(ids) == len(set(ids))
    for case in cases:
        assert re.fullmatch(r'cmd-[a-z_]+-\d{3}', case['id'])
        assert case['id'].startswith(f"cmd-{case['category']}-")
        assert not [field for field in REQUIRED if field not in case], case['id']
        assert case['difficulty'] in ('easy', 'medium', 'hard')
        assert isinstance(case['requiresExternalProvider'], bool) and isinstance(case['offlineExecutable'], bool)


def test_every_category_is_present_with_all_difficulties_somewhere(dataset):
    required = set(SCHEMA['definitions']['category']['enum'])
    counts = Counter(case['category'] for case in dataset['cases'])
    assert set(counts) == required
    assert all(count >= 3 for count in counts.values())
    assert {case['difficulty'] for case in dataset['cases']} == {'easy', 'medium', 'hard'}


def test_splits_are_disjoint_stratified_and_roughly_70_30(dataset):
    cases = dataset['cases']
    dev = {case['id'] for case in cases if case['split'] == 'dev'}
    heldout = {case['id'] for case in cases if case['split'] == 'heldout'}
    assert dev and heldout and not dev & heldout and dev | heldout == {case['id'] for case in cases}
    assert 0.2 <= len(heldout) / len(cases) <= 0.4
    per_category = Counter(case['category'] for case in cases)
    per_heldout = Counter(case['category'] for case in cases if case['split'] == 'heldout')
    for category, total in per_category.items():
        assert per_heldout[category] >= 1, category
        if total >= 5:
            assert per_heldout[category] >= 2, category
        assert per_heldout[category] < total, category


def test_split_follows_the_documented_hash_rule(dataset):
    freeze = eb.load_freeze_module()
    assignment = freeze.assign_splits(dataset['cases'])
    assert all(case['split'] == assignment[case['id']] for case in dataset['cases'])
    manual = sorted(case['id'] for case in dataset['cases'] if case['category'] == 'compound')
    ranked = sorted(manual, key=lambda case_id: hashlib.sha256(('voxraft-command-eval-v1:' + case_id).encode()).hexdigest())
    held = {case['id'] for case in dataset['cases'] if case['category'] == 'compound' and case['split'] == 'heldout'}
    assert held == set(ranked[:len(held)])


def test_manifest_hashes_match_files_and_state_frozen(dataset):
    manifest = dataset['manifest']
    assert manifest['datasetVersion'] == '1.0.0' and manifest['created'] == '2026-12-17' and manifest['frozen'] is True
    assert manifest['schemaVersion'] == '1'
    for name, entry in manifest['files'].items():
        assert hashlib.sha256((EVAL / name).read_bytes()).hexdigest() == entry['sha256'], name
    on_disk = {path.relative_to(EVAL).as_posix() for path in list((EVAL / 'cases').glob('*.json')) + list((EVAL / 'fixtures').glob('*.json'))} | {'schema.json'}
    assert set(manifest['files']) == on_disk
    assert manifest['counts']['total'] == len(dataset['cases'])
    assert sum(sum(split.values()) for split in manifest['counts']['byCategory'].values()) == len(dataset['cases'])


def test_no_secret_looking_strings_in_dataset_files():
    hits = []
    for path in EVAL.rglob('*'):
        if path.is_file() and path.suffix in ('.json', '.md', '.py'):
            text = path.read_text(errors='replace')
            hits += [f'{path.name}: {pattern.pattern[:25]}' for pattern in eb.SECRET_PATTERNS if pattern.search(text)]
    assert hits == []
    # the pattern list itself must catch obvious credentials
    assert any(pattern.search('sk-abcdefghijklmnopqrstuvwxyz123456') for pattern in eb.SECRET_PATTERNS)
    assert any(pattern.search('postgresql://user:pw@host/db') for pattern in eb.SECRET_PATTERNS)


def test_known_gaps_are_documented_and_backend_responses_are_labelled(dataset):
    gaps = [case for case in dataset['cases'] if case['knownGap']]
    assert gaps and all(len(case['knownGapNote']) > 40 for case in gaps)
    for case in dataset['cases']:
        for response in case.get('backendResponses', {}).values():
            assert response['provenance'] in ('recorded_local_parser', 'authored_planner_mock')
        if any(r.get('mode') == 'llm' for r in case.get('backendResponses', {}).values()):
            assert case['requiresExternalProvider'] is True


def test_fixtures_are_consistent(dataset):
    for name, spec in dataset['fixtures'].items():
        ids = [node['id'] for node in spec['nodes']]
        assert len(ids) == len(set(ids)), name
        for edge in spec['edges']:
            assert edge['source'] in ids and edge['target'] in ids, name
        for container in spec.get('containers', []):
            assert set(container['nodeIds']) <= set(ids), name


def test_corruption_is_detected(tmp_path):
    copy = tmp_path / 'v1'
    shutil.copytree(EVAL, copy)
    freeze = eb.load_freeze_module()
    assert freeze.verify(copy) == []
    first = sorted((copy / 'cases').glob('*.json'))[0]
    document = json.loads(first.read_text())
    document['cases'][0]['description'] += ' (edited)'
    first.write_text(json.dumps(document, indent=2) + '\n')
    assert any('hash or size drift' in problem for problem in freeze.verify(copy))
    document['cases'][1]['split'] = 'heldout' if document['cases'][1]['split'] == 'dev' else 'dev'
    first.write_text(json.dumps(document, indent=2) + '\n')
    assert any('split rule violated' in problem for problem in freeze.verify(copy))


def test_schema_validator_rejects_bad_cases(dataset):
    good = json.loads(json.dumps(dataset['cases'][0]))
    assert eb.validate_schema(good, SCHEMA, SCHEMA) == []
    broken = dict(good)
    del broken['expectedExecutionPath']
    assert any('expectedExecutionPath' in error for error in eb.validate_schema(broken, SCHEMA, SCHEMA))
    assert eb.validate_schema({**good, 'split': 'test'}, SCHEMA, SCHEMA)
    assert eb.validate_schema({**good, 'id': 'case-1'}, SCHEMA, SCHEMA)
    assert eb.validate_schema({**good, 'expectedExecutionPath': 'magic'}, SCHEMA, SCHEMA)


def test_action_matcher_is_semantic_not_literal():
    canon = eb.Canon({'nodes': [{'id': 'front', 'label': 'Frontend'}, {'id': 'a', 'label': 'Auth'}, {'id': 'b', 'label': 'Auth'}], 'edges': []})
    assert eb.match_actions([{'type': 'ADD_NODE', 'label': 'front end'}], [{'type': 'ADD_NODE', 'label': 'Frontend'}], canon) == []
    assert eb.match_actions([{'type': 'MOVE_NODE', 'target': 'front', 'direction': 'left'}], [{'type': 'MOVE_NODE', 'target': 'the Frontend', 'direction': 'left'}], canon) == []
    assert eb.match_actions([{'type': 'DELETE_NODE', 'target': 'a'}], [{'type': 'DELETE_NODE', 'target': 'b'}], canon)
    assert eb.match_actions([{'type': 'ADD_NODE', 'label': 'A B'}], [{'type': 'ADD_NODE', 'label': 'A'}, {'type': 'ADD_NODE', 'label': 'B'}], canon)


def test_results_path_must_stay_inside_results_dir():
    assert eb.resolve_results_path('x.json').parent == eb.RESULTS_DIR.resolve()
    with pytest.raises(SystemExit):
        eb.resolve_results_path('../escape.json')
    with pytest.raises(SystemExit):
        eb.resolve_results_path('/tmp/escape.json')
    ignore = (eb.RESULTS_DIR / '.gitignore').read_text().split()
    assert ignore == ['*', '!.gitignore', '!.gitkeep'] and (eb.RESULTS_DIR / '.gitkeep').exists()


def test_audio_corpus_manifest_and_isolated_empty_fixture(tmp_path):
    manifest = json.loads((eb.AUDIO_DIR / 'manifest.json').read_text())
    schema = json.loads((eb.AUDIO_DIR / 'manifest.schema.json').read_text())
    assert eb.validate_schema(manifest, schema, schema) == []
    template = json.loads((eb.AUDIO_DIR / 'manifest.template.json').read_text())
    assert eb.validate_schema(template, schema, schema) == []
    assert template['status'] == 'template'
    if (eb.AUDIO_DIR / 'audio' / 'rec-0001.wav').exists():
        assert eb.audio_check(eb.AUDIO_DIR / 'manifest.json') == []
    empty = {**manifest, 'status': 'empty', 'recordings': []}
    empty_path = tmp_path / 'manifest.json'
    empty_path.write_text(json.dumps(empty))
    assert eb.audio_check(empty_path) == []
    done = run_tool('wer', '--manifest', str(empty_path))
    assert done.returncode == 0 and 'no audio available' in done.stdout
    assert not re.search(r'\d+(\.\d+)?\s*%', done.stdout)


def test_wer_module_self_test_and_known_values():
    spec = importlib.util.spec_from_file_location('wer', eb.AUDIO_DIR / 'wer.py')
    wer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(wer)
    assert wer.selftest() == []
    assert wer.wer_pair('add redis to the gateway', 'add kafka to gateway') == {'referenceWords': 5, 'substitutions': 1, 'deletions': 1, 'insertions': 0, 'errors': 2, 'wer': 0.4}


def test_selftest_and_dev_run_work_offline_in_a_subprocess():
    selftest = run_tool('selftest')
    assert selftest.returncode == 0, selftest.stdout + selftest.stderr
    done = run_tool('run', '--split', 'dev', '--repeats', '1', '--no-latency')
    assert done.returncode == 0, done.stdout + done.stderr
    assert 'OFFLINE_DETERMINISTIC' in done.stdout and 'failures=0' in done.stdout and 'integrity: OK' in done.stdout
    assert 'heldout' not in done.stdout.split('run totals')[0].split('category')[-1].replace('TOTAL', '')


def test_runner_detects_drift_in_a_recorded_response(tmp_path):
    """Negative control: a recorded local-parser response that no longer matches the backend must fail the run."""
    script = (
        "import asyncio, json, sys; sys.path.insert(0, '.'); import eval_baseline as eb\n"
        "data = eb.load_dataset(); case = json.loads(json.dumps(next(c for c in data['cases'] if c['id'] == 'cmd-creation_simple-001')))\n"
        "case['backendResponses']['Add Redis']['actions'][0]['label'] = 'Kafka'\n"
        "res = asyncio.run(eb.run_backend_case(case, data['fixtures'], eb.FakePlannerClient(), 1))\n"
        "print(res['status'], bool(res['drift']))\n"
        "case['expectedActions'] = [{'type': 'ADD_NODE', 'label': 'Kafka'}]; case['backendResponses']['Add Redis']['actions'][0]['label'] = 'Redis'\n"
        "res = asyncio.run(eb.run_backend_case(case, data['fixtures'], eb.FakePlannerClient(), 1))\n"
        "print(res['status'], bool(res['mismatches']))\n"
        "case['knownGap'] = True; case['knownGapNote'] = 'x' * 50\n"
        "print(asyncio.run(eb.run_backend_case(case, data['fixtures'], eb.FakePlannerClient(), 1))['status'])\n"
    )
    done = subprocess.run([sys.executable, '-c', script], cwd=BACKEND, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    assert done.stdout.split() == ['fail', 'True', 'fail', 'True', 'knownGap']
