"""Synthetic local WAV fixtures test accounting only; no provider or real corpus data."""
import hashlib
import json
import sys
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from smoke import SLOTS, prepare, write_wav
from smoke_transport import reusable_legacy


def fixture(tmp_path):
    audio = tmp_path/'audio'
    audio.mkdir()
    rows=[]
    planned={item['slot']:item for item in json.loads((Path(__file__).parent/'recording-plan.json').read_text())['prompts']}
    for slot in SLOTS:
        path=audio/(slot+'.wav')
        with wave.open(str(path),'wb') as wav:
            wav.setnchannels(1); wav.setsampwidth(2); wav.setframerate(16000)
            wav.writeframes(b'\0'*(16000*2))
        rows.append({'id':slot,'file':'audio/'+slot+'.wav',
            'caseId':planned[slot]['caseId'],'promptText':planned[slot]['promptText'],
            'sha256':hashlib.sha256(path.read_bytes()).hexdigest(),
            'referenceTranscript':'synthetic test text',
            'consent':{'speakerConsentGiven':True,'withdrawn':False},
            'speechTiming':{'startSeconds':.2,'endSeconds':.8,'reviewedByHuman':True}})
    manifest=tmp_path/'manifest.json'
    manifest.write_text(json.dumps({'recordings':rows}))
    return manifest


def test_preflight_counts_all_file_and_inserted_silence(tmp_path):
    report,pcm,schedule=prepare(fixture(tmp_path))
    assert len(schedule)==5 and schedule[0]['startFrame']==6*16000
    assert schedule[-1]['speechEndFrame'] < schedule[-1]['endFrame']
    assert report['fileAudioSeconds']==5
    assert report['insertedSilenceSeconds']==30
    assert report['submittedSecondsPerArm']==35
    assert len(pcm)==35*16000*2


def test_hash_or_timing_failure_blocks_external_run(tmp_path):
    manifest=fixture(tmp_path)
    value=json.loads(manifest.read_text())
    value['recordings'][0]['sha256']='0'*64
    manifest.write_text(json.dumps(value))
    try:prepare(manifest)
    except ValueError as exc:assert 'hash mismatch' in str(exc)
    else:assert False


def test_resume_legacy_requires_identical_wav_and_closed_stream(tmp_path):
    report, pcm, schedule = prepare(fixture(tmp_path))
    earlier = tmp_path / 'earlier'
    earlier.mkdir()
    write_wav(earlier / 'paired.wav', pcm)
    legacy = {'status': 'complete', 'socketClosed': True, 'framesSent': 1094,
              'submittedAudioSeconds': report['legacySubmittedAudioSeconds']}
    run = {'schedule': schedule, 'accounting': {'pcmFramesPerArm': report['pcmFramesPerArm']},
           'arms': {'legacy': legacy}, 'cleanup': {'legacyProviderStreamClosed': True,
           'legacyProviderSentFrames': 1094}}
    path = earlier / 'run.json'
    path.write_text(json.dumps(run))
    copy = tmp_path / 'current.wav'
    write_wav(copy, pcm)
    assert reusable_legacy(path, copy, report, schedule)[1] == 1094
    copy.write_bytes(copy.read_bytes() + b'changed')
    try: reusable_legacy(path, copy, report, schedule)
    except ValueError as exc: assert 'identical-WAV' in str(exc)
    else: assert False
