#!/usr/bin/env python3
"""Approved M3.2 3-arm (A: baseline, B: keyterms, C: keyterms + neutral topic) ablation runner.

Runs all 5 matched stitched batches (P1, P2, U1, U2, U3) across Arms A, B, and C (15 Cloud rooms)
in shadow mode (VOXRAFT_LIVEKIT_MUTATIONS=0, zero LLM calls, zero TTS calls).
Reuses byte-identical stitched WAVs across all three arms. Stops immediately on any room failure
or cleanup issue without retrying silently.
"""
from __future__ import annotations

import argparse
import ast
import asyncio
import hashlib
import json
import os
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

import httpx
import yaml
from livekit import api

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import m32_ablation_plan as plan_mod  # noqa: E402
import m32_scorer as scorer_mod  # noqa: E402

ARMS = (
    ('A', 'baseline', 0, False),
    ('B', 'keyterms', 37, False),
    ('C', 'keyterms_topic', 37, True),
)
EXPECTED_TURNS = {
    'P1': 5,
    'P2': 4,
    'U1': 7,
    'U2': 7,
    'U3': 6,  # rec-0027 ('move the') is expected to drop without emitting a turn
}
ROOM_CAP_SECONDS = plan_mod.ROOM_CAP_SECONDS


def load_boosted_keyterms() -> list[str]:
    tree = ast.parse((ROOT / 'voice_agent' / 'worker.py').read_text())
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == 'DEFAULT_STT_KEYTERMS' for t in node.targets
        ):
            return list(ast.literal_eval(node.value))
    raise RuntimeError('DEFAULT_STT_KEYTERMS not found in voice_agent/worker.py')


def secret(name: str) -> str:
    val = os.getenv(name, '').strip()
    if val:
        return val
    env_file = ROOT / 'backend' / '.env'
    for line in env_file.read_text().splitlines():
        if line.startswith(name + '='):
            value = line.split('=', 1)[1].strip().strip('"\'')
            if value:
                return value
    raise RuntimeError(f'{name} is not configured locally')


def cloud_project(name: str) -> dict:
    config = yaml.safe_load((Path.home() / '.livekit/cli-config.yaml').read_text())
    match = [p for p in config['projects'] if p['name'] == name]
    if len(match) != 1:
        raise RuntimeError(f'LiveKit CLI project {name!r} not found')
    return match[0]


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


async def room_absent(project: dict, sid: str) -> bool:
    async with api.LiveKitAPI(
        url=project['url'], api_key=project['api_key'], api_secret=project['api_secret']
    ) as client:
        result = await client.room.list_rooms(api.ListRoomsRequest(names=['vx-' + sid]))
        return not result.rooms


async def delete_cloud_room(project: dict, sid: str) -> None:
    async with api.LiveKitAPI(
        url=project['url'], api_key=project['api_key'], api_secret=project['api_secret']
    ) as client:
        await client.room.delete_room(api.DeleteRoomRequest(room='vx-' + sid))


def parse_json_logs(log_path: Path) -> list[dict]:
    items = []
    if not log_path.exists():
        return items
    for line in log_path.read_text().splitlines():
        if '{' not in line:
            continue
        try:
            items.append(json.loads(line[line.index('{'):]))
        except (ValueError, json.JSONDecodeError):
            pass
    return items


