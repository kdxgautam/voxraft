"""Offline unit tests for evals/livekit/m3_mutation_smoke.py."""
from pathlib import Path
import importlib.util
import os
import subprocess
import sys

import pytest

SCRIPT = Path(__file__).resolve().with_name('m3_mutation_smoke.py')
ROOT = SCRIPT.parents[2]
SPEC = importlib.util.spec_from_file_location('m3_mutation_smoke', SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def _valid_inputs():
    steps = []
    for idx, slot in enumerate(('rec-0007', 'rec-0004', 'rec-0010', 'rec-0014', 'rec-0022')):
        tid = f'00000000-0000-4000-8000-00000000000{idx + 1}'
        steps.append({
            'kind': 'speech',
            'slot': slot,
            'turn': {'turnId': tid, 'sequence': idx},
            'receipt': {'commandId': f'voice:{tid}', 'turnId': tid, 'outcome': 'applied', 'replayed': False},
        })
    result = {
        'event': 'complete',
        'projectId': 'proj-1',
        'sessionId': 'sid-1',
        'steps': steps,
        'events': [
            {'event': 'CONNECTED', 'elapsedMs': 3000},
            {'event': 'DISCONNECTING', 'elapsedMs': 34000},
        ],
        'finalScene': {'revision': 10, 'nodes': [{}, {}, {}, {}, {}], 'edges': [{}]},
        'stored': {'status': 200, 'revision': 10, 'nodes': 5, 'edges': 1},
    }
    worker_values = [
        {'message': 'worker.speech_summary', 'audio_frames': 1500},
        {'message': 'worker.command_replay_checked'},
    ]
    return dict(
        result=result,
        worker_values=worker_values,
        session_row={'id': 'sid-1', 'status': 'ended'},
        session_count=1,
        leases=0,
        cloud_after=False,
        emergency=False,
        hard_hit=False,
        started_elapsed=40.0,
        sid='sid-1',
    )


def test_build_acceptance_report_accepts_clean_five_turn_run():
    report = MODULE.build_acceptance_report(**_valid_inputs())
    assert report['status'] == 'accepted'
    assert report['acceptanceErrors'] == []
    assert report['roomSeconds'] == 31.0
    assert report['workerAudioSecondsApprox'] == 30.0


def test_build_acceptance_report_rejects_replay_conflict_duplicate_and_stale_persistence():
    data = _valid_inputs()
    data['result']['steps'][0]['receipt']['replayed'] = True
    assert 'five distinct matched turn receipts missing' in MODULE.build_acceptance_report(**data)['acceptanceErrors']

    data = _valid_inputs()
    data['result']['steps'][1]['receipt']['reason'] = 'command_id_conflict'
    assert 'five distinct matched turn receipts missing' in MODULE.build_acceptance_report(**data)['acceptanceErrors']

    data = _valid_inputs()
    data['result']['steps'][4]['turn']['turnId'] = data['result']['steps'][3]['turn']['turnId']
    data['result']['steps'][4]['receipt']['commandId'] = 'voice:' + data['result']['steps'][4]['turn']['turnId']
    data['result']['steps'][4]['receipt']['turnId'] = data['result']['steps'][4]['turn']['turnId']
    assert 'five distinct matched turn receipts missing' in MODULE.build_acceptance_report(**data)['acceptanceErrors']

    data = _valid_inputs()
    data['result']['stored']['revision'] = 9
    assert 'final scene persistence mismatch' in MODULE.build_acceptance_report(**data)['acceptanceErrors']


def test_build_acceptance_report_preserves_room_seconds_on_post_speech_failure():
    data = _valid_inputs()
    data['result']['event'] = 'failed'
    data['result']['error'] = 'post-speech exception'
    report = MODULE.build_acceptance_report(**data)
    assert report['status'] == 'incomplete'
    assert report['browserStatus'] == 'failed'
    assert report['roomSeconds'] == 31.0
    assert report['participantSecondsUpperBound'] == 62.0


def test_build_acceptance_report_rejects_usage_cap_violation():
    data = _valid_inputs()
    data['result']['events'][1]['elapsedMs'] = 95000
    assert 'usage cap or metering failure' in MODULE.build_acceptance_report(**data)['acceptanceErrors']

    data = _valid_inputs()
    data['worker_values'][0]['audio_frames'] = 5000  # 100s
    assert 'usage cap or metering failure' in MODULE.build_acceptance_report(**data)['acceptanceErrors']


def test_missing_approval_marker_exits_before_touching_config_or_network():
    env = {k: v for k, v in os.environ.items() if k != 'VOXRAFT_M3_PROVIDER_APPROVED'}
    proc = subprocess.run([sys.executable, str(SCRIPT), 'voiceai'], env=env, capture_output=True, text=True)
    assert proc.returncode != 0
    assert 'approval marker' in (proc.stdout + proc.stderr).lower()


_AUDIO_PRESENT = (ROOT / 'evals' / 'audio-corpus' / 'audio' / 'rec-0004.wav').exists()


@pytest.mark.skipif(not _AUDIO_PRESENT, reason='local gitignored WAV corpus not present')
def test_verify_manifest_clips_validates_real_five_smoke_clips():
    rows, total = MODULE.verify_manifest_clips(
        ROOT / 'evals/audio-corpus/manifest.json',
        ROOT / 'evals/audio-corpus',
        {'rec-0007', 'rec-0004', 'rec-0010', 'rec-0014', 'rec-0022'},
    )
    assert len(rows) == 5
    assert 0 < total < 30
