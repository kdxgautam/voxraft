#!/usr/bin/env python3
"""M5.3 & M5.4 speech generalization and repeated alternated endpointing harness.

- M5.3: Strictly separates `frozen_corpus`, `annotations_v1_1`, `challenge_set`, and `multi_speaker`
  partitions when computing WER, entity recall, unseen-entity accuracy, custom-name preservation,
  vocabulary over-bias, premature/merged turns, and intended command correctness.
- M5.4: Builds counterbalanced ABBA/BAAB schedules comparing `fixed` vs `adaptive` endpointing
  (reducing time-dependent provider bias) and aggregates `speechEnd→final`, `final→turn`,
  `turn→receipt`, `speechEnd→canvasPaint`, premature completion rate, and incorrect merging rate.

External Cloud execution is strictly gated behind `VOXRAFT_M5_CLOUD_APPROVED=1`.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import re
import secrets
import select
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
CHALLENGE_PLAN = HERE / 'm32_challenge_plan.json'
RESULTS_DIR = ROOT / 'evals' / 'results' / 'm5-benchmarks'
CONFIG_PATH = Path.home() / '.livekit' / 'cli-config.yaml'

if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
if str(ROOT / 'evals' / 'tracking') not in sys.path:
    sys.path.insert(0, str(ROOT / 'evals' / 'tracking'))

# Reconciled Proposal B hard caps for 1 ABBA block (4 rooms) and 2 ABBA blocks (8 rooms).
# Exact 2x / 4x scaling of M4's approved 2-room caps (75 s/room, 150 s total, 300 part-s, 60 s audio).
PER_ROOM_CAP_S = 75.0
PER_ROOM_ORCH_CAP_S = 70.0
CAP_TOTAL_ROOM_S_PER_BLOCK = 300.0
CAP_TOTAL_PARTICIPANT_S_PER_BLOCK = 600.0
CAP_TOTAL_AUDIO_S_PER_BLOCK = 120.0
HISTORICAL_TABLE_ROOM_TARGET_S_PER_BLOCK = 150.0


def _norm_tokens(text: str) -> list[str]:
    cleaned = re.sub(r'[^a-z0-9\s]', ' ', text.lower())
    cleaned = re.sub(r'\bfront\s+end\b', 'frontend', cleaned)
    return cleaned.split()


def word_errors(reference: str, hypothesis: str) -> tuple[int, int]:
    ref = _norm_tokens(reference)
    hyp = _norm_tokens(hypothesis)
    dp = [[0] * (len(hyp) + 1) for _ in range(len(ref) + 1)]
    for i in range(len(ref) + 1):
        dp[i][0] = i
    for j in range(len(hyp) + 1):
        dp[0][j] = j
    for i in range(1, len(ref) + 1):
        for j in range(1, len(hyp) + 1):
            cost = 0 if ref[i - 1] == hyp[j - 1] else 1
            dp[i][j] = min(dp[i - 1][j] + 1, dp[i][j - 1] + 1, dp[i - 1][j - 1] + cost)
    return dp[len(ref)][len(hyp)], len(ref)


def _pct(values: list[float], frac: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    idx = max(0, min(len(s) - 1, math.ceil(frac * len(s)) - 1))
    return round(s[idx], 1)


def score_speech_partitions(records: list[dict[str, Any]], boosted_keyterms: set[str] | None = None) -> dict[str, Any]:
    """Score speech results strictly separated by partition (`frozen_corpus`, `annotations_v1_1`, `challenge_set`, `multi_speaker`)."""
    boosted = {t.lower() for t in (boosted_keyterms or ())}
    buckets: dict[str, list[dict[str, Any]]] = {}
    for rec in records:
        part = rec.get('partition', 'frozen_corpus')
        buckets.setdefault(part, []).append(rec)

    out: dict[str, Any] = {}
    for part, items in sorted(buckets.items()):
        total_err = 0
        total_ref_words = 0
        ent_total = 0
        ent_hit = 0
        unseen_ent_total = 0
        unseen_ent_hit = 0
        custom_total = 0
        custom_ok = 0
        over_bias = 0
        premature = 0
        merged = 0
        intended_ok = 0
        for item in items:
            ref = item['reference']
            hyp = item['hypothesis']
            err, nref = word_errors(ref, hyp)
            total_err += err
            total_ref_words += nref
            hyp_norm = ' '.join(_norm_tokens(hyp))
            ref_norm = ' '.join(_norm_tokens(ref))
            for ent in item.get('entities', []):
                e_norm = ' '.join(_norm_tokens(ent))
                ent_total += 1
                hit = e_norm in hyp_norm
                ent_hit += int(hit)
                if item.get('unseenEntity'):
                    unseen_ent_total += 1
                    unseen_ent_hit += int(hit)
            if item.get('customName'):
                custom_total += 1
                c_norm = ' '.join(_norm_tokens(item['customName']))
                if c_norm in hyp_norm:
                    custom_ok += 1
            for term in boosted:
                t_norm = ' '.join(_norm_tokens(term))
                if t_norm and t_norm in hyp_norm and t_norm not in ref_norm:
                    over_bias += 1
            premature += int(item.get('prematureTurn', False))
            merged += int(item.get('mergedTurn', False))
            intended_ok += int(item.get('intendedCorrect', False))
        n = len(items)
        out[part] = {
            'clips': n,
            'wordErrors': total_err,
            'referenceWords': total_ref_words,
            'wer': round(total_err / total_ref_words, 4) if total_ref_words else None,
            'entityHits': ent_hit,
            'entityTotal': ent_total,
            'entityRecall': round(ent_hit / ent_total, 4) if ent_total else None,
            'unseenEntityHits': unseen_ent_hit,
            'unseenEntityTotal': unseen_ent_total,
            'unseenEntityAccuracy': round(unseen_ent_hit / unseen_ent_total, 4) if unseen_ent_total else None,
            'customNameOk': custom_ok,
            'customNameTotal': custom_total,
            'vocabOverBiasCount': over_bias,
            'prematureTurns': premature,
            'mergedTurns': merged,
            'intendedCorrect': intended_ok,
            'intendedCorrectRate': round(intended_ok / n, 4) if n else None,
        }
    return out


def build_abba_schedule(repetitions: int = 2) -> list[dict[str, Any]]:
    """Return counterbalanced ABBA/BAAB trial order comparing `fixed` and `adaptive`."""
    if repetitions < 1:
        raise ValueError('repetitions must be >= 1')
    pattern = ['fixed', 'adaptive', 'adaptive', 'fixed']
    trials: list[dict[str, Any]] = []
    for rep in range(repetitions):
        seq = pattern if rep % 2 == 0 else ['adaptive', 'fixed', 'fixed', 'adaptive']
        for idx, strategy in enumerate(seq):
            trials.append({
                'trialIndex': len(trials) + 1,
                'repetition': rep + 1,
                'slotInBlock': idx + 1,
                'endpointStrategy': strategy,
            })
    return trials


def aggregate_endpointing_trials(trials: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate repeated matched endpointing metrics including `speechEndToCanvasPaintMs`."""
    by_arm: dict[str, list[dict[str, Any]]] = {}
    for t in trials:
        by_arm.setdefault(t['endpointStrategy'], []).append(t)

    summary: dict[str, Any] = {}
    for arm, items in sorted(by_arm.items()):
        stage_keys = (
            'speechEndToFinalMs',
            'finalToTurnMs',
            'turnToReceiptMs',
            'speechEndToCanvasPaintMs',
        )
        stages = {}
        for key in stage_keys:
            vals = [float(x[key]) for x in items if x.get(key) is not None]
            stages[key] = {
                'n': len(vals),
                'p50Ms': _pct(vals, 0.50),
                'p95Ms': _pct(vals, 0.95),
            }
        n = len(items)
        prem = sum(int(bool(x.get('prematureCompletion'))) for x in items)
        merged = sum(int(bool(x.get('incorrectMerge'))) for x in items)
        summary[arm] = {
            'trials': n,
            'stages': stages,
            'prematureCompletionRate': round(prem / n, 4) if n else None,
            'incorrectMergeRate': round(merged / n, 4) if n else None,
        }
    return summary