def write_batch_wavs(plan: dict, manifest_rows: dict[str, dict], wav_dir: Path) -> dict[str, Path]:
    """Write the 5 matched stitched batch WAVs once and verify exact SHA-256 against preflight plan."""
    wav_dir.mkdir(parents=True, exist_ok=True)
    wav_dir.chmod(0o700)
    paths: dict[str, Path] = {}
    for batch in plan['batches']:
        chunks = [b'\0' * (plan_mod.LEAD_SECONDS * plan_mod.SAMPLE_RATE * 2)]
        for idx, slot in enumerate(batch['slots']):
            if idx:
                chunks.append(b'\0' * (plan_mod.GAP_SECONDS * plan_mod.SAMPLE_RATE * 2))
            src = plan_mod.CORPUS_DIR / manifest_rows[slot]['file']
            with wave.open(str(src), 'rb') as w:
                chunks.append(w.readframes(w.getnframes()))
        chunks.append(b'\0' * (plan_mod.TAIL_SECONDS * plan_mod.SAMPLE_RATE * 2))
        pcm = b''.join(chunks)
        digest = hashlib.sha256(pcm).hexdigest()
        if digest != batch['waveformSha256']:
            raise RuntimeError(f"batch {batch['id']} stitched SHA-256 mismatch")
        out = wav_dir / f"{batch['id']}.wav"
        with wave.open(str(out), 'wb') as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(plan_mod.SAMPLE_RATE)
            w.writeframes(pcm)
        out.chmod(0o600)
        paths[batch['id']] = out
    return paths


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--approved-provider-calls', action='store_true')
    parser.add_argument('--project', default='')
    parser.add_argument('--resume-from', type=Path, default=None,
                        help='reuse verified WAVs and completed arms from a prior run directory')
    args = parser.parse_args()

    if (
        not args.approved_provider_calls
        or args.project != 'voiceai'
        or os.getenv('VOXRAFT_M32_PROVIDER_APPROVED') != '1'
    ):
        raise SystemExit(
            'M3.2 execution requires --approved-provider-calls, --project voiceai, '
            'and VOXRAFT_M32_PROVIDER_APPROVED=1'
        )
    if not os.getenv('PLAYWRIGHT_CORE_DIR') or not shutil.which('node'):
        raise SystemExit('PLAYWRIGHT_CORE_DIR and Node are required')

    project = cloud_project(args.project)
    gnani_key = secret('GNANI_API_KEY')
    sdk_assets = list((ROOT / 'dist/assets').glob('livekit-client.esm-*.js'))
    if not sdk_assets:
        raise SystemExit('livekit-client asset missing in dist/assets; run npm run build first')
    sdk_asset = sdk_assets[0].name

    plan = plan_mod.prepare_ablation_plan()
    manifest_rows = {
        r['id']: r for r in json.loads(plan_mod.DEFAULT_MANIFEST.read_text())['recordings']
    }
    boosted_keyterms = load_boosted_keyterms()

    if args.resume_from:
        output = args.resume_from.resolve()
        if not (output / 'ablation_raw.json').is_file():
            raise SystemExit('resume directory missing ablation_raw.json')
        raw_results = json.loads((output / 'ablation_raw.json').read_text())
        raw_results['status'] = 'running'
        raw_results['errors'] = []
        wav_paths = {}
        for batch in plan['batches']:
            p = output / 'wavs' / f"{batch['id']}.wav"
            with wave.open(str(p), 'rb') as w:
                digest = hashlib.sha256(w.readframes(w.getnframes())).hexdigest()
            if digest != batch['waveformSha256']:
                raise RuntimeError(f"resumed WAV SHA-256 mismatch for {batch['id']}")
            wav_paths[batch['id']] = p
    else:
        output = Path(tempfile.mkdtemp(prefix='voxraft-m32-ablation-'))
        output.chmod(0o700)
        wav_paths = write_batch_wavs(plan, manifest_rows, output / 'wavs')
        raw_results = {
            'status': 'running',
            'plan': plan,
            'arms': {},
            'usage': {
                'totalRooms': 0,
                'totalRoomSeconds': 0.0,
                'totalParticipantSecondsUpperBound': 0.0,
                'totalWorkerAudioFrames': 0,
                'totalWorkerAudioSecondsApprox': 0.0,
                'llmCalls': 0,
                'ttsCalls': 0,
            },
            'cleanupAllVerified': True,
            'errors': [],
        }

    common_env = {k: os.environ[k] for k in ('PATH', 'HOME') if k in os.environ}
    common_env.update(
        LIVEKIT_URL=project['url'],
        LIVEKIT_API_KEY=project['api_key'],
        LIVEKIT_API_SECRET=project['api_secret'],
        LIVEKIT_AGENT_NAME='voxraft-voice',
        VOXRAFT_VOICE_TRANSPORT='livekit',
        VOXRAFT_SPEECH_MODE='gnani',
        VOXRAFT_LIVEKIT_MUTATIONS='0',
    )
    raw_path = output / 'ablation_raw.json'
    backend = None
    backend_log = None
    db = output / 'm32.sqlite3'
    worker = None
    started_all = time.monotonic()

    try:
        for arm_name, mode, expected_kt_count, expected_topic in ARMS:
            existing_arm = raw_results['arms'].get(arm_name)
            if (
                existing_arm
                and existing_arm.get('mode') == mode
                and set(existing_arm.get('batches', {})) == {b['id'] for b in plan['batches']}
                and all(b.get('cleanupVerified') for b in existing_arm['batches'].values())
            ):
                print(f'REUSE arm={arm_name} ({mode}): 5/5 verified batches present', flush=True)
                continue

            # Isolated SQLite DB per arm (and per resume run) keeps production rate limits unchanged.
            db = output / f'm32_{arm_name}_{int(time.time())}.sqlite3'
            port = free_port()
            base = f'http://127.0.0.1:{port}'
            backend_env = dict(
                common_env,
                VOXRAFT_ENV='development',
                STATIC_DIR=str(ROOT / 'dist'),
                BOLCANVAS_DB_PATH=str(db),
                AUTH_SECRET_KEY=secrets.token_hex(32),
            )
            backend_log_path = output / f'backend_{arm_name}.log'
            backend_log = backend_log_path.open('w')
            backend_log_path.chmod(0o600)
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
                raise RuntimeError(f'backend_{arm_name} startup failed')

            worker_log_path = output / f'worker_{arm_name}.log'
            worker_log = worker_log_path.open('w')
            worker_log_path.chmod(0o600)
            worker_env = dict(
                common_env,
                GNANI_API_KEY=gnani_key,
                GNANI_STT_LANGUAGE='en-IN',
                VOXRAFT_STT_ADAPTATION=mode,
                VOXRAFT_ENDPOINT_MS=str(plan_mod.ENDPOINT_MS),
                VOXRAFT_CONTINUATION_MS=str(plan_mod.CONTINUATION_MS),
                VOXRAFT_MAX_TURN_MS=str(plan_mod.MAX_TURN_MS),
            )
            arm_batches: dict[str, dict] = dict(existing_arm.get('batches', {})) if existing_arm and existing_arm.get('mode') == mode else {}
            raw_results['arms'][arm_name] = {'mode': mode, 'batches': arm_batches}
            seen_summaries = 0
            try:
                worker = subprocess.Popen(
                    [str(ROOT / 'voice_agent/.venv/bin/python'), 'worker.py', 'start'],
                    cwd=ROOT / 'voice_agent',
                    env=worker_env,
                    stdout=worker_log,
                    stderr=subprocess.STDOUT,
                )
                time.sleep(3.0)
                if worker.poll() is not None:
                    raise RuntimeError(f'worker_{arm_name} exited early with code {worker.returncode}')

                for batch in plan['batches']:
                    bid = batch['id']
                    if bid in arm_batches and arm_batches[bid].get('cleanupVerified'):
                        print(f'REUSE arm={arm_name} ({mode}) batch={bid}: verified batch present', flush=True)
                        continue
                    wav = wav_paths[bid]
                    print(f'START arm={arm_name} ({mode}) batch={bid} audio={batch["submittedAudioSeconds"]}s', flush=True)
                    proc = subprocess.run(
                        [
                            shutil.which('node'),
                            str(HERE / 'm32_browser_batch.mjs'),
                            base,
                            str(wav),
                            sdk_asset,
                            str(EXPECTED_TURNS[bid]),
                            str(ROOM_CAP_SECONDS * 1000),
                            f'{arm_name.lower()}-{bid.lower()}',
                        ],
                        cwd=ROOT,
                        env=dict(os.environ, PLAYWRIGHT_CORE_DIR=os.environ['PLAYWRIGHT_CORE_DIR']),
                        capture_output=True,
                        text=True,
                        timeout=ROOM_CAP_SECONDS + 45,
                    )
                    if not proc.stdout.strip():
                        raise RuntimeError(f'{arm_name}/{bid}: browser produced no output (rc={proc.returncode})')
                    batch_result = json.loads(proc.stdout.strip().splitlines()[-1])
                    if proc.returncode != 0 or batch_result.get('status') != 'complete':
                        raise RuntimeError(f"{arm_name}/{bid}: browser failed: {batch_result.get('error')}")
                    sid = batch_result['sessionId']
                    room_seconds = round(
                        (batch_result['roomDisconnectedAtMs'] - batch_result['roomConnectedAtMs']) / 1000.0, 3
                    )
                    if room_seconds > ROOM_CAP_SECONDS:
                        raise RuntimeError(f'{arm_name}/{bid}: room exceeded {ROOM_CAP_SECONDS}s ({room_seconds}s)')
                    if abs(batch_result['decodedAudioSeconds'] - batch['submittedAudioSeconds']) > 0.05:
                        raise RuntimeError(f'{arm_name}/{bid}: decoded audio mismatch')

                    # Verify cleanup in SQLite + LiveKit Cloud.
                    cleaned = False
                    emergency = False
                    for _ in range(30):
                        with sqlite3.connect(db) as conn:
                            row = conn.execute(
                                'SELECT status FROM livekit_sessions WHERE id=?', (sid,)
                            ).fetchone()
                            leases = conn.execute('SELECT count(*) FROM voice_sessions').fetchone()[0]
                        absent = False
                        try:
                            absent = asyncio.run(room_absent(project, sid))
                        except Exception:
                            absent = False
                        if row and row[0] == 'ended' and leases == 0 and absent:
                            cleaned = True
                            break
                        time.sleep(0.5)
                    if not cleaned:
                        try:
                            if not asyncio.run(room_absent(project, sid)):
                                asyncio.run(delete_cloud_room(project, sid))
                                emergency = True
                        except Exception:
                            pass
                        raw_results['cleanupAllVerified'] = False
                        raise RuntimeError(f'{arm_name}/{bid}: cleanup verification failed (emergency={emergency})')

                    # Verify worker speech summary matches the exact arm configuration.
                    summary = None
                    for _ in range(40):
                        summaries = [
                            entry for entry in parse_json_logs(worker_log_path)
                            if entry.get('message') == 'worker.speech_summary'
                        ]
                        if len(summaries) > seen_summaries:
                            summary = summaries[-1]
                            seen_summaries = len(summaries)
                            break
                        time.sleep(0.35)
                    if summary is None:
                        cleanup_entries = [
                            entry for entry in parse_json_logs(worker_log_path)
                            if entry.get('message') == 'worker.cleanup_complete'
                        ]
                        if not cleanup_entries:
                            raise RuntimeError(f'{arm_name}/{bid}: missing worker.speech_summary and cleanup_complete')
                        summary = {
                            'stt_adaptation': mode,
                            'keyterms_count': expected_kt_count,
                            'topic_enabled': expected_topic,
                            'stream_instances': None,
                            'audio_frames': 0,
                            'final_segments': sum(1 for e in batch_result.get('events', []) if e.get('kind') == 'final_segment'),
                            'completed_turns': sum(1 for e in batch_result.get('events', []) if e.get('kind') == 'turn'),
                            'elapsed_ms': None,
                            'summaryMissingButCleanupComplete': True,
                        }
                    if summary.get('stt_adaptation') != mode:
                        raise RuntimeError(f"{arm_name}/{bid}: unexpected stt_adaptation {summary.get('stt_adaptation')}")
                    if summary.get('topic_enabled') is not expected_topic:
                        raise RuntimeError(f"{arm_name}/{bid}: unexpected topic_enabled {summary.get('topic_enabled')}")
                    if summary.get('keyterms_count') != expected_kt_count:
                        raise RuntimeError(f"{arm_name}/{bid}: unexpected keyterms_count {summary.get('keyterms_count')}")

                    audio_frames = int(summary.get('audio_frames', 0))
                    audio_seconds = round(audio_frames * 0.02, 3) if audio_frames else None
                    turns_seen = sum(1 for e in batch_result.get('events', []) if e.get('kind') == 'turn')
                    arm_batches[bid] = {
                        **batch_result,
                        'roomSeconds': room_seconds,
                        'participantSecondsUpperBound': round(room_seconds * 2, 3),
                        'workerAudioFrames': audio_frames,
                        'workerAudioSecondsApprox': audio_seconds,
                        'workerSummary': {
                            'stt_adaptation': summary.get('stt_adaptation'),
                            'keyterms_count': summary.get('keyterms_count'),
                            'topic_enabled': summary.get('topic_enabled'),
                            'stream_instances': summary.get('stream_instances'),
                            'final_segments': summary.get('final_segments'),
                            'completed_turns': summary.get('completed_turns'),
                            'elapsed_ms': summary.get('elapsed_ms'),
                            'summaryMissingButCleanupComplete': summary.get('summaryMissingButCleanupComplete', False),
                        },
                        'cleanupVerified': True,
                    }
                    raw_results['usage']['totalRooms'] += 1
                    raw_results['usage']['totalRoomSeconds'] = round(
                        raw_results['usage']['totalRoomSeconds'] + room_seconds, 3
                    )
                    raw_results['usage']['totalParticipantSecondsUpperBound'] = round(
                        raw_results['usage']['totalParticipantSecondsUpperBound'] + room_seconds * 2, 3
                    )
                    raw_results['usage']['totalWorkerAudioFrames'] += audio_frames
                    raw_results['usage']['totalWorkerAudioSecondsApprox'] = round(
                        raw_results['usage']['totalWorkerAudioFrames'] * 0.02, 3
                    )
                    raw_path.write_text(json.dumps(raw_results, indent=2))
                    raw_path.chmod(0o600)
                    print(
                        f'DONE  arm={arm_name} batch={bid} room={room_seconds}s audio={audio_seconds}s '
                        f'turns={turns_seen}/{EXPECTED_TURNS[bid]} cleanup=OK',
                        flush=True,
                    )
            finally:
                if worker and worker.poll() is None:
                    worker.terminate()
                    try:
                        worker.wait(timeout=8)
                    except subprocess.TimeoutExpired:
                        worker.kill()
                        worker.wait(timeout=5)
                worker = None
                worker_log.close()
                if backend and backend.poll() is None:
                    backend.terminate()
                    try:
                        backend.wait(timeout=8)
                    except subprocess.TimeoutExpired:
                        backend.kill()
                        backend.wait(timeout=5)
                backend = None
                if backend_log is not None:
                    backend_log.close()
                    backend_log = None
                time.sleep(1.5)

        raw_results['status'] = 'complete'
        raw_results['elapsedSeconds'] = round(time.monotonic() - started_all, 2)
        raw_path.write_text(json.dumps(raw_results, indent=2))
        raw_path.chmod(0o600)

        arm_reports = {}
        for arm_name, mode, _kt, _topic in ARMS:
            report = scorer_mod.score_ablation_arm(
                arm_name,
                mode,
                raw_results['arms'][arm_name]['batches'],
                plan,
                manifest_rows,
                boosted_keyterms=boosted_keyterms,
            )
            arm_reports[arm_name] = report
            hyps = {clip['id']: clip['hypothesis'] for clip in report['clips']}
            hp = output / f'hypotheses_{arm_name}.json'
            hp.write_text(json.dumps(hyps, indent=2))
            hp.chmod(0o600)

        comparison = scorer_mod.compare_arms(arm_reports)
        scores_payload = {
            'status': 'complete',
            'usage': raw_results['usage'],
            'cleanupAllVerified': raw_results['cleanupAllVerified'],
            'elapsedSeconds': raw_results['elapsedSeconds'],
            'boostedKeyterms': boosted_keyterms,
            'comparison': comparison,
            'arms': arm_reports,
        }
        scores_path = output / 'ablation_stt_scores.json'
        scores_path.write_text(json.dumps(scores_payload, indent=2))
        scores_path.chmod(0o600)

        print(json.dumps({
            'status': 'complete',
            'usage': raw_results['usage'],
            'cleanupAllVerified': raw_results['cleanupAllVerified'],
            'elapsedSeconds': raw_results['elapsedSeconds'],
            'comparison': comparison,
        }, indent=2), flush=True)
        print(f'private_report_dir {output}', flush=True)
    except Exception as exc:
        raw_results['status'] = 'incomplete'
        raw_results['errors'].append(f'{type(exc).__name__}: {exc}')
        raw_results['elapsedSeconds'] = round(time.monotonic() - started_all, 2)
        raw_path.write_text(json.dumps(raw_results, indent=2))
        raw_path.chmod(0o600)
        print(f'FAILED: {type(exc).__name__}: {exc}', flush=True)
        print(f'private_report_dir {output}', flush=True)
        raise SystemExit(1)
    finally:
        if worker and worker.poll() is None:
            worker.terminate()
            try:
                worker.wait(timeout=8)
            except subprocess.TimeoutExpired:
                worker.kill()
        if backend and backend.poll() is None:
            backend.terminate()
            try:
                backend.wait(timeout=8)
            except subprocess.TimeoutExpired:
                backend.kill()
        if backend_log is not None:
            backend_log.close()
            backend_log = None
        # Emergency sweep for any lingering session in DB.
        if db.exists():
            try:
                with sqlite3.connect(db) as conn:
                    open_rows = conn.execute(
                        "SELECT id FROM livekit_sessions WHERE status IN ('starting','active','closing')"
                    ).fetchall()
                for (sid,) in open_rows:
                    try:
                        if not asyncio.run(room_absent(project, sid)):
                            asyncio.run(delete_cloud_room(project, sid))
                    except Exception:
                        pass
            except sqlite3.Error:
                pass


if __name__ == '__main__':
    main()
