#!/usr/bin/env python3
"""Offline scorer for M3.2 generalization & ablation runs (Configs A, B, C).

Reuses evals/audio-corpus/wer.py normalization and alignment. Measures WER, technical
entity recall, incorrect vocabulary substitutions (keyterm over-biasing), turn integrity
(including rec-0027 expected fragment drop), and per-stage receipt latencies split by
partition (overall, previously_tested, unseen_corpus, challenge).
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
AUDIO_DIR = ROOT / 'evals' / 'audio-corpus'
if str(AUDIO_DIR) not in sys.path:
    sys.path.insert(0, str(AUDIO_DIR))

from wer import normalize, wer_pair  # noqa: E402

ENTITIES: dict[str, tuple[str, ...]] = {
    'redis': ('redis',),
    'frontend': ('frontend', 'front end'),
    'api gateway': ('api gateway',),
    'gateway': ('gateway',),
    'auth service': ('auth service',),
    'authentication service': ('authentication service',),
    'order service': ('order service',),
    'postgresql': ('postgresql', 'postgres', 'postgre sql'),
    'database': ('database',),
    'backend': ('backend', 'back end'),
    'web app': ('web app',),
    'platform': ('platform',),
    'data': ('data',),
    'api': ('api',),
    'cache': ('cache',),
    # Independent challenge terms
    'clickhouse': ('clickhouse', 'click house'),
    'temporal': ('temporal',),
    'valkey': ('valkey',),
}

EXPECTED_FRAGMENT_DROPS = {'rec-0027'}


def percentile(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[max(0, math.ceil(fraction * len(ordered)) - 1)], 1)


def phrase_present(text: str, aliases: tuple[str, ...]) -> bool:
    words = ' ' + ' '.join(normalize(text)) + ' '
    return any(' ' + ' '.join(normalize(alias)) + ' ' in words for alias in aliases)


def _match_entities(text: str) -> set[str]:
    """Match expected technical entities without double-counting sub-spans."""
    hits: set[str] = set()
    for name, aliases in ENTITIES.items():
        if name == 'gateway' and phrase_present(text, ENTITIES['api gateway']):
            continue
        if name == 'api' and phrase_present(text, ENTITIES['api gateway']):
            continue
        if phrase_present(text, aliases):
            hits.add(name)
    return hits


def detect_vocab_substitutions(
    reference: str,
    hypothesis: str,
    boosted_keyterms: list[str] | tuple[str, ...],
) -> list[dict]:
    """Detect boosted keyterms appearing in hypothesis that were absent from reference.

    Flags over-biasing such as 'Add Reddish' -> 'Add Redis' when 'Redis' is boosted.
    """
    ref_words = normalize(reference)
    hyp_words = normalize(hypothesis)
    if not boosted_keyterms or not hyp_words:
        return []
    ref_str = ' ' + ' '.join(ref_words) + ' '
    hyp_str = ' ' + ' '.join(hyp_words) + ' '

    # Single-word Levenshtein alignment to attach the replaced reference span where possible.
    m, n = len(ref_words), len(hyp_words)
    dp = [[0] * (n + 1) for _ in range(m + 1)]
    for i in range(m + 1):
        dp[i][0] = i
    for j in range(n + 1):
        dp[0][j] = j
    for i in range(1, m + 1):
        for j in range(1, n + 1):
            cost = 0 if ref_words[i - 1] == hyp_words[j - 1] else 1
            dp[i][j] = min(dp[i - 1][j - 1] + cost, dp[i - 1][j] + 1, dp[i][j - 1] + 1)
    aligned_subs: dict[str, list[str]] = {}
    i, j = m, n
    while i > 0 or j > 0:
        if i > 0 and j > 0 and dp[i][j] == dp[i - 1][j - 1] + (0 if ref_words[i - 1] == hyp_words[j - 1] else 1):
            if ref_words[i - 1] != hyp_words[j - 1]:
                aligned_subs.setdefault(hyp_words[j - 1], []).append(ref_words[i - 1])
            i -= 1
            j -= 1
        elif i > 0 and dp[i][j] == dp[i - 1][j] + 1:
            i -= 1
        else:
            j -= 1

    seen: set[str] = set()
    findings: list[dict] = []
    for term in boosted_keyterms:
        norm_term = ' '.join(normalize(term))
        if not norm_term or norm_term in seen:
            continue
        needle = ' ' + norm_term + ' '
        if needle in hyp_str and needle not in ref_str:
            seen.add(norm_term)
            span = aligned_subs.get(norm_term, [None])[0] if ' ' not in norm_term else None
            findings.append({'referenceSpan': span, 'substitutedTerm': term})
    return findings


def _summarize_partition(clips: list[dict]) -> dict:
    ref_words = sum(c['referenceWords'] for c in clips)
    errors = sum(c['errors'] for c in clips)
    entity_hits = sum(c['entityHits'] for c in clips)
    entity_total = sum(c['entityTotal'] for c in clips)
    entity_exact_clips = sum(1 for c in clips if c['entityExact'])
    vocab_sub_count = sum(len(c['vocabSubstitutions']) for c in clips)
    vocab_sub_clips = sum(1 for c in clips if c['vocabSubstitutions'])
    actionable = [c for c in clips if not c['expectedFragmentDrop']]
    fragment_clips = [c for c in clips if c['expectedFragmentDrop']]
    end_to_final = [c['speechEndToFinalMs'] for c in clips if c['speechEndToFinalMs'] is not None]
    final_to_turn = [c['finalToTurnMs'] for c in actionable if c['finalToTurnMs'] is not None]
    end_to_turn = [c['speechEndToTurnMs'] for c in actionable if c['speechEndToTurnMs'] is not None]
    return {
        'clips': len(clips),
        'referenceWords': ref_words,
        'errors': errors,
        'wer': round(errors / ref_words, 4) if ref_words else None,
        'entityHits': entity_hits,
        'entityTotal': entity_total,
        'entityRecall': round(entity_hits / entity_total, 4) if entity_total else None,
        'entityExactClipRate': round(entity_exact_clips / len(clips), 4) if clips else None,
        'vocabSubstitutionCount': vocab_sub_count,
        'vocabSubstitutionClips': vocab_sub_clips,
        'vocabSubstitutionRate': round(vocab_sub_clips / len(clips), 4) if clips else None,
        'turnsComplete': sum(1 for c in actionable if c['turnCount'] == 1),
        'turnsExpected': len(actionable),
        'prematureTurns': sum(1 for c in actionable if c['prematureTurn']),
        'duplicateTurns': sum(c['duplicateTurns'] for c in actionable),
        'missingTurns': sum(1 for c in actionable if c['turnCount'] == 0),
        'fragmentDropsCorrect': sum(1 for c in fragment_clips if c['turnCount'] == 0),
        'fragmentDropsExpected': len(fragment_clips),
        'latencyMs': {
            'speechEndToFinal': {'p50': percentile(end_to_final, 0.5), 'p95': percentile(end_to_final, 0.95), 'n': len(end_to_final)},
            'finalToTurn': {'p50': percentile(final_to_turn, 0.5), 'p95': percentile(final_to_turn, 0.95), 'n': len(final_to_turn)},
            'speechEndToTurn': {'p50': percentile(end_to_turn, 0.5), 'p95': percentile(end_to_turn, 0.95), 'n': len(end_to_turn)},
        },
    }


def score_ablation_arm(
    arm_name: str,
    adaptation_mode: str,
    batch_runs: dict[str, dict],
    schedule_plan: dict,
    manifest_rows: dict[str, dict],
    boosted_keyterms: list[str] | tuple[str, ...] = (),
) -> dict:
    """Score one matched ablation arm (A/B/C) across all scheduled batches."""
    clip_reports: list[dict] = []
    for batch in schedule_plan['batches']:
        bid = batch['id']
        run = batch_runs.get(bid)
        if not run or not isinstance(run.get('playbackStartMs'), (int, float)):
            raise ValueError(f'{arm_name}/{bid}: missing batch run or playbackStartMs')
        start = float(run['playbackStartMs'])
        events = [e for e in run.get('events', []) if isinstance(e.get('atMs'), (int, float))]
        schedule = batch['schedule']
        for idx, item in enumerate(schedule):
            sid = item['id']
            row = manifest_rows[sid]
            lower = start + item['startFrame'] / 16
            upper = (start + schedule[idx + 1]['startFrame'] / 16) if idx + 1 < len(schedule) else float('inf')
            window = [e for e in events if lower <= e['atMs'] < upper]
            finals = [e for e in window if e.get('kind') == 'final_segment' and e.get('text')]
            turns = [e for e in window if e.get('kind') == 'turn' and e.get('text')]
            seen_segments: set[str] = set()
            parts: list[str] = []
            for e in finals:
                seg_id = e.get('segmentId')
                if seg_id and seg_id in seen_segments:
                    continue
                if seg_id:
                    seen_segments.add(seg_id)
                parts.append(str(e['text']))
            hypothesis = ' '.join(parts)
            reference = row['referenceTranscript']
            wer_info = wer_pair(reference, hypothesis)
            expected_entities = _match_entities(reference)
            predicted_entities = _match_entities(hypothesis)
            vocab_subs = detect_vocab_substitutions(reference, hypothesis, boosted_keyterms)
            speech_end = start + item['speechEndFrame'] / 16
            seen_turn_texts: set[tuple[str, ...]] = set()
            dup_turns = 0
            for t in turns:
                key = tuple(normalize(str(t['text'])))
                if key in seen_turn_texts:
                    dup_turns += 1
                seen_turn_texts.add(key)
            expected_drop = sid in EXPECTED_FRAGMENT_DROPS
            premature = (not expected_drop) and bool(len(turns) > 1 or any(t['atMs'] < speech_end for t in turns))
            clip_reports.append({
                'id': sid,
                'batch': bid,
                'partition': item['partition'],
                'reference': reference,
                'hypothesis': hypothesis,
                'referenceWords': wer_info['referenceWords'],
                'errors': wer_info['errors'],
                'wer': round(wer_info['wer'], 4) if wer_info['wer'] is not None else None,
                'entityHits': len(expected_entities & predicted_entities),
                'entityTotal': len(expected_entities),
                'entityExact': expected_entities == predicted_entities,
                'vocabSubstitutions': vocab_subs,
                'expectedFragmentDrop': expected_drop,
                'turnCount': len(turns),
                'prematureTurn': premature,
                'duplicateTurns': dup_turns,
                'speechEndToFinalMs': round(finals[-1]['atMs'] - speech_end, 1) if finals else None,
                'finalToTurnMs': round(turns[0]['atMs'] - finals[-1]['atMs'], 1) if finals and turns else None,
                'speechEndToTurnMs': round(turns[0]['atMs'] - speech_end, 1) if turns else None,
            })

    partitions = {'overall': _summarize_partition(clip_reports)}
    for name in ('previously_tested', 'unseen_corpus', 'challenge'):
        subset = [c for c in clip_reports if c['partition'] == name]
        if subset:
            partitions[name] = _summarize_partition(subset)
    return {
        'arm': arm_name,
        'adaptationMode': adaptation_mode,
        'partitions': partitions,
        'clips': clip_reports,
    }


def summarize_with_annotations(arm_report: dict, annotations_doc: dict) -> dict:
    """Keep frozen 30-clip numbers intact and add a parallel hygiene-adjusted summary.

    Clips marked `excludeFromCommandWer: true` in versioned annotations-v1.1.json are
    excluded only from `hygieneAdjusted`, never removed from frozen `partitions`.
    """
    notes = annotations_doc.get('annotations', {}) if isinstance(annotations_doc, dict) else {}
    excluded = sorted(
        clip_id for clip_id, meta in notes.items()
        if isinstance(meta, dict) and meta.get('excludeFromCommandWer') is True
    )
    excluded_set = set(excluded)
    kept = [c for c in arm_report['clips'] if c['id'] not in excluded_set]
    adjusted: dict[str, dict] = {'overall': _summarize_partition(kept)}
    for name in ('previously_tested', 'unseen_corpus', 'challenge'):
        subset = [c for c in kept if c['partition'] == name]
        if subset:
            adjusted[name] = _summarize_partition(subset)
    return {
        **arm_report,
        'frozenPartitions': arm_report['partitions'],
        'hygieneAdjusted': {
            'annotationVersion': annotations_doc.get('schemaVersion'),
            'excludedIds': excluded,
            'partitions': adjusted,
        },
    }


def compare_arms(arm_reports: dict[str, dict]) -> dict:
    """Summarize deltas between Configs A (baseline), B (keyterms), and C (keyterms + neutral topic)."""
    summary: dict[str, dict] = {}
    all_partitions = sorted({p for report in arm_reports.values() for p in report['partitions']})
    for part in all_partitions:
        row: dict[str, dict] = {}
        for name, report in arm_reports.items():
            metrics = report['partitions'].get(part)
            if metrics:
                row[name] = {
                    'wer': metrics['wer'],
                    'entityRecall': metrics['entityRecall'],
                    'vocabSubstitutionCount': metrics['vocabSubstitutionCount'],
                    'vocabSubstitutionRate': metrics['vocabSubstitutionRate'],
                    'turnsComplete': metrics['turnsComplete'],
                    'turnsExpected': metrics['turnsExpected'],
                    'speechEndToTurnP50Ms': metrics['latencyMs']['speechEndToTurn']['p50'],
                    'speechEndToTurnP95Ms': metrics['latencyMs']['speechEndToTurn']['p95'],
                }
        if 'A' in row and 'B' in row:
            row['delta_B_minus_A'] = {
                'wer': round(row['B']['wer'] - row['A']['wer'], 4) if row['A']['wer'] is not None and row['B']['wer'] is not None else None,
                'entityRecall': round(row['B']['entityRecall'] - row['A']['entityRecall'], 4) if row['A']['entityRecall'] is not None and row['B']['entityRecall'] is not None else None,
                'vocabSubstitutionCount': row['B']['vocabSubstitutionCount'] - row['A']['vocabSubstitutionCount'],
            }
        if 'B' in row and 'C' in row:
            row['delta_C_minus_B'] = {
                'wer': round(row['C']['wer'] - row['B']['wer'], 4) if row['B']['wer'] is not None and row['C']['wer'] is not None else None,
                'entityRecall': round(row['C']['entityRecall'] - row['B']['entityRecall'], 4) if row['B']['entityRecall'] is not None and row['C']['entityRecall'] is not None else None,
                'vocabSubstitutionCount': row['C']['vocabSubstitutionCount'] - row['B']['vocabSubstitutionCount'],
            }
        summary[part] = row
    return summary