def _extract_turn_paint_samples(room_report: dict[str, Any], playback_start_ms: float | None, windows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    import m4_cloud_verify as m4  # noqa: E402
    samples: list[dict[str, Any]] = []
    pairs = room_report.get('rawMatchedPairs') or []
    segments = room_report.get('rawMatchedSegments') or []
    if playback_start_ms is None or not pairs:
        return samples
    turns_only = [p['turn'] for p in pairs]
    seg_buckets, _ = m4._assign_to_windows(segments, windows, playback_start_ms)
    turn_buckets, _ = m4._assign_to_windows(turns_only, windows, playback_start_ms)
    receipt_by_turn = {p['turn'].get('turnId'): p.get('receipt') for p in pairs}
    for idx, win in enumerate(windows):
        w_segs = seg_buckets[idx]
        w_turns = turn_buckets[idx]
        speech_end_abs = playback_start_ms + win['speechEndS'] * 1000.0
        first_turn = w_turns[0] if w_turns else None
        last_seg = w_segs[-1] if w_segs else None
        receipt = receipt_by_turn.get(first_turn.get('turnId')) if first_turn else None
        paint_at = receipt.get('paintAtMs') if receipt else None
        samples.append({
            'endpointStrategy': room_report['endpointStrategy'],
            'roomIndex': room_report.get('roomIndex'),
            'windowId': win['id'],
            'turnCount': len(w_turns),
            'speechEndToFinalMs': round(last_seg['atMs'] - speech_end_abs, 1) if last_seg else None,
            'finalToTurnMs': round(first_turn['atMs'] - last_seg['atMs'], 1) if (first_turn and last_seg) else None,
            'turnToReceiptMs': round(receipt['atMs'] - first_turn['atMs'], 1) if (first_turn and receipt and receipt.get('atMs') is not None) else None,
            'receiptToCanvasPaintMs': round(paint_at - receipt['atMs'], 1) if (paint_at is not None and receipt and receipt.get('atMs') is not None) else None,
            'speechEndToCanvasPaintMs': round(paint_at - speech_end_abs, 1) if paint_at is not None else None,
            'prematureCompletion': len(w_turns) > 1,
            'incorrectMerge': len(w_turns) == 0,
        })
    return samples


def _run_endpointing_room(
    *,
    slot: dict[str, Any],
    project: dict[str, Any],
    gnani_key: str,
    paired_wav: Path,
    audio_meta: dict[str, Any],
    run_dir: Path,
    playwright_dir: str,
    network_env: dict[str, str],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    import m4_cloud_verify as m4  # noqa: E402
    idx = slot['trialIndex']
    strategy = slot['endpointStrategy']
    arm = f'r{idx}-{strategy}'
    db = run_dir / f'{arm}.sqlite3'
    if db.exists():
        db.unlink()
    port = m4._free_port()
    base = f'http://127.0.0.1:{port}'
    auth_secret = secrets.token_hex(32)
    scrub = [project['api_key'], project['api_secret'], gnani_key, auth_secret]

    common = {k: os.environ[k] for k in ('PATH', 'HOME') if k in os.environ}
    common.update(m4.SHARED_RECOGNITION_CONFIG)
    common.update(network_env)
    common.update(
        LIVEKIT_URL=project['url'],
        LIVEKIT_API_KEY=project['api_key'],
        LIVEKIT_API_SECRET=project['api_secret'],
        LIVEKIT_AGENT_NAME='voxraft-voice',
        VOXRAFT_ENDPOINT_STRATEGY=strategy,
    )
    backend_env = dict(
        common,
        VOXRAFT_ENV='development',
        STATIC_DIR=str(ROOT / 'dist'),
        BOLCANVAS_DB_PATH=str(db),
        AUTH_SECRET_KEY=auth_secret,
    )
    worker_env = dict(common, GNANI_API_KEY=gnani_key)

    b_log_path = run_dir / f'backend_{arm}.log'
    w_log_path = run_dir / f'worker_{arm}.log'
    err_log_path = run_dir / f'browser_{arm}.stderr.log'
    b_log = b_log_path.open('w')
    w_log = w_log_path.open('w')
    err_log = err_log_path.open('w')
    for p in (b_log_path, w_log_path, err_log_path):
        p.chmod(0o600)

    backend = worker = browser = None
    browser_events: list[dict[str, Any]] = []
    sid = None
    ticket_seen_at = None
    hard_cap_fired = False
    started = time.monotonic()
    emergency = False

    try:
        backend = subprocess.Popen(
            [str(ROOT / 'backend/.venv/bin/uvicorn'), 'main:app', '--host', '127.0.0.1', '--port', str(port)],
            cwd=ROOT / 'backend',
            env=backend_env,
            stdout=b_log,
            stderr=subprocess.STDOUT,
        )
        import httpx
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
            stdout=w_log,
            stderr=subprocess.STDOUT,
        )
        time.sleep(2.5)

        browser = subprocess.Popen(
            [shutil.which('node'), str(HERE / 'm4_cloud_verify.mjs'), base, str(paired_wav), arm, str(int(PER_ROOM_ORCH_CAP_S * 1000))],
            cwd=ROOT,
            env=dict(os.environ, PLAYWRIGHT_CORE_DIR=playwright_dir),
            stdout=subprocess.PIPE,
            stderr=err_log,
            text=True,
            bufsize=1,
        )
        while True:
            row, count = m4._db_session(db)
            if count > 1:
                raise RuntimeError(f'{arm}: more than one session provisioned')
            if row and ticket_seen_at is None:
                sid = row['id']
                ticket_seen_at = time.monotonic()
            if ticket_seen_at and time.monotonic() - ticket_seen_at > PER_ROOM_ORCH_CAP_S:
                hard_cap_fired = True
                raise TimeoutError(f'{arm}: per-room orchestration cap reached')
            if browser.poll() is not None:
                rem = browser.stdout.read()
                for line in rem.splitlines():
                    try:
                        browser_events.append(json.loads(line))
                    except json.JSONDecodeError:
                        pass
                break
            rdy, _, _ = select.select([browser.stdout], [], [], 0.25)
            if rdy:
                line = browser.stdout.readline()
                if line:
                    try:
                        ev = json.loads(line)
                        browser_events.append(ev)
                        if ev.get('event') == 'ready':
                            print(f'[{arm}] worker ready; playing paired audio', flush=True)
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
        # Wait naturally for M5.2 cleanup without emergency deletion.
        row, count = m4._db_session(db)
        if row:
            sid = row['id']
            grace_end = time.monotonic() + 20.0
            while row and row.get('status') not in ('ended', 'failed') and time.monotonic() < grace_end:
                time.sleep(0.25)
                row, count = m4._db_session(db)
        cloud_after = asyncio.run(m4._cloud_room_exists(project, sid)) if sid else None
        if cloud_after is True and sid:
            try:
                asyncio.run(m4._delete_cloud_room(project, sid))
                emergency = True
                cloud_after = asyncio.run(m4._cloud_room_exists(project, sid))
            except Exception:
                pass
        for proc in (worker, backend):
            if proc and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
        b_log.close()
        w_log.close()
        err_log.close()
        for p in (b_log_path, w_log_path, err_log_path):
            if p.exists():
                p.write_text(m4.sanitize_text(p.read_text(errors='replace'), scrub))
                p.chmod(0o600)
        row, count = m4._db_session(db)
        leases = m4._lease_count(db)
        if db.exists():
            db.unlink()

    b_logs = m4.parse_json_logs(b_log_path)
    w_logs = m4.parse_json_logs(w_log_path)
    result = browser_events[-1] if browser_events else {}
    report = m4.score_m4_arm(
        arm=arm,
        strategy=strategy,
        browser_result=result,
        backend_logs=b_logs,
        worker_logs=w_logs,
        audio_meta=audio_meta,
        session_row=row,
        session_count=count,
        leases=leases,
        cloud_after=cloud_after,
        emergency_cleanup=emergency,
        hard_cap_fired=hard_cap_fired,
        wall_elapsed_s=time.monotonic() - started,
    )
    report['roomIndex'] = idx
    playback_start = (result.get('playback') or {}).get('playbackStartMs')
    turn_samples = _extract_turn_paint_samples(report, playback_start, audio_meta['windows'])
    return report, turn_samples


def run_endpointing_abba(*, repetitions: int = 1, project_name: str = 'voiceai', log_mlflow: bool = False, network_mode: str = 'default') -> dict[str, Any]:
    if os.getenv('VOXRAFT_M5_CLOUD_APPROVED') != '1':
        raise PermissionError('M5.4 live Cloud execution requires VOXRAFT_M5_CLOUD_APPROVED=1')
    import yaml
    import m4_cloud_verify as m4  # noqa: E402

    playwright_dir = os.getenv('PLAYWRIGHT_CORE_DIR') or str(Path.home() / '.npm/_npx/31e32ef8478fbf80')
    if not Path(playwright_dir).exists() or not shutil.which('node'):
        raise RuntimeError('PLAYWRIGHT_CORE_DIR and Node are required')
    cfg = yaml.safe_load(CONFIG_PATH.read_text())
    project = next((p for p in cfg['projects'] if p['name'] == project_name), None)
    if not project:
        raise RuntimeError(f'{project_name} not found in ~/.livekit/cli-config.yaml')
    gnani_key = m4._secret('GNANI_API_KEY')
    audio_meta = m4.build_paired_audio()
    paired_wav = Path(audio_meta['pairedWav']['path'])

    # Fixed identical network settings across all rooms in the ABBA block.
    network_env = {
        'VOXRAFT_LIVEKIT_POOL_HTTP': '1',
        'VOXRAFT_LIVEKIT_FORCE_IPV4': '1' if network_mode == 'optimized' else '0',
        'VOXRAFT_WORKER_SINGLE_PEER_CONNECTION': 'false' if network_mode == 'optimized' else 'auto',
    }
    max_total_room_s = CAP_TOTAL_ROOM_S_PER_BLOCK * repetitions
    max_total_part_s = CAP_TOTAL_PARTICIPANT_S_PER_BLOCK * repetitions
    max_total_audio_s = CAP_TOTAL_AUDIO_S_PER_BLOCK * repetitions
    schedule = build_abba_schedule(repetitions)

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    RESULTS_DIR.chmod(0o700)
    run_dir = RESULTS_DIR / 'proposal-b-logs'
    run_dir.mkdir(parents=True, exist_ok=True)
    run_dir.chmod(0o700)

    rooms: list[dict[str, Any]] = []
    all_turn_samples: list[dict[str, Any]] = []
    total_audio_s = 0.0
    total_room_s = 0.0

    def overdue(_sig, _frame):
        raise TimeoutError('Proposal B overall wall cap exceeded')

    signal.signal(signal.SIGALRM, overdue)
    signal.alarm(int(max_total_room_s + 160 * repetitions))
    try:
        for slot in schedule:
            projected_audio = total_audio_s + audio_meta['durationPerRoomSeconds'] + 3.0
            if projected_audio > max_total_audio_s:
                raise RuntimeError(f'Projected audio {projected_audio:.1f}s exceeds reconciled cap {max_total_audio_s:.1f}s')
            room_report, samples = _run_endpointing_room(
                slot=slot,
                project=project,
                gnani_key=gnani_key,
                paired_wav=paired_wav,
                audio_meta=audio_meta,
                run_dir=run_dir,
                playwright_dir=playwright_dir,
                network_env=network_env,
            )
            rooms.append(room_report)
            all_turn_samples.extend(samples)
            room_s = float(room_report['usage']['roomSeconds'] or 0.0)
            audio_s = float(room_report['usage']['workerAudioSecondsApprox'] or audio_meta['durationPerRoomSeconds'])
            total_room_s = round(total_room_s + room_s, 3)
            total_audio_s = round(total_audio_s + audio_s, 3)
            clean = room_report['cleanup']
            print(
                f"[r{slot['trialIndex']}-{slot['endpointStrategy']}] status={room_report['status']} "
                f"turns={room_report['completedTurnsCount']} splits={room_report['prematureSplits']} "
                f"room={room_s}s audio={audio_s}s cleanup={clean['sessionStatus']}/leases={clean['leases']}/"
                f"cloud={clean['cloudRoomAfter']}/emergency={clean['emergencyCloudCleanup']}",
                flush=True,
            )
            if clean['emergencyCloudCleanup'] or clean['cloudRoomAfter'] is not False or clean['sessionStatus'] != 'ended' or clean['leases'] != 0:
                raise RuntimeError(f"r{slot['trialIndex']}: strict cleanup gate failed")
            if total_room_s > max_total_room_s or total_audio_s > max_total_audio_s:
                raise RuntimeError(f'Reconciled cap breached: room={total_room_s}s audio={total_audio_s}s')
    finally:
        signal.alarm(0)

    agg = aggregate_endpointing_trials(all_turn_samples)
    # Also compute receiptToCanvasPaintMs per arm separately.
    paint_overhead: dict[str, dict[str, Any]] = {}
    for arm in sorted({s['endpointStrategy'] for s in all_turn_samples}):
        vals = [float(s['receiptToCanvasPaintMs']) for s in all_turn_samples if s['endpointStrategy'] == arm and s.get('receiptToCanvasPaintMs') is not None]
        paint_overhead[arm] = {'n': len(vals), 'p50Ms': _pct(vals, 0.50), 'p95Ms': _pct(vals, 0.95)}

    summary = {
        'repetitions': repetitions,
        'roomsRun': len(rooms),
        'schedule': [s['endpointStrategy'] for s in schedule],
        'networkMode': network_mode,
        'pairedWavSha256': audio_meta['pairedWav']['sha256'],
        'totals': {
            'roomSeconds': total_room_s,
            'participantSecondsUpperBound': round(total_room_s * 2, 3),
            'workerAudioSecondsApprox': total_audio_s,
        },
        'reconciledCaps': {
            'perRoomSeconds': PER_ROOM_CAP_S,
            'totalRoomSeconds': max_total_room_s,
            'totalParticipantSecondsUpperBound': max_total_part_s,
            'totalSubmittedAudioSeconds': max_total_audio_s,
            'historicalTableRoomTargetSeconds': HISTORICAL_TABLE_ROOM_TARGET_S_PER_BLOCK * repetitions,
            'withinHistoricalTableRoomTarget': total_room_s <= HISTORICAL_TABLE_ROOM_TARGET_S_PER_BLOCK * repetitions,
            'llmCalls': 0,
            'ttsCalls': 0,
        },
        'capsOk': (
            total_room_s <= max_total_room_s
            and total_room_s * 2 <= max_total_part_s
            and total_audio_s <= max_total_audio_s
        ),
        'cleanupAllWithoutEmergencyPassed': all(
            r['cleanup']['sessionStatus'] == 'ended'
            and r['cleanup']['leases'] == 0
            and r['cleanup']['cloudRoomAfter'] is False
            and r['cleanup']['emergencyCloudCleanup'] is False
            for r in rooms
        ),
        'allIntendedActionsOk': all(
            r['checks']['turn1CorrectionApplied']
            and r['checks']['turn2ClarificationRequired']
            and r['checks']['turn3VoiceClarificationZeroPlanner']
            and r['checks']['turn4ConsecutiveEdgeApplied']
            for r in rooms
        ),
        'endpointing': agg,
        'receiptToCanvasPaintMs': paint_overhead,
    }
    report = {
        'summary': summary,
        'rooms': [
            {k: v for k, v in r.items() if k not in ('rawMatchedSegments', 'rawMatchedPairs')}
            for r in rooms
        ],
        'turnSamples': all_turn_samples,
    }
    out_file = RESULTS_DIR / f'proposal-b-endpointing-abba-{len(rooms)}r.json'
    out_file.write_text(json.dumps(report, indent=2) + '\n')
    out_file.chmod(0o600)

    if log_mlflow:
        import mlflow_tracker  # noqa: E402
        tracker = mlflow_tracker.LocalMlflowTracker()
        fx = (agg.get('fixed') or {}).get('stages') or {}
        ad = (agg.get('adaptive') or {}).get('stages') or {}
        tracker.log_run(
            run_name=f'm5-proposal-b-endpointing-abba-{len(rooms)}r',
            params={
                'schedule': ','.join(summary['schedule']),
                'network_mode': network_mode,
                'paired_wav_sha256': audio_meta['pairedWav']['sha256'],
                'stt_adaptation': 'keyterms_topic',
                'llm_calls': 0,
                'tts_calls': 0,
            },
            metrics={
                'rooms': len(rooms),
                'total_room_seconds': total_room_s,
                'total_audio_seconds': total_audio_s,
                'caps_ok': int(summary['capsOk']),
                'cleanup_all_no_emergency': int(summary['cleanupAllWithoutEmergencyPassed']),
                'all_intended_actions_ok': int(summary['allIntendedActionsOk']),
                'fixed_final_to_turn_p50_ms': (fx.get('finalToTurnMs') or {}).get('p50Ms') or 0.0,
                'adaptive_final_to_turn_p50_ms': (ad.get('finalToTurnMs') or {}).get('p50Ms') or 0.0,
                'fixed_speech_end_to_paint_p50_ms': (fx.get('speechEndToCanvasPaintMs') or {}).get('p50Ms') or 0.0,
                'adaptive_speech_end_to_paint_p50_ms': (ad.get('speechEndToCanvasPaintMs') or {}).get('p50Ms') or 0.0,
                'fixed_premature_rate': (agg.get('fixed') or {}).get('prematureCompletionRate') or 0.0,
                'adaptive_premature_rate': (agg.get('adaptive') or {}).get('prematureCompletionRate') or 0.0,
                'fixed_merge_rate': (agg.get('fixed') or {}).get('incorrectMergeRate') or 0.0,
                'adaptive_merge_rate': (agg.get('adaptive') or {}).get('incorrectMergeRate') or 0.0,
            },
            tags={'milestone': 'M5.4', 'evidence_class': 'REAL_CLOUD_PAIRED_ABBA'},
            artifacts={out_file.name: summary},
        )
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description='M5.3/M5.4 speech & endpointing harness')
    parser.add_argument('--plan-only', action='store_true', help='Print challenge plan and ABBA schedule offline')
    parser.add_argument('--run-endpointing-abba', action='store_true', help='Run approved M5.4 ABBA endpointing Cloud evaluation')
    parser.add_argument('--repetitions', type=int, default=1, help='Number of ABBA blocks (4 trials/block)')
    parser.add_argument('--project', default='voiceai', help='LiveKit CLI project name')
    parser.add_argument('--network-mode', choices=('default', 'optimized'), default='default')
    parser.add_argument('--mlflow', action='store_true', help='Log sanitized summary to local MLflow')
    args = parser.parse_args()

    plan = json.loads(CHALLENGE_PLAN.read_text())
    schedule = build_abba_schedule(args.repetitions)
    if args.plan_only:
        print(json.dumps({
            'challengePrompts': len(plan['prompts']),
            'estimatedChallengeRawSpeechSeconds': plan['estimatedRawSpeechSeconds'],
            'abbaSchedule': schedule,
            'reconciledCaps': {
                'perRoomSeconds': PER_ROOM_CAP_S,
                'totalRoomSeconds': CAP_TOTAL_ROOM_S_PER_BLOCK * args.repetitions,
                'totalParticipantSecondsUpperBound': CAP_TOTAL_PARTICIPANT_S_PER_BLOCK * args.repetitions,
                'totalSubmittedAudioSeconds': CAP_TOTAL_AUDIO_S_PER_BLOCK * args.repetitions,
            },
            'cloudExecutionAllowed': os.getenv('VOXRAFT_M5_CLOUD_APPROVED') == '1',
        }, indent=2))
        return 0

    if os.getenv('VOXRAFT_M5_CLOUD_APPROVED') != '1':
        raise SystemExit('M5.3/M5.4 live Cloud execution requires VOXRAFT_M5_CLOUD_APPROVED=1')
    if args.run_endpointing_abba:
        report = run_endpointing_abba(
            repetitions=args.repetitions,
            project_name=args.project,
            log_mlflow=args.mlflow,
            network_mode=args.network_mode,
        )
        print(json.dumps(report['summary'], indent=2))
        return 0 if report['summary']['cleanupAllWithoutEmergencyPassed'] and report['summary']['capsOk'] else 1
    raise SystemExit('Challenge-set execution requires consented WAV recordings and explicit approval.')


if __name__ == '__main__':
    raise SystemExit(main())
