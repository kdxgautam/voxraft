#!/usr/bin/env python3
"""Score an approved paired five-clip run without contacting any provider.

Receipt latencies use each arm's own monotonic playback clock. End-to-last-final
includes transport and recognition; it is not a provider-only STT latency.
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

from wer import normalize, wer_pair

HERE = Path(__file__).resolve().parent
ENTITIES = {
    'redis': ('redis',), 'frontend': ('frontend', 'front end'),
    'api gateway': ('api gateway',), 'auth service': ('auth service',),
    'order service': ('order service',), 'postgresql': ('postgresql', 'postgres', 'postgre sql'),
    'database': ('database',),
}


def percentile(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[max(0, math.ceil(fraction * len(ordered)) - 1)], 1)


def phrase_present(text: str, aliases: tuple[str, ...]) -> bool:
    words = ' ' + ' '.join(normalize(text)) + ' '
    return any(' ' + ' '.join(normalize(alias)) + ' ' in words for alias in aliases)


def events_for(arm: dict, name: str) -> list[dict]:
    events = arm.get('events', [])
    if name == 'legacy':
        return [{'kind': 'final_segment' if row.get('type') == 'completed' else row.get('type'),
                 'text': row.get('text', ''), 'segmentId': row.get('id'), 'atMs': row['atMs']}
                for row in events if isinstance(row.get('atMs'), (int, float))]
    return [row for row in events if isinstance(row.get('atMs'), (int, float))]


def score_arm(name: str, arm: dict, schedule: list[dict], references: dict[str, dict]) -> dict:
    if arm.get('status') != 'complete' or not isinstance(arm.get('playbackStartMs'), (int, float)):
        raise ValueError(f'{name}: incomplete arm or missing playback clock')
    events = events_for(arm, name)
    start = arm['playbackStartMs']
    per_clip = []
    end_to_final = []
    final_to_turn = []
    end_to_turn = []
    word_errors = word_count = entity_hits = entity_total = entity_predicted = entity_exact_clips = 0
    premature = duplicate_turns = missing_turns = boundary_late = suspected_merges = early_finals = 0
    for index, item in enumerate(schedule):
        sid = item['id']
        if sid not in references:
            raise ValueError(f'{name}: {sid} missing from manifest')
        lower = start + item['startFrame'] / 16
        upper = (start + schedule[index + 1]['startFrame'] / 16) if index + 1 < len(schedule) else float('inf')
        rows = [event for event in events if lower <= event['atMs'] < upper]
        finals = [event for event in rows if event.get('kind') == 'final_segment' and event.get('text')]
        turns = [event for event in rows if event.get('kind') == 'turn' and event.get('text')]
        seen_segments: set[str] = set()
        texts = []
        for event in finals:
            segment = event.get('segmentId')
            if segment and segment in seen_segments:
                continue
            if segment:
                seen_segments.add(segment)
            texts.append(str(event['text']))
        hypothesis = ' '.join(texts)
        reference = references[sid]['referenceTranscript']
        score = wer_pair(reference, hypothesis)
        word_errors += score['errors']
        word_count += score['referenceWords']
        expected_entities = {key for key, aliases in ENTITIES.items() if phrase_present(reference, aliases)}
        predicted_entities = {key for key, aliases in ENTITIES.items() if phrase_present(hypothesis, aliases)}
        entity_total += len(expected_entities)
        entity_predicted += len(predicted_entities)
        entity_hits += len(expected_entities & predicted_entities)
        entity_exact_clips += expected_entities == predicted_entities
        speech_end = start + item['speechEndFrame'] / 16
        first_final_latency = round(finals[0]['atMs'] - speech_end, 1) if finals else None
        latency = round(finals[-1]['atMs'] - speech_end, 1) if finals else None
        if latency is not None:
            end_to_final.append(latency)
        early_count = sum(event['atMs'] < speech_end for event in finals)
        early_finals += early_count
        endpoint_latency = round(turns[0]['atMs'] - finals[-1]['atMs'], 1) if finals and turns else None
        turn_latency = round(turns[0]['atMs'] - speech_end, 1) if turns else None
        if name == 'livekit' and turn_latency is not None:
            end_to_turn.append(turn_latency)
        if finals and turns:
            final_to_turn.append(endpoint_latency)
        clip_duplicates = 0
        premature_clip = None
        turn_correct = None
        if name == 'livekit':
            premature_clip = bool(len(turns) > 1 or any(event['atMs'] < speech_end for event in turns)) if turns else None
            premature += premature_clip is True
            seen_texts: set[tuple[str, ...]] = set()
            for event in turns:
                words = tuple(normalize(str(event['text'])))
                if words in seen_texts:
                    clip_duplicates += 1
                    duplicate_turns += 1
                seen_texts.add(words)
            missing_turns += not bool(turns)
            turn_correct = (len(turns) == 1 and premature_clip is False
                            and tuple(normalize(str(turns[0]['text']))) == tuple(normalize(hypothesis)))
            if index + 1 < len(schedule):
                following = references[schedule[index + 1]['id']]['referenceTranscript']
                if tuple(normalize(following)) != tuple(normalize(reference)):
                    suspected_merges += any(phrase_present(str(event['text']), (reference,))
                                            and phrase_present(str(event['text']), (following,)) for event in turns)
        # A receipt after the next input begins cannot be attributed safely.
        if index + 1 < len(schedule) and not finals:
            later = [event for event in events if event.get('kind') == 'final_segment'
                     and upper <= event['atMs'] < upper + 1000]
            boundary_late += bool(later)
        per_clip.append({'id': sid, 'referenceWords': score['referenceWords'], 'wordErrors': score['errors'],
                         'wer': score['wer'], 'finalSegments': len(finals),
                         'recognitionOutcome': 'final_received' if finals else 'no_final',
                         'completedTurns': len(turns) if name == 'livekit' else None,
                         'turnOutcome': ('completed' if len(turns) == 1 else 'missing' if not turns else 'multiple') if name == 'livekit' else None,
                         'technicalEntityHits': len(expected_entities & predicted_entities),
                         'technicalEntityExpected': len(expected_entities),
                         'technicalEntityRecall': len(expected_entities & predicted_entities) / len(expected_entities) if expected_entities else None,
                         'technicalEntityExact': expected_entities == predicted_entities,
                         'earlyFinalSegments': early_count,
                         'turnCompletionCorrect': turn_correct,
                         'prematureEndpointing': premature_clip if name == 'livekit' else None,
                         'duplicateTurns': clip_duplicates if name == 'livekit' else None,
                         'firstFinalReceiptRelativeToSpeechEndMs': first_final_latency,
                         'speechEndToFinalReceiptMs': latency,
                         'speechEndToTurnReceiptMs': turn_latency if name == 'livekit' else None,
                         'finalReceiptToTurnReceiptMs': endpoint_latency if name == 'livekit' else None})
    return {'clips': len(schedule), 'wordErrorRate': word_errors / word_count if word_count else None,
            'referenceWords': word_count, 'wordErrors': word_errors,
            'technicalEntityRecall': entity_hits / entity_total if entity_total else None,
            'technicalEntityPrecision': entity_hits / entity_predicted if entity_predicted else None,
            'technicalEntityExactClipAccuracy': entity_exact_clips / len(schedule),
            'technicalEntityHits': entity_hits, 'technicalEntityMentions': entity_total,
            'earlyFinalSegments': early_finals,
            'speechEndToFinalReceiptMs': {'n': len(end_to_final), 'p50': percentile(end_to_final, .5),
                                          'p95': percentile(end_to_final, .95)},
            'finalReceiptToTurnReceiptMs': {'n': len(final_to_turn), 'p50': percentile(final_to_turn, .5),
                                            'p95': percentile(final_to_turn, .95)} if name == 'livekit' else None,
            'speechEndToTurnReceiptMs': {'n': len(end_to_turn), 'p50': percentile(end_to_turn, .5),
                                         'p95': percentile(end_to_turn, .95)} if name == 'livekit' else None,
            'structurallyCompleteTurns': sum(row['turnCompletionCorrect'] is True for row in per_clip) if name == 'livekit' else None,
            'prematureTurns': premature if name == 'livekit' else None,
            'duplicateTurns': duplicate_turns if name == 'livekit' else None,
            'missingTurns': missing_turns if name == 'livekit' else None,
            'suspectedCrossClipMerges': suspected_merges if name == 'livekit' else None,
            'unattributableLateFinals': boundary_late,
            'perClip': per_clip}


def score(run: dict, manifest: dict) -> dict:
    required_cleanup = ('roomAbsent', 'zeroLeases', 'sessionEnded', 'legacySocketClosed',
                        'legacyProviderStreamClosed', 'workerStreamSummaryPresent')
    if run.get('status') != 'complete' or not all(run.get('cleanup', {}).get(key) is True for key in required_cleanup):
        raise ValueError('Run is incomplete or cleanup was not verified')
    livekit_arm = run.get('arms', {}).get('livekit', {})
    heartbeats = livekit_arm.get('heartbeatTimesMs', [])
    if (livekit_arm.get('playbackCompleted') is not True
            or livekit_arm.get('connectedThroughPlayback') is not True
            or len(heartbeats) < 2
            or any(right - left > 12000 for left, right in zip(heartbeats, heartbeats[1:]))):
        raise ValueError('LiveKit session continuity is incomplete')
    worker_frames = run['cleanup'].get('workerAudioFrames')
    scheduled_seconds = run.get('accounting', {}).get('submittedSecondsPerArm')
    coverage_floor = run.get('accounting', {}).get('workerAudioCoverageFloorSeconds', scheduled_seconds - 6 if isinstance(scheduled_seconds, (int, float)) else None)
    if (not isinstance(worker_frames, int) or not isinstance(coverage_floor, (int, float))
            or worker_frames * .02 < coverage_floor):
        raise ValueError('LiveKit worker audio coverage is incomplete')
    schedule = run['schedule']
    references = {row['id']: row for row in manifest['recordings']}
    if len(schedule) != 5 or len({item['id'] for item in schedule}) != 5:
        raise ValueError('Expected five distinct scheduled clips')
    return {'status': 'scored', 'evidence': 'real provider run if source run.json is authentic',
            'latencyScope': 'playback speech end to browser/relay final receipt; includes transport',
            'legacy': score_arm('legacy', run['arms']['legacy'], schedule, references),
            'livekit': score_arm('livekit', run['arms']['livekit'], schedule, references),
            'accounting': run['accounting'], 'cleanup': run['cleanup']}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run', type=Path)
    parser.add_argument('--manifest', type=Path, default=HERE / 'manifest.json')
    args = parser.parse_args()
    result = score(json.loads(args.run.read_text()), json.loads(args.manifest.read_text()))
    print(json.dumps(result, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
