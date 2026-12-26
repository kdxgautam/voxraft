#!/usr/bin/env python3
"""Approved bounded 2-room M4 Cloud verification (adaptive vs fixed endpointing).

Stores all sanitized artifacts, checksums, and paired WAVs inside the persistent ignored
directory `evals/results/m4-cloud-verification/` (never /tmp).

Usage:
  backend/.venv/bin/python evals/livekit/m4_cloud_verify.py --prepare-only
  VOXRAFT_M4_PROVIDER_APPROVED=1 PLAYWRIGHT_CORE_DIR=... backend/.venv/bin/python evals/livekit/m4_cloud_verify.py voiceai
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
import re
import secrets
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import time
import wave
from pathlib import Path

import httpx
import yaml
from livekit import api

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
CORPUS_DIR = ROOT / 'evals' / 'audio-corpus'
MANIFEST_PATH = CORPUS_DIR / 'manifest.json'
RESULTS_DIR = ROOT / 'evals' / 'results' / 'm4-cloud-verification'
CONFIG_PATH = Path.home() / '.livekit' / 'cli-config.yaml'

SAMPLE_RATE = 16000
CHANNELS = 1
SAMPLE_WIDTH = 2

# Audio schedule constants (exact byte-identical waveform across both rooms)
LEAD_S = 0.500
GAP_1_2_S = 2.000
GAP_2_3_S = 2.300
GAP_3_4_S = 1.700
TAIL_S = 3.500

# Extract real human "Redis" from rec-0007.wav [1.820 s .. 2.720 s] with 0.500 s silence each side.
CLARIFY_SOURCE_ID = 'rec-0007'
CLARIFY_SLICE_START_S = 1.820
CLARIFY_SLICE_END_S = 2.720
CLARIFY_PAD_S = 0.500
# Verified speech energy inside rec-0007.wav: "Redis" ~1.920 s .. 2.480 s
CLARIFY_SPEECH_START_IN_SOURCE_S = 1.920
CLARIFY_SPEECH_END_IN_SOURCE_S = 2.480

# Approved hard usage caps
PER_ROOM_CAP_S = 75.0
PER_ROOM_ORCH_CAP_S = 70.0
TOTAL_ROOM_CAP_S = 150.0
TOTAL_PARTICIPANT_CAP_S = 300.0
MAX_SINGLE_WAV_S = 25.0
MAX_PAIRED_WAV_S = 50.0
MAX_TOTAL_SUBMITTED_AUDIO_S = 60.0
OVERALL_WALL_CAP_S = 150

SOURCE_CLIPS = ('rec-0022', 'rec-0014', 'rec-0007', 'rec-0004')

SHARED_RECOGNITION_CONFIG = {
    'VOXRAFT_VOICE_TRANSPORT': 'livekit',
    'VOXRAFT_SPEECH_MODE': 'gnani',
    'VOXRAFT_LIVEKIT_MUTATIONS': '1',
    'VOXRAFT_STT_ADAPTATION': 'keyterms_topic',
    'GNANI_STT_LANGUAGE': 'en-IN',
    'VOXRAFT_ENDPOINT_MS': '900',
    'VOXRAFT_COMPLETE_ENDPOINT_MS': '350',
    'VOXRAFT_AMBIGUOUS_ENDPOINT_MS': '900',
    'VOXRAFT_CONTINUATION_MS': '4000',
    'VOXRAFT_MAX_TURN_MS': '30000',
    'VOXRAFT_WORKER_IDLE_PROCESSES': '0',
    'VOXRAFT_M3_SMOKE_REPLAY_ONCE': '0',
}

_JWT_RE = re.compile(r'eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+')


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def sanitize_text(text: str, extra_secrets: list[str] | None = None) -> str:
    out = _JWT_RE.sub('[jwt-redacted]', text)
    for item in extra_secrets or []:
        if item and len(item) >= 6:
            out = out.replace(item, '[secret-redacted]')
    return out


def percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, math.ceil(p * len(ordered)) - 1))
    return round(ordered[idx], 1)


def summarize_latencies(values: list[float]) -> dict:
    clean = [float(v) for v in values if v is not None]
    if not clean:
        return {'n': 0, 'p50Ms': None, 'p95Ms': None, 'meanMs': None, 'minMs': None, 'maxMs': None}
    return {
        'n': len(clean),
        'p50Ms': percentile(clean, 0.50),
        'p95Ms': percentile(clean, 0.95),
        'meanMs': round(sum(clean) / len(clean), 1),
        'minMs': round(min(clean), 1),
        'maxMs': round(max(clean), 1),
    }


def _read_pcm(path: Path) -> tuple[bytes, int, float]:
    with wave.open(str(path), 'rb') as w:
        if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (SAMPLE_RATE, CHANNELS, SAMPLE_WIDTH):
            raise RuntimeError(f'unexpected audio format in {path}')
        frames = w.getnframes()
        return w.readframes(frames), frames, frames / SAMPLE_RATE


def _write_wav(path: Path, pcm: bytes) -> None:
    with wave.open(str(path), 'wb') as w:
        w.setnchannels(CHANNELS)
        w.setsampwidth(SAMPLE_WIDTH)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm)
    path.chmod(0o600)


def _silence(seconds: float) -> bytes:
    return b'\x00' * (round(seconds * SAMPLE_RATE) * SAMPLE_WIDTH)


def build_paired_audio(
    manifest_path: Path = MANIFEST_PATH,
    audio_root: Path = CORPUS_DIR,
    out_dir: Path = RESULTS_DIR,
) -> dict:
    """Verify frozen source hashes, build m4_clarify_redis.wav & byte-identical m4_paired_audio.wav."""
    manifest = json.loads(manifest_path.read_text())
    by_id = {r['id']: r for r in manifest['recordings']}
    source_hashes = {}
    for cid in SOURCE_CLIPS:
        if cid not in by_id:
            raise RuntimeError(f'missing source clip {cid} in manifest')
        wav_path = audio_root / by_id[cid]['file']
        digest = sha256_file(wav_path)
        if digest != by_id[cid]['sha256']:
            raise RuntimeError(f'SHA-256 mismatch for frozen clip {cid}')
        source_hashes[cid] = digest

    out_dir.mkdir(parents=True, exist_ok=True)
    out_dir.chmod(0o700)

    # Extract real human "Redis" from rec-0007.wav
    rec7_pcm, _, _ = _read_pcm(audio_root / by_id[CLARIFY_SOURCE_ID]['file'])
    start_frame = round(CLARIFY_SLICE_START_S * SAMPLE_RATE)
    end_frame = round(CLARIFY_SLICE_END_S * SAMPLE_RATE)
    slice_pcm = rec7_pcm[start_frame * SAMPLE_WIDTH : end_frame * SAMPLE_WIDTH]
    clarify_pcm = _silence(CLARIFY_PAD_S) + slice_pcm + _silence(CLARIFY_PAD_S)
    clarify_path = out_dir / 'm4_clarify_redis.wav'
    _write_wav(clarify_path, clarify_pcm)
    clarify_dur = len(clarify_pcm) / (SAMPLE_RATE * SAMPLE_WIDTH)
    clarify_speech_start = CLARIFY_PAD_S + (CLARIFY_SPEECH_START_IN_SOURCE_S - CLARIFY_SLICE_START_S)
    clarify_speech_end = CLARIFY_PAD_S + (CLARIFY_SPEECH_END_IN_SOURCE_S - CLARIFY_SLICE_START_S)

    clip_22_pcm, _, dur_22 = _read_pcm(audio_root / by_id['rec-0022']['file'])
    clip_14_pcm, _, dur_14 = _read_pcm(audio_root / by_id['rec-0014']['file'])
    clip_04_pcm, _, dur_04 = _read_pcm(audio_root / by_id['rec-0004']['file'])

    # Build timeline windows relative to playbackStartMs
    cursor = 0.0
    parts = []
    windows = []

    def append_silence(sec: float) -> None:
        nonlocal cursor
        buf = _silence(sec)
        parts.append(buf)
        cursor += len(buf) / (SAMPLE_RATE * SAMPLE_WIDTH)

    def append_clip(name: str, pcm: bytes, speech_rel_start: float, speech_rel_end: float, expected_text: str, role: str) -> None:
        nonlocal cursor
        clip_start = cursor
        dur = len(pcm) / (SAMPLE_RATE * SAMPLE_WIDTH)
        parts.append(pcm)
        cursor += dur
        windows.append({
            'id': name,
            'role': role,
            'expectedText': expected_text,
            'clipStartS': round(clip_start, 3),
            'clipEndS': round(cursor, 3),
            'speechStartS': round(clip_start + speech_rel_start, 3),
            'speechEndS': round(clip_start + speech_rel_end, 3),
            'durationS': round(dur, 3),
        })

    append_silence(LEAD_S)
    append_clip(
        'rec-0022',
        clip_22_pcm,
        by_id['rec-0022']['speechTiming']['startSeconds'],
        by_id['rec-0022']['speechTiming']['endSeconds'],
        'No, use Redis instead',
        'correction',
    )
    append_silence(GAP_1_2_S)
    append_clip(
        'rec-0014',
        clip_14_pcm,
        by_id['rec-0014']['speechTiming']['startSeconds'],
        by_id['rec-0014']['speechTiming']['endSeconds'],
        'make this blue',
        'ambiguous_request',
    )
    append_silence(GAP_2_3_S)
    append_clip(
        'm4_clarify_redis',
        clarify_pcm,
        clarify_speech_start,
        clarify_speech_end,
        'Redis',
        'voice_clarification',
    )
    append_silence(GAP_3_4_S)
    append_clip(
        'rec-0004',
        clip_04_pcm,
        by_id['rec-0004']['speechTiming']['startSeconds'],
        by_id['rec-0004']['speechTiming']['endSeconds'],
        'connect frontend to auth service',
        'consecutive_command',
    )
    append_silence(TAIL_S)

    paired_pcm = b''.join(parts)
    paired_path = out_dir / 'm4_paired_audio.wav'
    _write_wav(paired_path, paired_pcm)
    duration_s = round(len(paired_pcm) / (SAMPLE_RATE * SAMPLE_WIDTH), 3)
    paired_total_s = round(duration_s * 2, 3)

    if duration_s > MAX_SINGLE_WAV_S:
        raise RuntimeError(f'single paired WAV {duration_s:.3f}s exceeds preflight limit {MAX_SINGLE_WAV_S}s')
    if paired_total_s > MAX_PAIRED_WAV_S:
        raise RuntimeError(f'paired audio total {paired_total_s:.3f}s exceeds preflight limit {MAX_PAIRED_WAV_S}s')
    if paired_total_s > MAX_TOTAL_SUBMITTED_AUDIO_S:
        raise RuntimeError(f'paired audio total {paired_total_s:.3f}s exceeds approved 60s submission cap')

    meta = {
        'sampleRateHz': SAMPLE_RATE,
        'channels': CHANNELS,
        'sampleWidthBytes': SAMPLE_WIDTH,
        'durationPerRoomSeconds': duration_s,
        'pairedTwoRoomAudioSeconds': paired_total_s,
        'approvedSubmissionCapSeconds': MAX_TOTAL_SUBMITTED_AUDIO_S,
        'headroomForConnectAndProbeSeconds': round(MAX_TOTAL_SUBMITTED_AUDIO_S - paired_total_s, 3),
        'clarifyClip': {
            'path': str(clarify_path),
            'sourceClip': CLARIFY_SOURCE_ID,
            'sliceSeconds': [CLARIFY_SLICE_START_S, CLARIFY_SLICE_END_S],
            'padEachSideSeconds': CLARIFY_PAD_S,
            'durationSeconds': round(clarify_dur, 3),
            'speechWithinClipSeconds': [round(clarify_speech_start, 3), round(clarify_speech_end, 3)],
            'sha256': sha256_file(clarify_path),
        },
        'pairedWav': {
            'path': str(paired_path),
            'sha256': sha256_file(paired_path),
            'pcmSha256': sha256_bytes(paired_pcm),
        },
        'sourceSha256': source_hashes,
        'gapsSeconds': {
            'lead': LEAD_S,
            'between1And2': GAP_1_2_S,
            'between2And3': GAP_2_3_S,
            'between3And4': GAP_3_4_S,
            'tail': TAIL_S,
        },
        'windows': windows,
    }
    (out_dir / 'checksums.json').write_text(json.dumps(meta, indent=2) + '\n')
    (out_dir / 'checksums.json').chmod(0o600)
    return meta


def parse_json_logs(log_path: Path) -> list[dict]:
    values = []
    if not log_path.exists():
        return values
    for line in log_path.read_text(errors='replace').splitlines():
        if '{' not in line:
            continue
        try:
            values.append(json.loads(line[line.index('{'):]))
        except (ValueError, json.JSONDecodeError):
            pass
    return values


def _assign_to_windows(items: list[dict], windows: list[dict], playback_start_ms: float) -> tuple[list[list[dict]], list[dict]]:
    buckets: list[list[dict]] = [[] for _ in windows]
    unassigned: list[dict] = []
    if len(items) == len(windows) and all(
        items[i]['atMs'] >= playback_start_ms + windows[i]['speechStartS'] * 1000.0
        for i in range(len(windows))
    ) and all(items[i]['atMs'] <= items[i + 1]['atMs'] for i in range(len(items) - 1)):
        for i, item in enumerate(items):
            buckets[i].append(item)
        return buckets, unassigned
    for item in items:
        rel_s = (item['atMs'] - playback_start_ms) / 1000.0
        if rel_s < windows[0]['speechStartS']:
            unassigned.append(item)
            continue
        target = 0
        for i, win in enumerate(windows):
            if rel_s >= win['speechStartS']:
                target = i
        buckets[target].append(item)
    return buckets, unassigned


def score_m4_arm(
    *,
    arm: str,
    strategy: str,
    browser_result: dict,
    backend_logs: list[dict],
    worker_logs: list[dict],
    audio_meta: dict,
    session_row: dict | None,
    session_count: int,
    leases: int | None,
    cloud_after: bool | None,
    emergency_cleanup: bool,
    hard_cap_fired: bool,
    wall_elapsed_s: float,
) -> dict:
    """Compute startup stages, matched endpointing/receipt latencies, splits, correctness, and cleanup."""
    windows = audio_meta['windows']
    playback = browser_result.get('playback') or {}
    playback_start_ms = playback.get('playbackStartMs')
    voice_events = browser_result.get('events') or []
    connected_ms = next((e.get('elapsedMs') for e in voice_events if e.get('event') == 'CONNECTED'), None)
    disconnect_ms = next((e.get('elapsedMs') for e in reversed(voice_events) if e.get('event') == 'DISCONNECTING'), None)
    room_seconds = round((disconnect_ms - connected_ms) / 1000.0, 3) if connected_ms is not None and disconnect_ms is not None else None

    # Backend, worker, browser startup stages
    provision = next((v for v in backend_logs if v.get('event') == 'session_provision_timing'), None)
    worker_connected = next((v for v in worker_logs if v.get('message') == 'worker.connected'), None)
    worker_ready = next((v for v in worker_logs if v.get('message') == 'worker.ready'), None)
    worker_speech_init = next((v for v in worker_logs if v.get('message') == 'worker.speech_initialized'), None)
    worker_first_event = next((v for v in worker_logs if v.get('message') == 'worker.first_provider_event'), None)
    worker_summaries = [v for v in worker_logs if v.get('message') == 'worker.speech_summary']
    worker_summary = worker_summaries[0] if len(worker_summaries) == 1 else None
    worker_warnings = [
        {'message': v.get('message'), 'level': v.get('level'), 'failure_type': v.get('failure_type')}
        for v in worker_logs
        if v.get('level') in ('ERROR', 'WARNING')
    ]
    browser_startup = next((e for e in voice_events if e.get('event') == 'startup_timing'), None)

    startup_stages = {
        'backendProvision': {
            'authMs': provision.get('authMs') if provision else None,
            'roomProvisionMs': provision.get('roomProvisionMs') if provision else None,
            'dispatchMs': provision.get('dispatchMs') if provision else None,
            'totalMs': provision.get('totalMs') if provision else None,
        },
        'browser': {
            'sdkImportMs': browser_startup.get('sdkImportMs') if browser_startup else None,
            'sessionCreateMs': browser_startup.get('sessionCreateMs') if browser_startup else None,
            'roomConnectMs': browser_startup.get('roomConnectMs') if browser_startup else None,
            'micCreateMs': browser_startup.get('micCreateMs') if browser_startup else None,
            'micPublishMs': browser_startup.get('micPublishMs') if browser_startup else None,
            'workerReadyMs': browser_startup.get('workerReadyMs') if browser_startup else None,
            'listeningMs': browser_startup.get('listeningMs') if browser_startup else None,
            'workerPipelineTiming': browser_startup.get('workerPipelineTiming') if browser_startup else None,
        },
        'worker': {
            'connectedPresent': worker_connected is not None,
            'readyPresent': worker_ready is not None,
            'micSubscribeMs': worker_speech_init.get('mic_subscribe_ms') if worker_speech_init else None,
            'sttInitMs': worker_speech_init.get('stt_init_ms') if worker_speech_init else None,
            'firstProviderEventMs': worker_first_event.get('first_provider_event_ms') if worker_first_event else None,
            'firstEventSinceJobStartMs': worker_first_event.get('since_job_start_ms') if worker_first_event else None,
        },
    }

    # Matched Phase A analysis
    segments = browser_result.get('matchedSegments') or []
    pairs = browser_result.get('matchedPairs') or []
    turns_only = [p['turn'] for p in pairs]

    turn_metrics = []
    premature_splits = 0
    speech_end_to_final_vals = []
    final_to_turn_vals = []
    speech_end_to_turn_vals = []
    turn_to_receipt_vals = []
    speech_end_to_receipt_vals = []

    if playback_start_ms is not None:
        seg_buckets, _ = _assign_to_windows(segments, windows, playback_start_ms)
        turn_buckets, _ = _assign_to_windows(turns_only, windows, playback_start_ms)
        receipt_by_turn = {p['turn'].get('turnId'): p.get('receipt') for p in pairs}

        for idx, win in enumerate(windows):
            w_segs = seg_buckets[idx]
            w_turns = turn_buckets[idx]
            speech_end_abs_ms = playback_start_ms + win['speechEndS'] * 1000.0
            if len(w_turns) > 1:
                premature_splits += len(w_turns) - 1
            first_turn = w_turns[0] if w_turns else None
            last_seg = w_segs[-1] if w_segs else None
            receipt = receipt_by_turn.get(first_turn.get('turnId')) if first_turn else None

            s_to_f = round(last_seg['atMs'] - speech_end_abs_ms, 1) if last_seg else None
            f_to_t = round(first_turn['atMs'] - last_seg['atMs'], 1) if (first_turn and last_seg) else None
            s_to_t = round(first_turn['atMs'] - speech_end_abs_ms, 1) if first_turn else None
            t_to_r = round(receipt['atMs'] - first_turn['atMs'], 1) if (first_turn and receipt and receipt.get('atMs') is not None) else None
            s_to_r = round(receipt['atMs'] - speech_end_abs_ms, 1) if (receipt and receipt.get('atMs') is not None) else None

            if s_to_f is not None:
                speech_end_to_final_vals.append(s_to_f)
            if f_to_t is not None:
                final_to_turn_vals.append(f_to_t)
            if s_to_t is not None:
                speech_end_to_turn_vals.append(s_to_t)
            if t_to_r is not None:
                turn_to_receipt_vals.append(t_to_r)
            if s_to_r is not None:
                speech_end_to_receipt_vals.append(s_to_r)

            turn_metrics.append({
                'windowId': win['id'],
                'role': win['role'],
                'expectedText': win['expectedText'],
                'turnCount': len(w_turns),
                'segmentCount': len(w_segs),
                'transcript': first_turn.get('text') if first_turn else None,
                'reason': first_turn.get('reason') if first_turn else None,
                'turnId': first_turn.get('turnId') if first_turn else None,
                'commandId': receipt.get('commandId') if receipt else None,
                'outcome': receipt.get('outcome') if receipt else None,
                'committedRevision': receipt.get('committedRevision') if receipt else None,
                'receiptReason': receipt.get('reason') if receipt else None,
                'speechEndToFinalMs': s_to_f,
                'finalToTurnMs': f_to_t,
                'speechEndToTurnMs': s_to_t,
                'turnToReceiptMs': t_to_r,
                'speechEndToReceiptMs': s_to_r,
            })

    # Scene & intended-action checks
    after_scene = browser_result.get('sceneAfterMatchedVoice') or {}
    nodes = after_scene.get('nodes') or []
    edges = after_scene.get('edges') or []
    redis_node = next((n for n in nodes if re.fullmatch(r'redis', n.get('label', '').strip(), re.I)), None)
    kafka_node = next((n for n in nodes if re.fullmatch(r'kafka', n.get('label', '').strip(), re.I)), None)
    frontend_node = next((n for n in nodes if re.fullmatch(r'frontend', n.get('label', '').strip(), re.I)), None)
    auth_node = next((n for n in nodes if re.fullmatch(r'auth service', n.get('label', '').strip(), re.I)), None)
    fe_to_auth = bool(
        frontend_node
        and auth_node
        and any(e.get('sourceId') == frontend_node['id'] and e.get('targetId') == auth_node['id'] for e in edges)
    )

    t1 = turn_metrics[0] if len(turn_metrics) > 0 else {}
    t2 = turn_metrics[1] if len(turn_metrics) > 1 else {}
    t3 = turn_metrics[2] if len(turn_metrics) > 2 else {}
    t4 = turn_metrics[3] if len(turn_metrics) > 3 else {}

    planner_calls = browser_result.get('plannerMockCallsAfterMatchedVoice', 0)
    checks = {
        'fourDistinctTurns': len(turn_metrics) == 4 and all(m['turnCount'] == 1 for m in turn_metrics),
        'zeroPrematureSplits': premature_splits == 0,
        'turn1CorrectionApplied': t1.get('outcome') == 'applied' and redis_node is not None and kafka_node is None and planner_calls == 1,
        'turn2ClarificationRequired': t2.get('outcome') == 'clarification_required',
        'turn3VoiceClarificationZeroPlanner': t3.get('outcome') == 'applied' and (redis_node or {}).get('color') == '#3b82f6' and planner_calls == 1,
        'turn4ConsecutiveEdgeApplied': t4.get('outcome') == 'applied' and fe_to_auth,
        'leaseRenewalProbeOk': bool((browser_result.get('leaseProbe') or {}).get('ok')),
        'leaseHeartbeatAdvanced': bool(session_row and session_row.get('heartbeat', 0) >= session_row.get('created', 0) and session_row.get('heartbeat', 0) > 0),
        'undoProbeOk': bool((browser_result.get('undoProbe') or {}).get('ok')),
        'persistenceOk': bool(browser_result.get('persistenceOk')),
        'cleanupOk': (
            session_row is not None
            and session_row.get('status') == 'ended'
            and session_count == 1
            and leases == 0
            and cloud_after is False
        ),
        'roomCapOk': room_seconds is not None and room_seconds <= PER_ROOM_CAP_S,
        'noHardCapFired': not hard_cap_fired and not browser_result.get('capFired', False),
    }

    worker_frames = worker_summary.get('audio_frames') if worker_summary else None
    worker_audio_s = round(worker_frames * 0.02, 3) if isinstance(worker_frames, int) else None

    return {
        'arm': arm,
        'endpointStrategy': strategy,
        'status': 'accepted' if browser_result.get('event') == 'complete' and all(checks.values()) else 'incomplete',
        'browserEvent': browser_result.get('event'),
        'browserError': browser_result.get('error'),
        'sessionId': browser_result.get('sessionId') or (session_row or {}).get('id'),
        'projectId': browser_result.get('projectId'),
        'checks': checks,
        'prematureSplits': premature_splits,
        'completedTurnsCount': len(turns_only),
        'plannerMockCallsAfterMatchedVoice': planner_calls,
        'plannerMockCallsTotal': browser_result.get('plannerMockCallsTotal', planner_calls),
        'startupStages': startup_stages,
        'endpointingSummary': {
            'speechEndToFinalMs': summarize_latencies(speech_end_to_final_vals),
            'finalToTurnMs': summarize_latencies(final_to_turn_vals),
            'speechEndToTurnMs': summarize_latencies(speech_end_to_turn_vals),
            'turnToReceiptMs': summarize_latencies(turn_to_receipt_vals),
            'speechEndToReceiptMs': summarize_latencies(speech_end_to_receipt_vals),
        },
        'turns': turn_metrics,
        'rawMatchedSegments': segments,
        'rawMatchedPairs': pairs,
        'postMatchedProbes': {
            'leaseProbe': browser_result.get('leaseProbe'),
            'undoProbe': browser_result.get('undoProbe'),
            'stored': browser_result.get('stored'),
            'persistenceOk': browser_result.get('persistenceOk'),
            'persistenceReason': browser_result.get('persistenceReason'),
        },
        'usage': {
            'roomSeconds': room_seconds,
            'participantSecondsUpperBound': round(room_seconds * 2, 3) if room_seconds is not None else None,
            'workerAudioFrames': worker_frames,
            'workerAudioSecondsApprox': worker_audio_s,
            'decodedPlaybackSeconds': playback.get('decodedAudioSeconds'),
            'wallElapsedSeconds': round(wall_elapsed_s, 3),
        },
        'workerConfigEcho': {
            'endpointStrategy': worker_summary.get('endpoint_strategy') if worker_summary else None,
            'endpointMs': worker_summary.get('endpoint_ms') if worker_summary else None,
            'sttAdaptation': worker_summary.get('stt_adaptation') if worker_summary else None,
            'keytermsCount': worker_summary.get('keyterms_count') if worker_summary else None,
            'topicEnabled': worker_summary.get('topic_enabled') if worker_summary else None,
        },
        'cleanup': {
            'sessionStatus': session_row.get('status') if session_row else None,
            'sessionRows': session_count,
            'leases': leases,
            'cloudRoomAfter': cloud_after,
            'emergencyCloudCleanup': emergency_cleanup,
        },
        'workerWarnings': worker_warnings,
        'browserErrors': browser_result.get('errors') or [],
    }


def _secret(name: str) -> str:
    env_val = os.getenv(name, '').strip()
    if env_val:
        return env_val
    env_path = ROOT / 'backend' / '.env'
    for line in env_path.read_text().splitlines():
        if line.startswith(name + '='):
            value = line.split('=', 1)[1].strip().strip('"\'')
            if value:
                return value
    raise RuntimeError(f'{name} is not configured locally')


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def _db_session(db: Path) -> tuple[dict | None, int]:
    if not db.exists():
        return None, 0
    with sqlite3.connect(db) as conn:
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute('select id,status,created,heartbeat,expires from livekit_sessions').fetchall()
        except sqlite3.OperationalError:
            return None, 0
    return (dict(rows[-1]) if rows else None), len(rows)


def _lease_count(db: Path) -> int | None:
    if not db.exists():
        return None
    with sqlite3.connect(db) as conn:
        try:
            return conn.execute('select count(*) from voice_sessions').fetchone()[0]
        except sqlite3.OperationalError:
            return None


async def _cloud_room_exists(project: dict, sid: str) -> bool:
    async with api.LiveKitAPI(url=project['url'], api_key=project['api_key'], api_secret=project['api_secret']) as client:
        result = await client.room.list_rooms(api.ListRoomsRequest(names=['vx-' + sid]))
        return bool(result.rooms)


async def _delete_cloud_room(project: dict, sid: str) -> None:
    async with api.LiveKitAPI(url=project['url'], api_key=project['api_key'], api_secret=project['api_secret']) as client:
        await client.room.delete_room(api.DeleteRoomRequest(room='vx-' + sid))


def run_arm(
    *,
    arm: str,
    strategy: str,
    project: dict,
    gnani_key: str,
    paired_wav: Path,
    audio_meta: dict,
    out_dir: Path,
    playwright_dir: str,
) -> dict:
    db = out_dir / f'{arm}.sqlite3'
    if db.exists():
        db.unlink()
    port = _free_port()
    base = f'http://127.0.0.1:{port}'
    auth_secret = secrets.token_hex(32)
    secrets_to_scrub = [project['api_key'], project['api_secret'], gnani_key, auth_secret]

    common = {k: os.environ[k] for k in ('PATH', 'HOME') if k in os.environ}
    common.update(SHARED_RECOGNITION_CONFIG)
    common.update(
        LIVEKIT_URL=project['url'],
        LIVEKIT_API_KEY=project['api_key'],
        LIVEKIT_API_SECRET=project['api_secret'],
        LIVEKIT_AGENT_NAME='voxraft-voice',
        VOXRAFT_ENDPOINT_STRATEGY=strategy,
    )
    # Explicitly pass ZERO external LLM keys and ZERO TTS settings.
    backend_env = dict(
        common,
        VOXRAFT_ENV='development',
        STATIC_DIR=str(ROOT / 'dist'),
        BOLCANVAS_DB_PATH=str(db),
        AUTH_SECRET_KEY=auth_secret,
    )
    worker_env = dict(
        common,
        GNANI_API_KEY=gnani_key,
    )

    backend_log_path = out_dir / f'backend_{arm}.log'
    worker_log_path = out_dir / f'worker_{arm}.log'
    browser_stderr_path = out_dir / f'browser_{arm}.stderr.log'
    backend_log = backend_log_path.open('w')
    worker_log = worker_log_path.open('w')
    browser_stderr = browser_stderr_path.open('w')
    for p in (backend_log_path, worker_log_path, browser_stderr_path):
        p.chmod(0o600)

    backend = worker = browser = None
    browser_events = []
    sid = None
    ticket_seen_at = None
    hard_cap_fired = False
    started = time.monotonic()

    try:
        backend = subprocess.Popen(
            [str(ROOT / 'backend/.venv/bin/uvicorn'), 'main:app', '--host', '127.0.0.1', '--port', str(port)],
            cwd=ROOT / 'backend',
            env=backend_env,
            stdout=backend_log,
            stderr=subprocess.STDOUT,
        )
        for _ in range(60):
            try:
                if httpx.get(base + '/api/health', timeout=0.5).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.2)
        else:
            raise RuntimeError(f'{arm}: backend startup failed')

        worker = subprocess.Popen(
            [str(ROOT / 'voice_agent/.venv/bin/python'), 'worker.py', 'start'],
            cwd=ROOT / 'voice_agent',
            env=worker_env,
            stdout=worker_log,
            stderr=subprocess.STDOUT,
        )
        # Brief wait for worker registration before opening browser room.
        time.sleep(2.5)

        browser = subprocess.Popen(
            [shutil.which('node'), str(HERE / 'm4_cloud_verify.mjs'), base, str(paired_wav), arm, str(int(PER_ROOM_ORCH_CAP_S * 1000))],
            cwd=ROOT,
            env=dict(os.environ, PLAYWRIGHT_CORE_DIR=playwright_dir),
            stdout=subprocess.PIPE,
            stderr=browser_stderr,
            text=True,
            bufsize=1,
        )

        import select
        while True:
            row, count = _db_session(db)
            if count > 1:
                raise RuntimeError(f'{arm}: more than one Cloud session provisioned')
            if row and ticket_seen_at is None:
                sid = row['id']
                ticket_seen_at = time.monotonic()
            if ticket_seen_at and time.monotonic() - ticket_seen_at > PER_ROOM_ORCH_CAP_S:
                hard_cap_fired = True
                raise TimeoutError(f'{arm}: room orchestration cap reached')
            if browser.poll() is not None:
                remaining = browser.stdout.read()
                for line in remaining.splitlines():
                    try:
                        browser_events.append(json.loads(line))
                    except json.JSONDecodeError:
                        pass
                break
            ready, _, _ = select.select([browser.stdout], [], [], 0.25)
            if ready:
                line = browser.stdout.readline()
                if line:
                    try:
                        ev = json.loads(line)
                        browser_events.append(ev)
                        if ev.get('event') == 'ready':
                            print(f'[{arm}] worker ready; matched playback active', flush=True)
                    except json.JSONDecodeError:
                        pass
    finally:
        if browser and browser.poll() is None:
            browser.terminate()
            try:
                browser.wait(timeout=4)
            except subprocess.TimeoutExpired:
                browser.kill()
                browser.wait(timeout=5)
        row, count = _db_session(db)
        if row and row['status'] == 'closing':
            # Wait briefly for an in-flight DELETE /api/voice/sessions/{sid} to finish.
            grace_end = time.monotonic() + 3.0
            while time.monotonic() < grace_end:
                time.sleep(0.25)
                row, count = _db_session(db)
                if not row or row['status'] != 'closing':
                    break
        if row:
            sid = row['id']
        emergency = False
        if sid:
            try:
                if asyncio.run(_cloud_room_exists(project, sid)):
                    asyncio.run(_delete_cloud_room(project, sid))
                    emergency = True
            except Exception as exc:
                print(f'[{arm}] cloud cleanup warning: {type(exc).__name__}', flush=True)
        for proc in (worker, backend):
            if proc and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
        backend_log.close()
        worker_log.close()
        browser_stderr.close()

        # Scrub any potential secrets from persisted logs before reading/leaving on disk.
        for p in (backend_log_path, worker_log_path, browser_stderr_path):
            if p.exists():
                p.write_text(sanitize_text(p.read_text(errors='replace'), secrets_to_scrub))
                p.chmod(0o600)

        row, count = _db_session(db)
        leases = _lease_count(db)
        cloud_after = asyncio.run(_cloud_room_exists(project, sid)) if sid else None
        # Remove raw SQLite file after capturing sanitized metadata.
        if db.exists():
            db.unlink()

        backend_logs = parse_json_logs(backend_log_path)
        worker_logs = parse_json_logs(worker_log_path)
        result = browser_events[-1] if browser_events else {}
        report = score_m4_arm(
            arm=arm,
            strategy=strategy,
            browser_result=result,
            backend_logs=backend_logs,
            worker_logs=worker_logs,
            audio_meta=audio_meta,
            session_row=row,
            session_count=count,
            leases=leases,
            cloud_after=cloud_after,
            emergency_cleanup=emergency,
            hard_cap_fired=hard_cap_fired,
            wall_elapsed_s=time.monotonic() - started,
        )
        out_path = out_dir / f'room_{arm}.json'
        out_path.write_text(json.dumps(report, indent=2) + '\n')
        out_path.chmod(0o600)
        return report


def main() -> int:
    parser = argparse.ArgumentParser(description='M4 bounded 2-room Cloud verification')
    parser.add_argument('project', nargs='?', help='LiveKit CLI project name (must be voiceai)')
    parser.add_argument('--prepare-only', action='store_true', help='Build paired WAV and verify caps offline only')
    parser.add_argument('--only-arm', choices=('adaptive', 'fixed'), help='Run only one arm (loads existing adaptive report when running fixed)')
    args = parser.parse_args()

    audio_meta = build_paired_audio()
    if args.prepare_only:
        print(json.dumps({
            'prepared': True,
            'resultsDir': str(RESULTS_DIR),
            'durationPerRoomSeconds': audio_meta['durationPerRoomSeconds'],
            'pairedTwoRoomAudioSeconds': audio_meta['pairedTwoRoomAudioSeconds'],
            'approvedSubmissionCapSeconds': audio_meta['approvedSubmissionCapSeconds'],
            'clarifyClip': audio_meta['clarifyClip'],
            'pairedWav': audio_meta['pairedWav'],
        }, indent=2))
        return 0

    if os.getenv('VOXRAFT_M4_PROVIDER_APPROVED') != '1':
        raise SystemExit('M4 Cloud verification requires VOXRAFT_M4_PROVIDER_APPROVED=1')
    if args.project != 'voiceai':
        raise SystemExit('Usage: m4_cloud_verify.py voiceai')
    playwright_dir = os.getenv('PLAYWRIGHT_CORE_DIR') or str(Path.home() / '.npm/_npx/31e32ef8478fbf80')
    if not Path(playwright_dir).exists() or not shutil.which('node'):
        raise SystemExit('PLAYWRIGHT_CORE_DIR and Node are required')

    cfg = yaml.safe_load(CONFIG_PATH.read_text())
    project = next((p for p in cfg['projects'] if p['name'] == 'voiceai'), None)
    if not project:
        raise SystemExit('voiceai project not found in ~/.livekit/cli-config.yaml')
    gnani_key = _secret('GNANI_API_KEY')
    paired_wav = Path(audio_meta['pairedWav']['path'])

    run_config = {
        'runAt': time.strftime('%Y-%m-%dT%H:%M:%S%z'),
        'cloudProject': 'voiceai',
        'arms': [
            {'arm': 'adaptive', 'VOXRAFT_ENDPOINT_STRATEGY': 'adaptive'},
            {'arm': 'fixed', 'VOXRAFT_ENDPOINT_STRATEGY': 'fixed'},
        ],
        'sharedRecognitionConfig': SHARED_RECOGNITION_CONFIG,
        'externalLlmConfigured': False,
        'ttsConfigured': False,
        'caps': {
            'rooms': 2,
            'perRoomSeconds': PER_ROOM_CAP_S,
            'totalRoomSeconds': TOTAL_ROOM_CAP_S,
            'totalParticipantSecondsUpperBound': TOTAL_PARTICIPANT_CAP_S,
            'totalSubmittedAudioSeconds': MAX_TOTAL_SUBMITTED_AUDIO_S,
        },
        'pairedWavSha256': audio_meta['pairedWav']['sha256'],
        'durationPerRoomSeconds': audio_meta['durationPerRoomSeconds'],
    }
    (RESULTS_DIR / 'config.json').write_text(json.dumps(run_config, indent=2) + '\n')
    (RESULTS_DIR / 'config.json').chmod(0o600)

    def overdue(_sig, _frame):
        raise TimeoutError('overall M4 Cloud verification wall cap exceeded')

    signal.signal(signal.SIGALRM, overdue)
    signal.alarm(OVERALL_WALL_CAP_S)
    reports = []
    try:
        if args.only_arm == 'fixed':
            adaptive_path = RESULTS_DIR / 'room_adaptive.json'
            if not adaptive_path.exists():
                raise RuntimeError('existing room_adaptive.json is required for --only-arm fixed')
            r1 = json.loads(adaptive_path.read_text())
            reports.append(r1)
            r1_audio = r1['usage']['workerAudioSecondsApprox'] or audio_meta['durationPerRoomSeconds']
            if r1_audio + audio_meta['durationPerRoomSeconds'] + 3.0 > MAX_TOTAL_SUBMITTED_AUDIO_S:
                raise RuntimeError(f'Room 1 audio ({r1_audio}s) risks 60s cap for Room 2; aborting')
            r2 = run_arm(
                arm='fixed',
                strategy='fixed',
                project=project,
                gnani_key=gnani_key,
                paired_wav=paired_wav,
                audio_meta=audio_meta,
                out_dir=RESULTS_DIR,
                playwright_dir=playwright_dir,
            )
            reports.append(r2)
            print(f"[fixed] status={r2['status']} audio={r2['usage']['workerAudioSecondsApprox']}s room={r2['usage']['roomSeconds']}s cleanup={r2['checks']['cleanupOk']}", flush=True)
        else:
            r1 = run_arm(
                arm='adaptive',
                strategy='adaptive',
                project=project,
                gnani_key=gnani_key,
                paired_wav=paired_wav,
                audio_meta=audio_meta,
                out_dir=RESULTS_DIR,
                playwright_dir=playwright_dir,
            )
            reports.append(r1)
            print(f"[adaptive] status={r1['status']} audio={r1['usage']['workerAudioSecondsApprox']}s room={r1['usage']['roomSeconds']}s cleanup={r1['checks']['cleanupOk']}", flush=True)

            if args.only_arm != 'adaptive':
                if not r1['checks']['cleanupOk']:
                    raise RuntimeError('Room 1 cleanup verification failed; aborting before Room 2')
                r1_audio = r1['usage']['workerAudioSecondsApprox'] or audio_meta['durationPerRoomSeconds']
                if r1_audio + audio_meta['durationPerRoomSeconds'] + 3.0 > MAX_TOTAL_SUBMITTED_AUDIO_S:
                    raise RuntimeError(f'Room 1 audio ({r1_audio}s) risks 60s cap for Room 2; aborting before Room 2')
                if r1['status'] != 'accepted':
                    raise RuntimeError(f"Room 1 did not pass all checks ({[k for k, v in r1['checks'].items() if not v]}); aborting before Room 2")

                r2 = run_arm(
                    arm='fixed',
                    strategy='fixed',
                    project=project,
                    gnani_key=gnani_key,
                    paired_wav=paired_wav,
                    audio_meta=audio_meta,
                    out_dir=RESULTS_DIR,
                    playwright_dir=playwright_dir,
                )
                reports.append(r2)
                print(f"[fixed] status={r2['status']} audio={r2['usage']['workerAudioSecondsApprox']}s room={r2['usage']['roomSeconds']}s cleanup={r2['checks']['cleanupOk']}", flush=True)
    finally:
        signal.alarm(0)
        total_room_s = round(sum((r['usage']['roomSeconds'] or 0.0) for r in reports), 3)
        total_part_s = round(sum((r['usage']['participantSecondsUpperBound'] or 0.0) for r in reports), 3)
        total_audio_s = round(sum((r['usage']['workerAudioSecondsApprox'] or 0.0) for r in reports), 3)
        cleanup_all = len(reports) == 2 and all(r['checks']['cleanupOk'] for r in reports)
        caps_ok = (
            total_room_s <= TOTAL_ROOM_CAP_S
            and total_part_s <= TOTAL_PARTICIPANT_CAP_S
            and total_audio_s <= MAX_TOTAL_SUBMITTED_AUDIO_S
        )
        summary = {
            'status': 'accepted' if (len(reports) == 2 and all(r['status'] == 'accepted' for r in reports) and cleanup_all and caps_ok) else 'incomplete',
            'resultsDir': str(RESULTS_DIR),
            'roomsRun': len(reports),
            'cleanupAllVerified': cleanup_all,
            'capsOk': caps_ok,
            'totals': {
                'roomSeconds': total_room_s,
                'participantSecondsUpperBound': total_part_s,
                'workerAudioSecondsApprox': total_audio_s,
            },
            'caps': run_config['caps'],
            'arms': {
                r['arm']: {
                    'status': r['status'],
                    'endpointStrategy': r['endpointStrategy'],
                    'checks': r['checks'],
                    'prematureSplits': r['prematureSplits'],
                    'completedTurnsCount': r['completedTurnsCount'],
                    'startupStages': r['startupStages'],
                    'endpointingSummary': r['endpointingSummary'],
                    'usage': r['usage'],
                    'cleanup': r['cleanup'],
                }
                for r in reports
            },
        }
        summary_path = RESULTS_DIR / 'summary.json'
        summary_path.write_text(json.dumps(summary, indent=2) + '\n')
        summary_path.chmod(0o600)
        print(json.dumps(summary, indent=2), flush=True)

    return 0 if summary['status'] == 'accepted' else 1


if __name__ == '__main__':
    raise SystemExit(main())
