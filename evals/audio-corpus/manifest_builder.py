#!/usr/bin/env python3
"""Validate local human recordings and build the consented audio manifest offline.

The recorder owns audio/ and local-recordings.json. This command never contacts a
provider and never copies audio or transcripts into ordinary log output.
"""
from __future__ import annotations

import argparse
from array import array
from datetime import date
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
import wave


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PLAN = HERE / 'recording-plan.json'
LOCAL = HERE / 'local-recordings.json'
MANIFEST = HERE / 'manifest.json'


def wav_quality(path: Path) -> tuple[dict, list[str]]:
    problems: list[str] = []
    with wave.open(str(path), 'rb') as wav:
        if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth(), wav.getcomptype()) != (16000, 1, 2, 'NONE'):
            return {}, ['expected uncompressed 16 kHz mono PCM16 WAV']
        frames = wav.getnframes()
        samples = array('h')
        samples.frombytes(wav.readframes(frames))
        if sys.byteorder != 'little':
            samples.byteswap()
    if frames != len(samples) or not samples:
        return {}, ['WAV frame count is invalid or empty']
    duration = frames / 16000
    peak = max(abs(value) for value in samples) / 32768
    peak_dbfs = 20 * math.log10(peak) if peak else None
    clipped = sum(abs(value) >= 32767 for value in samples) / len(samples)
    if not 0.2 <= duration <= 30:
        problems.append('duration must be between 0.2 and 30 seconds')
    if peak_dbfs is None or not -12 <= peak_dbfs <= -3:
        problems.append('peak must be between -12 and -3 dBFS')
    if clipped > .001:
        problems.append('more than 0.1% of samples clip')
    # A conservative diagnostic; room noise can trigger this, so the human
    # listening confirmation remains the authority for beginning/end padding.
    threshold = max(32768 * 10 ** (-45 / 20), max(abs(value) for value in samples) * .08)
    active = [i for i, value in enumerate(samples) if abs(value) >= threshold]
    leading = active[0] / 16000 if active else duration
    trailing = (len(samples) - 1 - active[-1]) / 16000 if active else duration
    return {'durationSeconds': round(duration, 6), 'peakDbfs': round(peak_dbfs, 2) if peak_dbfs is not None else None,
            'clippedFraction': round(clipped, 6), 'leadingQuietSeconds': round(leading, 3),
            'trailingQuietSeconds': round(trailing, 3)}, problems


