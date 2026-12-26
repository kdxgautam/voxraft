#!/usr/bin/env python3
"""Word error rate (WER) for the Voxraft real-speech corpus. Standard library only, fully offline.

WER = (substitutions + deletions + insertions) / number of reference words, computed with word-level
Levenshtein distance (all edit costs 1) after the normalisation below. Corpus WER is the micro-average
(sum of errors / sum of reference words), not the mean of per-clip WERs.

Normalisation (applied identically to reference and hypothesis):
  1. Unicode NFKC, then case-fold.
  2. Hyphens, underscores and slashes become spaces ("front-end" -> "front end").
  3. Every other character that is not a letter, digit, apostrophe or space is removed (punctuation).
  4. Apostrophes at the start or end of a word are stripped; inner ones are kept ("don't").
  5. Whitespace is collapsed and the text is split into words.
Numbers are NOT converted ("2" and "two" are different words) and there is no synonym handling.
Both choices make WER stricter, not looser.

Usage:
    python3 evals/audio-corpus/wer.py --selftest
    python3 evals/audio-corpus/wer.py --manifest evals/audio-corpus/manifest.json --hypotheses hyps.json
Hypotheses file: {"hypotheses": {"<recordingId>": "<transcript text>", ...}}.
With zero recordings the tool prints "no audio available" and reports no numbers.
"""
import argparse
import json
import re
import sys
import unicodedata
from collections import defaultdict
from pathlib import Path

NO_AUDIO_MESSAGE = 'no audio available: the corpus manifest contains zero recordings, so no WER is reported'


def normalize(text: str) -> list[str]:
    value = unicodedata.normalize('NFKC', text).casefold()
    value = re.sub(r'[-_/]', ' ', value)
    value = re.sub(r"[^\w\s']", ' ', value, flags=re.UNICODE).replace('_', ' ')
    words = [word.strip("'") for word in value.split()]
    return [word for word in words if word]


def edit_counts(reference: list[str], hypothesis: list[str]) -> tuple[int, int, int]:
    """Return (substitutions, deletions, insertions) from a minimum-cost alignment."""
    rows, cols = len(reference) + 1, len(hypothesis) + 1
    cost = [[0] * cols for _ in range(rows)]
    for i in range(rows):
        cost[i][0] = i
    for j in range(cols):
        cost[0][j] = j
    for i in range(1, rows):
        for j in range(1, cols):
            same = reference[i - 1] == hypothesis[j - 1]
            cost[i][j] = min(cost[i - 1][j - 1] + (0 if same else 1), cost[i - 1][j] + 1, cost[i][j - 1] + 1)
    i, j = len(reference), len(hypothesis)
    subs = dels = ins = 0
    while i > 0 or j > 0:
        if i > 0 and j > 0 and cost[i][j] == cost[i - 1][j - 1] + (0 if reference[i - 1] == hypothesis[j - 1] else 1):
            subs += reference[i - 1] != hypothesis[j - 1]
            i, j = i - 1, j - 1
        elif i > 0 and cost[i][j] == cost[i - 1][j] + 1:
            dels += 1
            i -= 1
        else:
            ins += 1
            j -= 1
    return subs, dels, ins


def wer_pair(reference: str, hypothesis: str) -> dict:
    ref, hyp = normalize(reference), normalize(hypothesis)
    subs, dels, ins = edit_counts(ref, hyp)
    errors = subs + dels + ins
    return {'referenceWords': len(ref), 'substitutions': subs, 'deletions': dels, 'insertions': ins, 'errors': errors,
            'wer': (errors / len(ref)) if ref else None}


def aggregate(rows: list[dict]) -> dict:
    words = sum(row['referenceWords'] for row in rows)
    errors = sum(row['errors'] for row in rows)
    return {'clips': len(rows), 'referenceWords': words, 'errors': errors, 'wer': (errors / words) if words else None}


