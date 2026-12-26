import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from score_smoke import score


def fixture():
    slots = [f'rec-{number:04}' for number in range(1, 6)]
    schedule = [{'id': slot, 'startFrame': i * 6 * 16000,
                 'speechEndFrame': (i * 6 + .7) * 16000} for i, slot in enumerate(slots)]
    legacy_events = []
    livekit_events = []
    for i in range(5):
        at = i * 6000 + 1000
        legacy_events.append({'type': 'completed', 'text': 'Add Redis', 'id': str(i), 'atMs': at})
        livekit_events.extend(({'kind': 'final_segment', 'text': 'Add Redis', 'segmentId': str(i), 'atMs': at},
                               {'kind': 'turn', 'text': 'Add Redis', 'turnId': str(i), 'atMs': at + 900}))
    run = {'status': 'complete', 'schedule': schedule, 'accounting': {'submittedSecondsPerArm': 30},
           'arms': {'legacy': {'status': 'complete', 'playbackStartMs': 0, 'events': legacy_events},
                    'livekit': {'status': 'complete', 'playbackStartMs': 0, 'events': livekit_events,
                                'playbackCompleted': True, 'connectedThroughPlayback': True,
                                'heartbeatTimesMs': [0, 10000]}},
           'cleanup': {'roomAbsent': True, 'zeroLeases': True, 'sessionEnded': True,
                       'legacySocketClosed': True, 'legacyProviderStreamClosed': True,
                       'workerStreamSummaryPresent': True, 'workerAudioFrames': 1500}}
    manifest = {'recordings': [{'id': slot, 'referenceTranscript': 'Add Redis'} for slot in slots]}
    return run, manifest


def test_paired_metrics_use_each_arm_clock_and_count_entities():
    run, manifest = fixture()
    result = score(run, manifest)
    assert result['legacy']['wordErrorRate'] == result['livekit']['wordErrorRate'] == 0
    assert result['livekit']['technicalEntityExactClipAccuracy'] == 1
    assert result['livekit']['speechEndToFinalReceiptMs'] == {'n': 5, 'p50': 300.0, 'p95': 300.0}
    assert result['livekit']['finalReceiptToTurnReceiptMs']['p50'] == 900
    assert result['livekit']['prematureTurns'] == 0
    assert all(row['turnCompletionCorrect'] is True for row in result['livekit']['perClip'])
    assert all(row['technicalEntityExact'] is True for row in result['legacy']['perClip'])


def test_duplicate_turn_and_missing_cleanup_fail_closed():
    run, manifest = fixture()
    run['arms']['livekit']['events'].append({'kind': 'turn', 'text': 'Add Redis', 'turnId': 'extra', 'atMs': 2100})
    result = score(run, manifest)
    assert result['livekit']['duplicateTurns'] == 1
    assert result['livekit']['prematureTurns'] == 1
    run['cleanup']['roomAbsent'] = False
    try:
        score(run, manifest)
    except ValueError as exc:
        assert 'cleanup' in str(exc)
    else:
        assert False


def test_short_worker_audio_rejects_false_complete_run():
    run, manifest = fixture()
    run['cleanup']['workerAudioFrames'] = 500
    try:
        score(run, manifest)
    except ValueError as exc:
        assert 'audio coverage' in str(exc)
    else:
        assert False
