import importlib.util
import json
import math
from pathlib import Path
import struct
import wave


SPEC = importlib.util.spec_from_file_location('manifest_builder', Path(__file__).with_name('manifest_builder.py'))
builder = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(builder)


def fixture(tmp_path, monkeypatch):
    monkeypatch.setattr(builder, 'HERE', tmp_path)
    (tmp_path / 'audio').mkdir()
    path = tmp_path / 'audio' / 'rec-0001.wav'
    samples = []
    for i in range(16000):
        samples.append(0 if i < 5600 or i >= 10400 else round(16384 * math.sin(i * .15)))
    with wave.open(str(path), 'wb') as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(struct.pack('<' + 'h' * len(samples), *samples))
    plan = {'prompts': [{'slot': 'rec-0001', 'caseId': 'cmd-creation_simple-001', 'promptText': 'Add Redis'}]}
    metadata = {'referenceTranscript': 'Add Redis', 'speakerId': 'spk-001', 'accentGroup': 'Indian English',
                'nativeLanguages': ['Hindi'], 'ageBand': '25-34', 'microphoneType': 'headset',
                'microphoneModel': 'Test headset', 'noiseCondition': 'quiet_room', 'consentGiven': True,
                'consentDate': '2026-12-19', 'consentVersion': '1.0', 'allowedUses': ['internal_evaluation'],
                'recordedAt': '2026-12-19', 'verifiedByListening': True}
    metadata['speechStartSeconds'] = .35
    metadata['speechEndSeconds'] = .66
    return plan, {'slots': {'rec-0001': metadata}}


def test_build_hashes_complete_audio_and_human_reference(tmp_path, monkeypatch):
    plan, local = fixture(tmp_path, monkeypatch)
    manifest, issues, metrics = builder.build(plan, local)
    assert not issues
    assert manifest['status'] == 'collecting'
    assert len(manifest['recordings']) == 1
    row = manifest['recordings'][0]
    assert row['referenceTranscript'] == 'Add Redis'
    assert row['speechTiming']['reviewedByHuman'] is True
    assert row['durationSeconds'] == 1
    assert row['sha256'] == builder.hashlib.sha256((tmp_path / 'audio' / 'rec-0001.wav').read_bytes()).hexdigest()
    assert metrics[0]['peakDbfs'] < -3


def test_missing_consent_or_listening_verification_blocks_manifest(tmp_path, monkeypatch):
    plan, local = fixture(tmp_path, monkeypatch)
    local['slots']['rec-0001']['verifiedByListening'] = False
    manifest, issues, _ = builder.build(plan, local)
    assert not manifest['recordings']
    assert any('consent and human listening' in issue for issue in issues)


def test_silent_take_fails_peak_quality(tmp_path, monkeypatch):
    plan, local = fixture(tmp_path, monkeypatch)
    with wave.open(str(tmp_path / 'audio' / 'rec-0001.wav'), 'wb') as wav:
        wav.setnchannels(1); wav.setsampwidth(2); wav.setframerate(16000)
        wav.writeframes(b'\0\0' * 16000)
    manifest, issues, metrics = builder.build(plan, local)
    assert not manifest['recordings']
    assert metrics[0]['peakDbfs'] is None
    assert any('peak' in issue for issue in issues)


def test_selected_smoke_slots_ignore_other_unverified_recordings(tmp_path, monkeypatch):
    plan, local = fixture(tmp_path, monkeypatch)
    plan['prompts'].append({'slot': 'rec-0002', 'caseId': 'cmd-compound-001', 'promptText': 'Other'})
    (tmp_path / 'audio' / 'rec-0002.wav').write_bytes(b'not a verified take')
    manifest, issues, _ = builder.build(plan, local, {'rec-0001'})
    assert not issues
    assert [row['id'] for row in manifest['recordings']] == ['rec-0001']
