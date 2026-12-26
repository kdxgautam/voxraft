#!/usr/bin/env python3
"""Freeze / verify the command-eval v1 dataset (standard library only, fully offline).

    python3 evals/command-eval/v1/tools/freeze.py            # verify manifest, hashes, split rule (exit 1 on drift)
    python3 evals/command-eval/v1/tools/freeze.py --write    # AUTHORING ONLY: canonicalise files, assign splits, rewrite manifest

Split rule (deterministic, independent of any model or parser behaviour):
  * cases are grouped by category;
  * for a category with n cases, k = max(1, (3*n + 5) // 10) cases are held out (about 30 percent), and k >= 2 when n >= 5;
  * the held-out cases are the k cases with the smallest SHA-256 of "voxraft-command-eval-v1:" + id.
Once the dataset is released, never run --write again for version 1.0.0: bump the version and re-freeze instead.
"""
import argparse
import hashlib
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPLIT_SALT = 'voxraft-command-eval-v1:'
DATASET_VERSION = '1.0.0'
SCHEMA_VERSION = '1'
CREATED = '2026-12-17'
HASHED_DIRS = ('cases', 'fixtures')
HASHED_FILES = ('schema.json',)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def heldout_count(n: int) -> int:
    k = max(1, (3 * n + 5) // 10)
    return max(k, 2) if n >= 5 else k


def assign_splits(cases: list[dict]) -> dict[str, str]:
    by_category: dict[str, list[str]] = defaultdict(list)
    for case in cases:
        by_category[case['category']].append(case['id'])
    result: dict[str, str] = {}
    for category, ids in by_category.items():
        ordered = sorted(ids, key=lambda case_id: sha256_bytes((SPLIT_SALT + case_id).encode()))
        held = set(ordered[:heldout_count(len(ids))])
        for case_id in ids:
            result[case_id] = 'heldout' if case_id in held else 'dev'
    return result


def case_files(root: Path = ROOT) -> list[Path]:
    return sorted((root / 'cases').glob('*.json'))


def load_cases(root: Path = ROOT) -> list[dict]:
    cases: list[dict] = []
    for path in case_files(root):
        cases.extend(json.loads(path.read_text(encoding='utf-8'))['cases'])
    return cases


def canonical(obj) -> str:
    return json.dumps(obj, indent=2, ensure_ascii=False) + '\n'


def hashed_paths(root: Path = ROOT) -> list[Path]:
    paths = [root / name for name in HASHED_FILES]
    for directory in HASHED_DIRS:
        paths.extend(sorted((root / directory).glob('*.json')))
    return paths


def build_manifest(root: Path = ROOT) -> dict:
    cases = load_cases(root)
    files = {}
    for path in hashed_paths(root):
        data = path.read_bytes()
        entry = {'sha256': sha256_bytes(data), 'bytes': len(data)}
        if path.parent.name == 'cases':
            entry['cases'] = len(json.loads(data)['cases'])
        files[path.relative_to(root).as_posix()] = entry
    by_category: dict[str, dict[str, int]] = {}
    for case in cases:
        by_category.setdefault(case['category'], {'dev': 0, 'heldout': 0})[case['split']] += 1
    return {
        'datasetName': 'voxraft-command-eval',
        'datasetVersion': DATASET_VERSION,
        'schemaVersion': SCHEMA_VERSION,
        'created': CREATED,
        'frozen': True,
        'frozenNote': 'Frozen at creation. Held-out cases must never be used to tune parsers or prompts. Any change to a case, fixture or the schema requires a new dataset version and a regenerated manifest.',
        'splitRule': {
            'salt': SPLIT_SALT,
            'description': 'Per category, k = max(1, (3n+5)//10) cases (k >= 2 when n >= 5) with the smallest sha256(salt + id) are held out; the rest are dev.',
        },
        'files': files,
        'counts': {
            'total': len(cases),
            'bySplit': dict(Counter(case['split'] for case in cases)),
            'byCategory': {key: by_category[key] for key in sorted(by_category)},
            'byDifficulty': dict(sorted(Counter(case['difficulty'] for case in cases).items())),
            'offlineExecutable': sum(case['offlineExecutable'] for case in cases),
            'requiresExternalProvider': sum(case['requiresExternalProvider'] for case in cases),
            'knownGap': sum(case['knownGap'] for case in cases),
        },
        'splitAssignment': {
            'dev': sorted(case['id'] for case in cases if case['split'] == 'dev'),
            'heldout': sorted(case['id'] for case in cases if case['split'] == 'heldout'),
        },
    }


def write(root: Path = ROOT) -> None:
    cases = load_cases(root)
    assignment = assign_splits(cases)
    for path in case_files(root):
        document = json.loads(path.read_text(encoding='utf-8'))
        for case in document['cases']:
            case['split'] = assignment[case['id']]
        path.write_text(canonical(document), encoding='utf-8')
    for path in sorted((root / 'fixtures').glob('*.json')):
        path.write_text(canonical(json.loads(path.read_text(encoding='utf-8'))), encoding='utf-8')
    (root / 'manifest.json').write_text(canonical(build_manifest(root)), encoding='utf-8')


def verify(root: Path = ROOT) -> list[str]:
    problems: list[str] = []
    manifest_path = root / 'manifest.json'
    if not manifest_path.exists():
        return ['manifest.json is missing']
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    expected = build_manifest(root)
    if manifest.get('files') != expected['files']:
        for name in sorted(set(manifest.get('files', {})) | set(expected['files'])):
            if manifest.get('files', {}).get(name) != expected['files'].get(name):
                problems.append(f'hash or size drift: {name}')
    cases = load_cases(root)
    assignment = assign_splits(cases)
    for case in cases:
        if case['split'] != assignment[case['id']]:
            problems.append(f"split rule violated: {case['id']} is {case['split']}, rule says {assignment[case['id']]}")
    if manifest.get('counts') != expected['counts']:
        problems.append('manifest counts do not match the case files')
    if manifest.get('splitAssignment') != expected['splitAssignment']:
        problems.append('manifest splitAssignment does not match the case files')
    return problems


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--write', action='store_true', help='authoring only: canonicalise, assign splits, rewrite manifest')
    args = parser.parse_args()
    if args.write:
        write()
        print('manifest.json rewritten')
    issues = verify()
    for issue in issues:
        print('FAIL', issue)
    print('dataset frozen and consistent' if not issues else f'{len(issues)} problem(s)')
    sys.exit(1 if issues else 0)
