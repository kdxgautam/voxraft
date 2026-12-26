#!/usr/bin/env python3
"""M3.2 generalization & ablation matched schedule, preflight validator, and budget estimator.

Default mode is 100% offline: validates the frozen 30-recording audio corpus, computes exact
in-memory stitched batch waveforms/SHA-256 hashes (never modifies corpus files), and prints
exact provider usage estimates for Configs A (baseline), B (keyterms), and C (keyterms + neutral topic).

External execution is strictly blocked unless --execute, --approved-provider-calls, --project voiceai,
and VOXRAFT_M32_PROVIDER_APPROVED=1 are ALL supplied.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import wave
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
CORPUS_DIR = ROOT / 'evals' / 'audio-corpus'
DEFAULT_MANIFEST = CORPUS_DIR / 'manifest.json'
DEFAULT_RECORDING_PLAN = CORPUS_DIR / 'recording-plan.json'
DEFAULT_CHALLENGE_PLAN = HERE / 'm32_challenge_plan.json'

CONFIGS = {
    'A': 'baseline',
    'B': 'keyterms',
    'C': 'keyterms_topic',
}

PREVIOUSLY_TESTED = (
    'rec-0002', 'rec-0004', 'rec-0006', 'rec-0007', 'rec-0008',
    'rec-0010', 'rec-0014', 'rec-0022', 'rec-0025',
)
UNSEEN_CORPUS = (
    'rec-0001', 'rec-0003', 'rec-0005', 'rec-0009', 'rec-0011', 'rec-0012', 'rec-0013',
    'rec-0015', 'rec-0016', 'rec-0017', 'rec-0018', 'rec-0019', 'rec-0020', 'rec-0021',
    'rec-0023', 'rec-0024', 'rec-0026', 'rec-0027', 'rec-0028', 'rec-0029', 'rec-0030',
)

BATCHES = (
    {'id': 'P1', 'partition': 'previously_tested', 'slots': ('rec-0004', 'rec-0007', 'rec-0010', 'rec-0014', 'rec-0022')},
    {'id': 'P2', 'partition': 'previously_tested', 'slots': ('rec-0002', 'rec-0006', 'rec-0008', 'rec-0025')},
    {'id': 'U1', 'partition': 'unseen_corpus', 'slots': ('rec-0001', 'rec-0003', 'rec-0005', 'rec-0009', 'rec-0011', 'rec-0012', 'rec-0013')},
    {'id': 'U2', 'partition': 'unseen_corpus', 'slots': ('rec-0015', 'rec-0016', 'rec-0017', 'rec-0018', 'rec-0019', 'rec-0020', 'rec-0021')},
    {'id': 'U3', 'partition': 'unseen_corpus', 'slots': ('rec-0023', 'rec-0024', 'rec-0026', 'rec-0027', 'rec-0028', 'rec-0029', 'rec-0030')},
)

SAMPLE_RATE = 16000
LEAD_SECONDS = 6
GAP_SECONDS = 5
TAIL_SECONDS = 5
ENDPOINT_MS = 900
CONTINUATION_MS = 4000
MAX_TURN_MS = 30000
ROOM_CAP_SECONDS = 110
STARTUP_OVERHEAD_SECONDS = 14  # conservative estimate from M3 Smokes 1-3 (10-16s to Listening)


def partition_for(recording_id: str) -> str:
    if recording_id in PREVIOUSLY_TESTED:
        return 'previously_tested'
    if recording_id in UNSEEN_CORPUS:
        return 'unseen_corpus'
    return 'challenge'


def _load_and_verify_wav(manifest_dir: Path, row: dict, planned_by_slot: dict) -> tuple[bytes, int, float, float]:
    rid = row['id']
    if not row.get('consent', {}).get('speakerConsentGiven') or row['consent'].get('withdrawn'):
        raise ValueError(f'{rid}: consent absent or withdrawn')
    if not str(row.get('referenceTranscript', '')).strip():
        raise ValueError(f'{rid}: human reference transcript missing')
    if rid not in planned_by_slot:
        raise ValueError(f'{rid}: missing from recording plan')
    plan_row = planned_by_slot[rid]
    if row.get('caseId') != plan_row['caseId'] or row.get('promptText') != plan_row['promptText']:
        raise ValueError(f'{rid}: frozen prompt or case binding changed')
    candidate = manifest_dir / row['file']
    source = candidate.resolve()
    if not source.is_relative_to(manifest_dir.resolve()) or candidate.is_symlink():
        raise ValueError(f'{rid}: audio path escapes corpus')
    raw = source.read_bytes()
    if hashlib.sha256(raw).hexdigest() != row['sha256']:
        raise ValueError(f'{rid}: audio SHA-256 hash mismatch')
    with wave.open(str(source), 'rb') as wav:
        if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate(), wav.getcomptype()) != (1, 2, SAMPLE_RATE, 'NONE'):
            raise ValueError(f'{rid}: expected 16 kHz mono PCM16 WAV')
        frames = wav.getnframes()
        if frames <= 0:
            raise ValueError(f'{rid}: empty audio file')
        pcm = wav.readframes(frames)
    timing = row.get('speechTiming') or {}
    if timing.get('reviewedByHuman') is not True:
        raise ValueError(f'{rid}: speechTiming requires human review')
    speech_start = timing.get('startSeconds')
    speech_end = timing.get('endSeconds')
    if not isinstance(speech_start, (int, float)) or not isinstance(speech_end, (int, float)):
        raise ValueError(f'{rid}: missing speechTiming startSeconds/endSeconds')
    if not (0 <= speech_start < speech_end <= frames / SAMPLE_RATE):
        raise ValueError(f'{rid}: speechTiming out of clip bounds')
    return pcm, frames, float(speech_start), float(speech_end)


def prepare_ablation_plan(
    manifest_path: Path = DEFAULT_MANIFEST,
    recording_plan_path: Path = DEFAULT_RECORDING_PLAN,
    challenge_plan_path: Path | None = DEFAULT_CHALLENGE_PLAN,
) -> dict:
    """Validate all 30 recordings, build 5 matched stitched schedules, and estimate provider usage."""
    manifest = json.loads(manifest_path.read_text())
    rows = {row['id']: row for row in manifest.get('recordings', [])}
    if len(rows) != len(manifest.get('recordings', [])):
        raise ValueError('duplicate recording IDs in manifest')
    expected_all = set(PREVIOUSLY_TESTED) | set(UNSEEN_CORPUS)
    if set(rows) != expected_all:
        missing = sorted(expected_all - set(rows))
        extra = sorted(set(rows) - expected_all)
        raise ValueError(f'manifest recording mismatch (missing={missing}, extra={extra})')
    scheduled_all = [slot for batch in BATCHES for slot in batch['slots']]
    if len(scheduled_all) != len(set(scheduled_all)) or set(scheduled_all) != expected_all:
        raise ValueError('batches must partition all 30 recordings exactly once')

    planned_by_slot = {
        item['slot']: item for item in json.loads(recording_plan_path.read_text())['prompts']
    }

    batch_plans = []
    total_file_seconds = 0.0
    total_silence_seconds = 0.0
    total_submitted_seconds = 0.0
    total_expected_room_seconds = 0.0
    for batch in BATCHES:
        offset_frames = LEAD_SECONDS * SAMPLE_RATE
        chunks = [b'\0' * (offset_frames * 2)]
        schedule = []
        batch_file_frames = 0
        for idx, slot in enumerate(batch['slots']):
            pcm, frames, speech_start, speech_end = _load_and_verify_wav(
                manifest_path.parent, rows[slot], planned_by_slot
            )
            if idx:
                gap_frames = GAP_SECONDS * SAMPLE_RATE
                chunks.append(b'\0' * (gap_frames * 2))
                offset_frames += gap_frames
            schedule.append({
                'id': slot,
                'partition': batch['partition'],
                'caseId': rows[slot]['caseId'],
                'startFrame': offset_frames,
                'endFrame': offset_frames + frames,
                'speechStartFrame': offset_frames + round(speech_start * SAMPLE_RATE),
                'speechEndFrame': offset_frames + round(speech_end * SAMPLE_RATE),
                'fileFrames': frames,
                'fileSeconds': round(frames / SAMPLE_RATE, 3),
            })
            chunks.append(pcm)
            batch_file_frames += frames
            offset_frames += frames
        chunks.append(b'\0' * (TAIL_SECONDS * SAMPLE_RATE * 2))
        offset_frames += TAIL_SECONDS * SAMPLE_RATE
        stitched = b''.join(chunks)
        file_seconds = round(batch_file_frames / SAMPLE_RATE, 3)
        submitted_seconds = round(offset_frames / SAMPLE_RATE, 3)
        silence_seconds = round(submitted_seconds - file_seconds, 3)
        if submitted_seconds + STARTUP_OVERHEAD_SECONDS > ROOM_CAP_SECONDS:
            raise ValueError(f"batch {batch['id']} exceeds {ROOM_CAP_SECONDS}s room cap")
        batch_plans.append({
            'id': batch['id'],
            'partition': batch['partition'],
            'clipCount': len(batch['slots']),
            'slots': list(batch['slots']),
            'pcmFrames': offset_frames,
            'fileAudioSeconds': file_seconds,
            'insertedSilenceSeconds': silence_seconds,
            'submittedAudioSeconds': submitted_seconds,
            'expectedRoomSeconds': round(submitted_seconds + STARTUP_OVERHEAD_SECONDS, 3),
            'roomCapSeconds': ROOM_CAP_SECONDS,
            'waveformSha256': hashlib.sha256(stitched).hexdigest(),
            'schedule': schedule,
        })
        total_file_seconds += file_seconds
        total_silence_seconds += silence_seconds
        total_submitted_seconds += submitted_seconds
        total_expected_room_seconds += submitted_seconds + STARTUP_OVERHEAD_SECONDS

    challenge_estimate = None
    if challenge_plan_path and challenge_plan_path.exists():
        chal = json.loads(challenge_plan_path.read_text())
        raw_sec = float(chal.get('estimatedRawSpeechSeconds', 32))
        count = len(chal.get('prompts', []))
        silence_sec = LEAD_SECONDS + TAIL_SECONDS + max(0, count - 1) * GAP_SECONDS
        submitted_sec = raw_sec + silence_sec
        challenge_estimate = {
            'promptCount': count,
            'estimatedRawSpeechSeconds': raw_sec,
            'insertedSilenceSeconds': silence_sec,
            'submittedSecondsPerArm': submitted_sec,
            'submittedSecondsAllThreeArms': submitted_sec * 3,
            'roomsPerArm': 1,
            'roomsAllThreeArms': 3,
            'roomCapSeconds': 120,
            'participantSecondsCeilingAllThreeArms': 3 * 2 * 120,
        }

    rooms_per_arm = len(batch_plans)
    hard_room_ceiling_per_arm = rooms_per_arm * ROOM_CAP_SECONDS
    return {
        'status': 'ready_offline_only',
        'configs': CONFIGS,
        'fixedParameters': {
            'model': 'prisma-v3.0',
            'language': 'en-IN',
            'format': 'transcribe',
            'sampleRateHz': SAMPLE_RATE,
            'endpointMs': ENDPOINT_MS,
            'continuationMs': CONTINUATION_MS,
            'maxTurnMs': MAX_TURN_MS,
            'leadSeconds': LEAD_SECONDS,
            'gapSeconds': GAP_SECONDS,
            'tailSeconds': TAIL_SECONDS,
            'roomCapSeconds': ROOM_CAP_SECONDS,
            'safetyPolicyChanged': False,
        },
        'partitions': {
            'previously_tested': list(PREVIOUSLY_TESTED),
            'unseen_corpus': list(UNSEEN_CORPUS),
        },
        'batches': batch_plans,
        'providerUsageEstimate': {
            'perArm': {
                'rooms': rooms_per_arm,
                'recordedAudioSeconds': round(total_file_seconds, 3),
                'insertedSilenceSeconds': round(total_silence_seconds, 3),
                'expectedSubmittedAudioSeconds': round(total_submitted_seconds, 3),
                'expectedRoomSeconds': round(total_expected_room_seconds, 3),
                'hardRoomSecondsCeiling': hard_room_ceiling_per_arm,
                'hardParticipantSecondsCeiling': hard_room_ceiling_per_arm * 2,
                'llmCalls': 0,
                'ttsCalls': 0,
            },
            'allThreeArmsABC': {
                'rooms': rooms_per_arm * 3,
                'recordedAudioSeconds': round(total_file_seconds * 3, 3),
                'insertedSilenceSeconds': round(total_silence_seconds * 3, 3),
                'expectedSubmittedAudioSeconds': round(total_submitted_seconds * 3, 3),
                'expectedRoomSeconds': round(total_expected_room_seconds * 3, 3),
                'hardRoomSecondsCeiling': hard_room_ceiling_per_arm * 3,
                'hardParticipantSecondsCeiling': hard_room_ceiling_per_arm * 6,
                'llmCalls': 0,
                'ttsCalls': 0,
            },
            'optionalChallengeSet': challenge_estimate,
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument('--recording-plan', type=Path, default=DEFAULT_RECORDING_PLAN)
    parser.add_argument('--challenge-plan', type=Path, default=DEFAULT_CHALLENGE_PLAN)
    parser.add_argument('--execute', action='store_true')
    parser.add_argument('--approved-provider-calls', action='store_true')
    parser.add_argument('--project', default='')
    args = parser.parse_args()

    if args.execute:
        if (not args.approved_provider_calls
                or args.project != 'voiceai'
                or os.getenv('VOXRAFT_M32_PROVIDER_APPROVED') != '1'):
            raise SystemExit(
                'External M3.2 execution requires --approved-provider-calls, '
                '--project voiceai, and VOXRAFT_M32_PROVIDER_APPROVED=1'
            )
        raise SystemExit(
            'M3.2 external runner is intentionally unexecuted until explicit approval is granted.'
        )

    plan = prepare_ablation_plan(args.manifest, args.recording_plan, args.challenge_plan)
    print(json.dumps(plan, indent=2))


if __name__ == '__main__':
    main()
