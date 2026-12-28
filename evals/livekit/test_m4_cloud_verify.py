"""Offline tests for the M4 bounded 2-room Cloud verification harness."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import m4_cloud_verify as mod  # noqa: E402

_AUDIO_PRESENT = (HERE.parents[1] / 'evals' / 'audio-corpus' / 'audio' / 'rec-0022.wav').exists()


@pytest.mark.skipif(not _AUDIO_PRESENT, reason='local gitignored WAV corpus not present')
def test_build_paired_audio_is_deterministic_and_within_cap(tmp_path):
    first = mod.build_paired_audio(out_dir=tmp_path / 'run1')
    second = mod.build_paired_audio(out_dir=tmp_path / 'run2')
    assert first['pairedWav']['sha256'] == second['pairedWav']['sha256']
    assert first['clarifyClip']['sha256'] == second['clarifyClip']['sha256']
    assert first['durationPerRoomSeconds'] == pytest.approx(23.604, abs=0.05)
    assert first['pairedTwoRoomAudioSeconds'] <= 50.0
    assert first['pairedTwoRoomAudioSeconds'] < 60.0
    assert len(first['windows']) == 4
    assert [w['role'] for w in first['windows']] == [
        'correction',
        'ambiguous_request',
        'voice_clarification',
        'consecutive_command',
    ]


def test_sanitize_text_scrubs_jwts_and_secrets():
    fake_jwt = 'eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjMifQ.signaturepart'
    text = f'token={fake_jwt} key=my-super-secret-key'
    scrubbed = mod.sanitize_text(text, ['my-super-secret-key'])
    assert fake_jwt not in scrubbed
    assert 'my-super-secret-key' not in scrubbed
    assert '[jwt-redacted]' in scrubbed
    assert '[secret-redacted]' in scrubbed


@pytest.mark.skipif(not _AUDIO_PRESENT, reason='local gitignored WAV corpus not present')
def test_score_m4_arm_computes_latencies_splits_and_checks(tmp_path):
    meta = mod.build_paired_audio(out_dir=tmp_path / 'audio')
    p0 = 10000.0
    wins = meta['windows']
    segs = [
        {'atMs': p0 + wins[i]['speechEndS'] * 1000 + 1300, 'sequence': i + 1, 'text': wins[i]['expectedText']}
        for i in range(4)
    ]
    pairs = []
    outcomes = ['applied', 'clarification_required', 'applied', 'applied']
    for i in range(4):
        turn_at = segs[i]['atMs'] + (350 if i != 0 else 900)
        turn = {
            'turnId': f't-{i + 1}',
            'atMs': turn_at,
            'text': wins[i]['expectedText'],
            'reason': 'endpoint_adaptive',
        }
        receipt = {
            'commandId': f'voice:t-{i + 1}',
            'turnId': f't-{i + 1}',
            'atMs': turn_at + 120,
            'outcome': outcomes[i],
            'committedRevision': 7 + i if i != 1 else 7,
        }
        pairs.append({'turn': turn, 'receipt': receipt})

    browser_result = {
        'event': 'complete',
        'projectId': 'p1',
        'sessionId': 's1',
        'playback': {'playbackStartMs': p0, 'decodedAudioSeconds': meta['durationPerRoomSeconds']},
        'events': [
            {'component': 'voice.livekit', 'event': 'CONNECTED', 'elapsedMs': 500},
            {'component': 'voice.livekit', 'event': 'startup_timing', 'sdkImportMs': 20, 'sessionCreateMs': 300, 'roomConnectMs': 400, 'micCreateMs': 50, 'micPublishMs': 100, 'workerReadyMs': 1500, 'listeningMs': 2400},
            {'component': 'voice.livekit', 'event': 'DISCONNECTING', 'elapsedMs': 30500},
        ],
        'matchedSegments': segs,
        'matchedPairs': pairs,
        'plannerMockCallsAfterMatchedVoice': 1,
        'plannerMockCallsTotal': 1,
        'sceneAfterMatchedVoice': {
            'revision': 9,
            'nodes': [
                {'id': 'fe', 'label': 'Frontend', 'color': '#6366f1'},
                {'id': 'au', 'label': 'Auth Service', 'color': '#6366f1'},
                {'id': 'rd', 'label': 'Redis', 'color': '#3b82f6'},
            ],
            'edges': [{'id': 'e1', 'sourceId': 'fe', 'targetId': 'au'}],
        },
        'leaseProbe': {'ok': True, 'status': 200, 'sessionStatus': 'active', 'latencyMs': 45.0},
        'undoProbe': {'ok': True, 'revisionBefore': 9, 'revisionAfter': 10, 'edgesAfter': 0, 'redisColorAfter': '#3b82f6', 'kafkaPresentAfter': False},
        'stored': {'status': 200, 'revision': 10, 'nodes': 3, 'edges': 0},
        'persistenceOk': True,
        'errors': [],
    }
    report = mod.score_m4_arm(
        arm='adaptive',
        strategy='adaptive',
        browser_result=browser_result,
        backend_logs=[{'event': 'session_provision_timing', 'authMs': 5, 'roomProvisionMs': 120, 'dispatchMs': 80, 'totalMs': 210}],
        worker_logs=[
            {'message': 'worker.connected'},
            {'message': 'worker.ready'},
            {'message': 'worker.speech_initialized', 'mic_subscribe_ms': 40, 'stt_init_ms': 30},
            {'message': 'worker.first_provider_event', 'first_provider_event_ms': 250, 'since_job_start_ms': 800},
            {'message': 'worker.speech_summary', 'audio_frames': 1200, 'endpoint_strategy': 'adaptive', 'endpoint_ms': 900},
        ],
        audio_meta=meta,
        session_row={'id': 's1', 'status': 'ended', 'created': 100, 'heartbeat': 120, 'expires': 500},
        session_count=1,
        leases=0,
        cloud_after=False,
        emergency_cleanup=False,
        hard_cap_fired=False,
        wall_elapsed_s=34.0,
    )
    assert report['status'] == 'accepted', report['checks']
    assert report['prematureSplits'] == 0
    assert report['endpointingSummary']['finalToTurnMs']['p50Ms'] == 350.0
    assert report['endpointingSummary']['finalToTurnMs']['p95Ms'] == 900.0
    assert report['usage']['workerAudioSecondsApprox'] == 24.0
    assert all(report['checks'].values())
    assert json.loads(json.dumps(report))['arm'] == 'adaptive'


@pytest.mark.skipif(not _AUDIO_PRESENT, reason='local gitignored WAV corpus not present')
def test_assign_to_windows_handles_late_turn_1_without_misbucketing(tmp_path):
    meta = mod.build_paired_audio(out_dir=tmp_path / 'late')
    p0 = 5000.0
    wins = meta['windows']
    # Turn 1 final/turn arrives 2.778 s / 3.802 s after speechEnd (past the midpoint into Turn 2's clip!)
    segs = [
        {'atMs': p0 + wins[0]['speechEndS'] * 1000 + 2778.1, 'text': 'No, use Redis instead.'},
        {'atMs': p0 + wins[1]['speechEndS'] * 1000 + 1670.6, 'text': 'make this blue'},
        {'atMs': p0 + wins[2]['speechEndS'] * 1000 + 1906.4, 'text': 'Redis'},
        {'atMs': p0 + wins[3]['speechEndS'] * 1000 + 2422.9, 'text': 'Connect frontend to Auth Service.'},
    ]
    turns = [
        {'atMs': segs[0]['atMs'] + 1024.4, 'text': segs[0]['text']},
        {'atMs': segs[1]['atMs'] + 409.7, 'text': segs[1]['text']},
        {'atMs': segs[2]['atMs'] + 512.9, 'text': segs[2]['text']},
        {'atMs': segs[3]['atMs'] + 409.7, 'text': segs[3]['text']},
    ]
    seg_buckets, seg_un = mod._assign_to_windows(segs, wins, p0)
    turn_buckets, turn_un = mod._assign_to_windows(turns, wins, p0)
    assert seg_un == [] and turn_un == []
    assert [len(b) for b in seg_buckets] == [1, 1, 1, 1]
    assert [len(b) for b in turn_buckets] == [1, 1, 1, 1]
    assert turn_buckets[0][0]['text'] == 'No, use Redis instead.'
    assert turn_buckets[1][0]['text'] == 'make this blue'