def valid_date(value: object) -> bool:
    try:
        return isinstance(value, str) and date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def build(plan: dict, local: dict, selected: set[str] | None = None) -> tuple[dict, list[str], list[dict]]:
    issues: list[str] = []
    metrics: list[dict] = []
    rows: list[dict] = []
    slots = local.get('slots', {})
    if not isinstance(slots, dict):
        return {}, ['local-recordings.json must contain a slots object'], metrics
    planned = {item['slot']: item for item in plan['prompts']}
    unknown = set(slots) - set(planned)
    if unknown:
        issues.append(f'unknown recording slots: {sorted(unknown)}')
    for slot, item in planned.items():
        if selected is not None and slot not in selected:
            continue
        path = HERE / 'audio' / f'{slot}.wav'
        meta = slots.get(slot)
        if meta is None and not path.exists():
            continue
        if not path.is_file() or path.is_symlink() or not isinstance(meta, dict):
            issues.append(f'{slot}: audio and metadata must both exist')
            continue
        required = ('referenceTranscript', 'speakerId', 'accentGroup', 'nativeLanguages',
                    'ageBand', 'microphoneType', 'microphoneModel', 'noiseCondition',
                    'consentGiven', 'consentDate', 'consentVersion', 'allowedUses',
                    'recordedAt', 'verifiedByListening', 'speechStartSeconds', 'speechEndSeconds')
        missing = [name for name in required if name not in meta]
        if missing:
            issues.append(f'{slot}: missing metadata {missing}')
            continue
        if meta['consentGiven'] is not True or meta['verifiedByListening'] is not True:
            issues.append(f'{slot}: consent and human listening verification required')
            continue
        if not isinstance(meta['referenceTranscript'], str) or not meta['referenceTranscript'].strip():
            issues.append(f'{slot}: human reference transcript is empty')
            continue
        if not re.fullmatch(r'spk-[0-9]{3}', str(meta['speakerId'])):
            issues.append(f'{slot}: speaker ID must be pseudonymous spk-NNN')
            continue
        if not all(valid_date(meta[name]) for name in ('recordedAt', 'consentDate')):
            issues.append(f'{slot}: dates must be real ISO calendar dates')
            continue
        if not isinstance(meta['nativeLanguages'], list) or not all(isinstance(x, str) for x in meta['nativeLanguages']):
            issues.append(f'{slot}: nativeLanguages must be a string list')
            continue
        if not isinstance(meta['allowedUses'], list) or 'internal_evaluation' not in meta['allowedUses']:
            issues.append(f'{slot}: internal_evaluation consent is required')
            continue
        try:
            quality, problems = wav_quality(path)
        except (wave.Error, OSError, EOFError) as exc:
            issues.append(f'{slot}: invalid WAV ({type(exc).__name__})')
            continue
        metrics.append({'slot': slot, **quality})
        issues.extend(f'{slot}: {problem}' for problem in problems)
        start, end = meta['speechStartSeconds'], meta['speechEndSeconds']
        if (not isinstance(start, (int, float)) or isinstance(start, bool)
                or not isinstance(end, (int, float)) or isinstance(end, bool)
                or not 0 <= start < end <= quality.get('durationSeconds', 0)):
            issues.append(f'{slot}: reviewed speech timing must lie within the full WAV')
            continue
        if start < .25 or quality['durationSeconds'] - end < .25:
            issues.append(f'{slot}: mark at least 0.3 seconds of room tone before and after speech (0.25 s tolerance)')
            continue
        if problems:
            continue
        rows.append({
            'id': slot, 'caseId': item['caseId'], 'file': f'audio/{slot}.wav',
            'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
            'durationSeconds': quality['durationSeconds'],
            'audioFormat': {'container': 'wav', 'sampleRateHz': 16000, 'channels': 1, 'sampleFormat': 'pcm_s16le'},
            'promptText': item['promptText'], 'referenceTranscript': meta['referenceTranscript'].strip(),
            'speechTiming': {'startSeconds': round(start, 3), 'endSeconds': round(end, 3),
                             'reviewedByHuman': True},
            'freeSpeech': bool(meta.get('freeSpeech', False)), 'noiseCondition': meta['noiseCondition'],
            'snrDb': meta.get('snrDb'),
            'microphone': {'type': meta['microphoneType'], 'model': meta['microphoneModel']},
            'speaker': {'speakerId': meta['speakerId'], 'accentGroup': meta['accentGroup'],
                        'nativeLanguages': meta['nativeLanguages'], 'ageBand': meta['ageBand']},
            'consent': {'speakerConsentGiven': True, 'consentVersion': meta['consentVersion'],
                        'consentDate': meta['consentDate'], 'allowedUses': meta['allowedUses'],
                        'withdrawn': False},
            'recordedAt': meta['recordedAt'],
            'notes': meta.get('notes', ''),
        })
    manifest = {'schemaVersion': '1', 'corpusName': 'voxraft-real-speech-v1',
                'status': 'collecting' if rows else 'empty', 'created': date.today().isoformat(),
                'protocolVersion': '1.0', 'recordings': rows}
    return manifest, issues, metrics


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--write', action='store_true', help='atomically update manifest.json after validation')
    parser.add_argument('--slots', nargs='+', help='limit validation and manifest output to these named slots')
    parser.add_argument('--require-count', type=int, default=0)
    args = parser.parse_args()
    plan = json.loads(PLAN.read_text())
    if args.slots and not set(args.slots) <= {item['slot'] for item in plan['prompts']}:
        parser.error('unknown slot in --slots')
    local = json.loads(LOCAL.read_text()) if LOCAL.exists() else {'slots': {}}
    manifest, issues, metrics = build(plan, local, set(args.slots) if args.slots else None)
    if len(manifest.get('recordings', [])) < args.require_count:
        issues.append(f"need {args.require_count} verified recordings; found {len(manifest.get('recordings', []))}")
    # Reuse the existing schema, case and hash validator against a temporary
    # manifest in the corpus directory so relative WAV paths resolve correctly.
    if manifest:
        sys.path.insert(0, str(ROOT / 'backend'))
        from eval_baseline import audio_check  # noqa: PLC0415
        with tempfile.NamedTemporaryFile('w', suffix='.json', prefix='.manifest-check-', dir=HERE, delete=False) as temp:
            json.dump(manifest, temp)
            temp_path = Path(temp.name)
        try:
            issues.extend(audio_check(temp_path))
        finally:
            temp_path.unlink(missing_ok=True)
    print(json.dumps({'verifiedRecordings': len(manifest.get('recordings', [])),
                      'submittedAudioSeconds': round(sum(row['durationSeconds'] for row in manifest.get('recordings', [])), 3),
                      'quality': metrics, 'issues': issues}, indent=2))
    if issues:
        return 2
    if args.write:
        if not manifest['recordings']:
            print('No verified recordings to write.', file=sys.stderr)
            return 2
        with tempfile.NamedTemporaryFile('w', suffix='.json', prefix='.manifest-write-', dir=HERE, delete=False) as temp:
            os.chmod(temp.name, 0o600)
            temp.write(json.dumps(manifest, indent=2, ensure_ascii=False) + '\n')
            temp_path = Path(temp.name)
        temp_path.replace(MANIFEST)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
