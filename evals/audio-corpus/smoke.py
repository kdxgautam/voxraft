#!/usr/bin/env python3
"""Five-clip M2 preflight and bounded audio schedule. No network in default mode.

The execution gate deliberately requires both --execute and a separate environment
approval marker. The paired transport driver is smoke_transport.py.
"""
import argparse
import hashlib
import json
import os
import wave
from pathlib import Path

HERE = Path(__file__).resolve().parent
SLOTS = ('rec-0002', 'rec-0006', 'rec-0010', 'rec-0008', 'rec-0025')
GAP_SECONDS = 5
LEAD_SECONDS = 6
TAIL_SECONDS = 4
MAX_CLIP_SECONDS = 10
MAX_SUBMITTED_SECONDS_PER_ARM = 65
MAX_SESSION_SECONDS = 90


def prepare(manifest_path: Path = HERE / 'manifest.json') -> tuple[dict, bytes, list[dict]]:
    manifest = json.loads(manifest_path.read_text())
    rows = {row['id']: row for row in manifest.get('recordings', [])}
    if len(rows) != len(manifest.get('recordings', [])):
        raise ValueError('duplicate recording IDs in manifest')
    planned = {row['slot']: row for row in json.loads((HERE / 'recording-plan.json').read_text())['prompts']}
    missing = [slot for slot in SLOTS if slot not in rows]
    if missing:
        raise ValueError('missing consented smoke recordings: ' + ', '.join(missing))
    schedule = []
    chunks = []
    offset_frames = LEAD_SECONDS * 16000
    chunks.append(b'\0' * (offset_frames * 2))
    for index, slot in enumerate(SLOTS):
        row = rows[slot]
        if not row.get('consent', {}).get('speakerConsentGiven') or row['consent'].get('withdrawn'):
            raise ValueError(f'{slot}: consent absent or withdrawn')
        if not str(row.get('referenceTranscript', '')).strip():
            raise ValueError(f'{slot}: human reference transcript missing')
        if row.get('caseId') != planned[slot]['caseId'] or row.get('promptText') != planned[slot]['promptText']:
            raise ValueError(f'{slot}: frozen prompt or case binding changed')
        if row.get('file') != f'audio/{slot}.wav':
            raise ValueError(f'{slot}: expected fixed relative WAV path')
        candidate = manifest_path.parent / row['file']
        source = candidate.resolve()
        if not source.is_relative_to(manifest_path.parent.resolve()) or candidate.is_symlink():
            raise ValueError(f'{slot}: audio path escapes corpus')
        raw = source.read_bytes()
        if hashlib.sha256(raw).hexdigest() != row['sha256']:
            raise ValueError(f'{slot}: audio hash mismatch')
        with wave.open(str(source), 'rb') as wav:
            if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate(), wav.getcomptype()) != (1, 2, 16000, 'NONE'):
                raise ValueError(f'{slot}: expected 16k mono PCM16 WAV')
            frames = wav.getnframes()
            if frames <= 0 or frames > MAX_CLIP_SECONDS * 16000:
                raise ValueError(f'{slot}: clip must be 0-10 seconds')
            pcm = wav.readframes(frames)
        timing = row.get('speechTiming') or {}
        if timing.get('reviewedByHuman') is not True:
            raise ValueError(f'{slot}: speech boundaries need human review')
        speech_start = timing.get('startSeconds')
        speech_end = timing.get('endSeconds')
        if not isinstance(speech_start, (int,float)) or not isinstance(speech_end, (int,float)) or not 0 <= speech_start < speech_end <= frames/16000:
            raise ValueError(f'{slot}: verified speechTiming startSeconds/endSeconds required')
        if index:
            silence = b'\0' * (GAP_SECONDS * 16000 * 2)
            chunks.append(silence)
            offset_frames += GAP_SECONDS * 16000
        schedule.append({'id': slot, 'startFrame': offset_frames, 'endFrame': offset_frames + frames,
                         'speechStartFrame': offset_frames + round(speech_start*16000),
                         'speechEndFrame': offset_frames + round(speech_end*16000),
                         'fileFrames': frames, 'fileSeconds': round(frames / 16000, 3)})
        chunks.append(pcm)
        offset_frames += frames
    chunks.append(b'\0' * (TAIL_SECONDS * 16000 * 2))
    offset_frames += TAIL_SECONDS * 16000
    seconds = offset_frames / 16000
    if seconds > MAX_SUBMITTED_SECONDS_PER_ARM:
        raise ValueError('one-room smoke audio exceeds 65 seconds; review a two-room budget')
    legacy_packets = (offset_frames * 2 + 1023) // 1024
    legacy_seconds = legacy_packets * 1024 / 32000
    report = {'status': 'ready', 'slots': list(SLOTS), 'schedule': schedule,
              'fileAudioSeconds': round(sum(item['fileFrames'] for item in schedule) / 16000, 3),
              'insertedSilenceSeconds': LEAD_SECONDS + TAIL_SECONDS + GAP_SECONDS * (len(SLOTS) - 1),
              'submittedSecondsPerArm': round(seconds, 3),
              'submittedSecondsBothArms': round(2 * seconds, 3),
              'pcmFramesPerArm': offset_frames,
              'legacyPaddedBytes': legacy_packets * 1024 - offset_frames * 2,
              'legacySubmittedAudioSeconds': round(legacy_seconds, 3),
              'livekitProviderAudioCeilingSeconds': MAX_SESSION_SECONDS,
              'bothProviderAudioCeilingSeconds': round(legacy_seconds + MAX_SESSION_SECONDS, 3),
              'workerAudioCoverageFloorSeconds': round(seconds - LEAD_SECONDS, 3),
              'livekitRoomCapSeconds': MAX_SESSION_SECONDS,
              'livekitParticipantSecondsCeiling': 2 * MAX_SESSION_SECONDS,
              'legacySessionCapSeconds': MAX_SESSION_SECONDS}
    return report, b''.join(chunks), schedule


def write_wav(path: Path, pcm: bytes) -> None:
    with wave.open(str(path), 'wb') as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(pcm)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', type=Path, default=HERE / 'manifest.json')
    parser.add_argument('--execute', action='store_true')
    parser.add_argument('--approved-provider-calls', action='store_true')
    parser.add_argument('--resume-legacy-run', type=Path,
                        help='reuse the verified legacy arm from an earlier identical-WAV run')
    args = parser.parse_args()
    if args.execute and not (args.approved_provider_calls and os.getenv('VOXRAFT_M2_PROVIDER_APPROVED') == '1'):
        raise SystemExit('External smoke requires --approved-provider-calls and VOXRAFT_M2_PROVIDER_APPROVED=1')
    try:
        report, pcm, schedule = prepare(args.manifest)
    except (ValueError, FileNotFoundError, KeyError) as exc:
        raise SystemExit(f'Preflight blocked: {exc}') from None
    print(json.dumps(report, indent=2))
    if args.execute:
        from smoke_transport import execute
        execute(report, pcm, schedule, resume_legacy_run=args.resume_legacy_run)


if __name__ == '__main__':
    main()
