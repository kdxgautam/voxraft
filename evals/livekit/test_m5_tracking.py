"""Offline tests for the local MLflow FileStore v1 tracker and strict sanitizer."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'evals' / 'tracking'))

import mlflow_tracker as tracker_mod  # noqa: E402


def test_local_mlflow_tracker_writes_filestore_layout_and_hashes(tmp_path):
    store = tmp_path / 'mlflow'
    tracker = tracker_mod.LocalMlflowTracker(tracking_dir=store, experiment_name='voxraft-test')
    info = tracker.log_run(
        run_name='m5-test-run',
        params={'stt_adaptation': 'keyterms_topic', 'endpoint_strategy': 'adaptive'},
        metrics={'wer': 0.0353, 'entity_recall': 0.9787},
        tags={'milestone': 'M5'},
        artifacts={'summary.json': {'status': 'accepted', 'rooms': 2}},
    )
    run_dir = Path(info['runDir'])
    assert (store / info['experimentId'] / 'meta.yaml').is_file()
    assert (run_dir / 'meta.yaml').is_file()
    assert (run_dir / 'params' / 'command_eval_manifest_sha256').is_file()
    assert (run_dir / 'metrics' / 'wer').read_text().split()[1] == '0.0353'
    assert json.loads((run_dir / 'artifacts' / 'summary.json').read_text())['rooms'] == 2

    listed = tracker_mod.list_runs(store)
    assert len(listed) == 1
    assert listed[0]['runName'] == 'm5-test-run'
    assert listed[0]['metrics']['entity_recall'] == pytest.approx(0.9787)


@pytest.mark.parametrize(
    'name,bad_payload',
    [
        ('secret.json', {'note': 'eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjMifQ.signaturepart'}),
        ('openai.json', {'note': 'sk-1234567890abcdef1234567890'}),
        ('private.json', {'transcript': 'private spoken phrase'}),
        ('audio.json', {'path': '/tmp/rec-0001.wav'}),
        ('raw.wav', {'ok': True}),
        ('bin.json', {'blob': b'RIFF'}),
    ],
)
def test_sanitizer_blocks_secrets_raw_audio_and_private_transcripts(tmp_path, name, bad_payload):
    tracker = tracker_mod.LocalMlflowTracker(tracking_dir=tmp_path / 'mlflow')
    with pytest.raises(ValueError):
        tracker.log_run(run_name='bad-run', artifacts={name: bad_payload})