def evaluate(manifest: dict, hypotheses: dict[str, str]) -> dict:
    recordings = manifest.get('recordings', [])
    if not recordings:
        return {'status': 'no_audio', 'message': NO_AUDIO_MESSAGE}
    rows, missing = [], []
    for item in recordings:
        text = hypotheses.get(item['id'])
        if text is None:
            missing.append(item['id'])
            continue
        rows.append({'id': item['id'], 'caseId': item.get('caseId'), 'conditions': {
            'noise': item.get('noiseCondition'), 'accent': item.get('speaker', {}).get('accentGroup'), 'microphone': item.get('microphone', {}).get('type')},
            **wer_pair(item['referenceTranscript'], text)})
    groups: dict[str, dict[str, list[dict]]] = {'noise': defaultdict(list), 'accent': defaultdict(list), 'microphone': defaultdict(list)}
    for row in rows:
        for key, value in row['conditions'].items():
            groups[key][str(value)].append(row)
    return {'status': 'ok', 'overall': aggregate(rows), 'missingHypotheses': missing, 'clips': rows,
            'byCondition': {key: {name: aggregate(items) for name, items in sorted(values.items())} for key, values in groups.items()}}


def selftest() -> list[str]:
    """Checks on tiny synthetic text. No audio, no real speakers. Returns a list of failures."""
    failures: list[str] = []

    def check(name: str, got, want):
        if got != want:
            failures.append(f'{name}: got {got!r}, want {want!r}')

    check('normalize punctuation/case', normalize("Add  Redis, then Kafka!"), ['add', 'redis', 'then', 'kafka'])
    check('normalize hyphen', normalize('front-end API'), ['front', 'end', 'api'])
    check('normalize apostrophes', normalize("don't 'quote' it"), ["don't", 'quote', 'it'])
    check('identical', wer_pair('add redis', 'Add Redis.')['wer'], 0.0)
    check('one substitution of four', wer_pair('add redis to gateway', 'add kafka to gateway')['wer'], 0.25)
    check('deletion', (wer_pair('add redis to gateway', 'add redis gateway')['deletions'], wer_pair('add redis to gateway', 'add redis gateway')['wer']), (1, 0.25))
    check('insertion', (wer_pair('add redis', 'please add redis')['insertions'], wer_pair('add redis', 'please add redis')['wer']), (1, 0.5))
    check('all wrong', wer_pair('a b', 'c d e')['wer'], 1.5)
    check('empty hypothesis', wer_pair('a b c', '')['wer'], 1.0)
    check('empty reference', wer_pair('', 'x')['wer'], None)
    check('numbers are not normalised', wer_pair('add 2 nodes', 'add two nodes')['wer'], 1 / 3)
    synthetic = {'recordings': [
        {'id': 'r1', 'referenceTranscript': 'add redis', 'noiseCondition': 'quiet', 'speaker': {'accentGroup': 'x'}, 'microphone': {'type': 'headset'}},
        {'id': 'r2', 'referenceTranscript': 'connect frontend to gateway', 'noiseCondition': 'cafe', 'speaker': {'accentGroup': 'x'}, 'microphone': {'type': 'headset'}}]}
    result = evaluate(synthetic, {'r1': 'add redis', 'r2': 'connect front end to gateway'})
    check('micro average', (result['overall']['errors'], result['overall']['referenceWords']), (2, 6))
    check('per-condition keys', sorted(result['byCondition']['noise']), ['cafe', 'quiet'])
    check('no audio', evaluate({'recordings': []}, {})['status'], 'no_audio')
    return failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--selftest', action='store_true', help='run the synthetic-text self-test and exit')
    parser.add_argument('--manifest', type=Path, default=Path(__file__).with_name('manifest.json'))
    parser.add_argument('--hypotheses', type=Path, help='JSON file with {"hypotheses": {recordingId: text}}')
    args = parser.parse_args(argv)
    if args.selftest:
        failures = selftest()
        for failure in failures:
            print('FAIL', failure)
        print('wer self-test passed (synthetic text only)' if not failures else f'{len(failures)} self-test failure(s)')
        return 1 if failures else 0
    manifest = json.loads(args.manifest.read_text(encoding='utf-8'))
    hypotheses = json.loads(args.hypotheses.read_text(encoding='utf-8')).get('hypotheses', {}) if args.hypotheses else {}
    result = evaluate(manifest, hypotheses)
    print(NO_AUDIO_MESSAGE if result['status'] == 'no_audio' else json.dumps(result, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
