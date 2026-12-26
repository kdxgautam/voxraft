#!/usr/bin/env python3
"""M5.1 / M5.2 bounded matched Cloud startup & cleanup verification (approval-gated).

Compares baseline (`POOL_HTTP=0`, `FORCE_IPV4=0`, `SINGLE_PC=auto`) against M5 optimized
(`POOL_HTTP=1`, `FORCE_IPV4=1`, `SINGLE_PC=false`) in 4 short alternated `connection`-mode
rooms (`ABBA`: 0 s Gnani audio, 0 LLM, 0 TTS, <= 30 s/room, <= 120 s total room time).

In the `optimized` block (rooms 2 & 3), room 3 reuses the warm backend process from room 2
so pooled `aiohttp.ClientSession` reuse is measured directly on `roomProvisionMs`, while the
worker restarts fresh per room (`VOXRAFT_WORKER_IDLE_PROCESSES=0`) to compare signaling fairly.

Enforces strict cleanup verification WITHOUT emergency manual deletion:
each room must finish with `emergencyCloudCleanup == False`, `sessionStatus == 'ended'`,
`leases == 0`, and `cloudRoomAfter == False`.

Requires `VOXRAFT_M5_CLOUD_APPROVED=1`.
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
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import yaml
from livekit import api

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
RESULTS_DIR = ROOT / 'evals' / 'results' / 'm5-benchmarks'
CONFIG_PATH = Path.home() / '.livekit' / 'cli-config.yaml'

if str(ROOT / 'evals' / 'tracking') not in sys.path:
    sys.path.insert(0, str(ROOT / 'evals' / 'tracking'))

MAX_ROOMS = 4
MAX_ROOM_SECONDS = 30.0
MAX_TOTAL_ROOM_SECONDS = 120.0
MAX_PARTICIPANT_SECONDS = 240.0
OVERALL_WALL_CAP_S = 260

ARMS = {
    'baseline': {
        'VOXRAFT_LIVEKIT_POOL_HTTP': '0',
        'VOXRAFT_LIVEKIT_FORCE_IPV4': '0',
        'VOXRAFT_WORKER_SINGLE_PEER_CONNECTION': 'auto',
    },
    'optimized': {
        'VOXRAFT_LIVEKIT_POOL_HTTP': '1',
        'VOXRAFT_LIVEKIT_FORCE_IPV4': '1',
        'VOXRAFT_WORKER_SINGLE_PEER_CONNECTION': 'false',
    },
}

_JWT_RE = re.compile(r'eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+')


def _sanitize_text(text: str, extra_secrets: list[str] | None = None) -> str:
    out = _JWT_RE.sub('[jwt-redacted]', text)
    for item in extra_secrets or []:
        if item and len(item) >= 6:
            out = out.replace(item, '[secret-redacted]')
    return out


def build_startup_abba_schedule() -> list[dict[str, Any]]:
    order = ['baseline', 'optimized', 'optimized', 'baseline']
    return [{'roomIndex': i + 1, 'arm': arm, 'env': dict(ARMS[arm])} for i, arm in enumerate(order)]


def _pct(values: list[float], frac: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    idx = max(0, min(len(s) - 1, math.ceil(frac * len(s)) - 1))
    return round(s[idx], 1)


def summarize_startup_cleanup(trials: list[dict[str, Any]]) -> dict[str, Any]:
    by_arm: dict[str, list[dict[str, Any]]] = {}
    for t in trials:
        by_arm.setdefault(t['arm'], []).append(t)

    arm_summary: dict[str, Any] = {}
    for arm, items in sorted(by_arm.items()):
        stage_stats = {}
        for key in ('roomProvisionMs', 'dispatchMs', 'roomConnectMs', 'workerReadyMs'):
            vals = [float(x[key]) for x in items if x.get(key) is not None]
            stage_stats[key] = {'n': len(vals), 'p50Ms': _pct(vals, 0.50), 'p95Ms': _pct(vals, 0.95)}
        clean_ok = all(
            x.get('sessionStatus') == 'ended'
            and x.get('leases') == 0
            and x.get('cloudRoomAfter') is False
            and x.get('emergencyCloudCleanup') is False
            for x in items
        )
        arm_summary[arm] = {
            'rooms': len(items),
            'stages': stage_stats,
            'cleanupWithoutEmergencyPassed': clean_ok,
        }

    total_room_s = round(sum(float(x.get('roomSeconds') or 0.0) for x in trials), 3)
    return {
        'rooms': len(trials),
        'totalRoomSeconds': total_room_s,
        'totalParticipantSecondsUpperBound': round(total_room_s * 2, 3),
        'capsOk': (
            len(trials) <= MAX_ROOMS
            and total_room_s <= MAX_TOTAL_ROOM_SECONDS
            and total_room_s * 2 <= MAX_PARTICIPANT_SECONDS
        ),
        'cleanupAllWithoutEmergencyPassed': all(v['cleanupWithoutEmergencyPassed'] for v in arm_summary.values()),
        'arms': arm_summary,
    }


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def _parse_json_logs(log_path: Path) -> list[dict[str, Any]]:
    values: list[dict[str, Any]] = []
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


def _db_session_by_id(db: Path, sid: str | None) -> tuple[dict[str, Any] | None, int]:
    if not db.exists():
        return None, 0
    with sqlite3.connect(db) as conn:
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute('select id,status,created,heartbeat,expires from livekit_sessions').fetchall()
        except sqlite3.OperationalError:
            return None, 0
    if sid:
        match = next((dict(r) for r in rows if r['id'] == sid), None)
        return match, len(rows)
    return (dict(rows[-1]) if rows else None), len(rows)


def _lease_count(db: Path) -> int | None:
    if not db.exists():
        return None
    with sqlite3.connect(db) as conn:
        try:
            return conn.execute('select count(*) from voice_sessions').fetchone()[0]
        except sqlite3.OperationalError:
            return None


async def _cloud_room_exists(project: dict[str, Any], sid: str) -> bool:
    async with api.LiveKitAPI(url=project['url'], api_key=project['api_key'], api_secret=project['api_secret']) as client:
        result = await client.room.list_rooms(api.ListRoomsRequest(names=['vx-' + sid]))
        return bool(result.rooms)


async def _emergency_delete_room(project: dict[str, Any], sid: str) -> None:
    async with api.LiveKitAPI(url=project['url'], api_key=project['api_key'], api_secret=project['api_secret']) as client:
        await client.room.delete_room(api.DeleteRoomRequest(room='vx-' + sid))


def _start_backend(project: dict[str, Any], arm_env: dict[str, str], db: Path, log_path: Path, auth_secret: str) -> tuple[subprocess.Popen, str, Any]:
    port = _free_port()
    base = f'http://127.0.0.1:{port}'
    env = {k: os.environ[k] for k in ('PATH', 'HOME') if k in os.environ}
    env.update(
        LIVEKIT_URL=project['url'],
        LIVEKIT_API_KEY=project['api_key'],
        LIVEKIT_API_SECRET=project['api_secret'],
        LIVEKIT_AGENT_NAME='voxraft-voice',
        VOXRAFT_VOICE_TRANSPORT='livekit',
        VOXRAFT_SPEECH_MODE='connection',
        VOXRAFT_LIVEKIT_MUTATIONS='0',
        VOXRAFT_ENV='development',
        STATIC_DIR=str(ROOT / 'dist'),
        BOLCANVAS_DB_PATH=str(db),
        AUTH_SECRET_KEY=auth_secret,
        **{k: v for k, v in arm_env.items() if k.startswith('VOXRAFT_LIVEKIT_')},
    )
    log_file = log_path.open('a')
    log_path.chmod(0o600)
    proc = subprocess.Popen(
        [str(ROOT / 'backend/.venv/bin/uvicorn'), 'main:app', '--host', '127.0.0.1', '--port', str(port)],
        cwd=ROOT / 'backend',
        env=env,
        stdout=log_file,
        stderr=subprocess.STDOUT,
    )
    for _ in range(60):
        try:
            if httpx.get(base + '/api/health', timeout=0.5).status_code == 200:
                return proc, base, log_file
        except httpx.HTTPError:
            pass
        time.sleep(0.2)
    proc.terminate()
    log_file.close()
    raise RuntimeError('backend failed to start')


def _stop_proc(proc: subprocess.Popen | None) -> None:
    if proc and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


def run_startup_cleanup_abba(*, project_name: str = 'voiceai', log_mlflow: bool = False) -> dict[str, Any]:
    if os.getenv('VOXRAFT_M5_CLOUD_APPROVED') != '1':
        raise PermissionError('M5 Cloud startup/cleanup verification requires VOXRAFT_M5_CLOUD_APPROVED=1')
    playwright_dir = os.getenv('PLAYWRIGHT_CORE_DIR') or str(Path.home() / '.npm/_npx/31e32ef8478fbf80')
    if not Path(playwright_dir).exists() or not shutil.which('node'):
        raise RuntimeError('PLAYWRIGHT_CORE_DIR and Node are required')
    cfg = yaml.safe_load(CONFIG_PATH.read_text())
    project = next((p for p in cfg['projects'] if p['name'] == project_name), None)
    if not project:
        raise RuntimeError(f'{project_name} project not found in ~/.livekit/cli-config.yaml')

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    RESULTS_DIR.chmod(0o700)
    run_dir = RESULTS_DIR / 'proposal-a-logs'
    run_dir.mkdir(parents=True, exist_ok=True)
    run_dir.chmod(0o700)

    schedule = build_startup_abba_schedule()
    auth_secret = secrets.token_hex(32)
    scrub_list = [project['api_key'], project['api_secret'], auth_secret]

    trials: list[dict[str, Any]] = []
    backend_proc: subprocess.Popen | None = None
    backend_base: str | None = None
    backend_log_file = None
    backend_log_path: Path | None = None
    backend_db: Path | None = None
    backend_arm: str | None = None

    def overdue(_sig, _frame):
        raise TimeoutError('Proposal A overall wall cap reached')

    signal.signal(signal.SIGALRM, overdue)
    signal.alarm(OVERALL_WALL_CAP_S)
    try:
        for slot in schedule:
            idx = slot['roomIndex']
            arm = slot['arm']
            arm_env = slot['env']
            room_label = f'r{idx}-{arm}'
            warm_pool = False

            # Reuse backend process across consecutive `optimized` rooms (rooms 2 & 3) to measure pooled HTTP reuse.
            if arm == 'optimized' and backend_proc is not None and backend_arm == 'optimized':
                warm_pool = True
            else:
                _stop_proc(backend_proc)
                if backend_log_file:
                    backend_log_file.close()
                if backend_db and backend_db.exists():
                    backend_db.unlink()
                backend_db = run_dir / f'backend_{arm}_{idx}.sqlite3'
                backend_log_path = run_dir / f'backend_{arm}_{idx}.log'
                backend_proc, backend_base, backend_log_file = _start_backend(project, arm_env, backend_db, backend_log_path, auth_secret)
                backend_arm = arm

            worker_log_path = run_dir / f'worker_{room_label}.log'
            worker_log = worker_log_path.open('w')
            worker_log_path.chmod(0o600)
            worker_env = {k: os.environ[k] for k in ('PATH', 'HOME') if k in os.environ}
            worker_env.update(
                LIVEKIT_URL=project['url'],
                LIVEKIT_API_KEY=project['api_key'],
                LIVEKIT_API_SECRET=project['api_secret'],
                LIVEKIT_AGENT_NAME='voxraft-voice',
                VOXRAFT_SPEECH_MODE='connection',
                VOXRAFT_LIVEKIT_MUTATIONS='0',
                VOXRAFT_WORKER_IDLE_PROCESSES='0',
                VOXRAFT_WORKER_SINGLE_PEER_CONNECTION=arm_env['VOXRAFT_WORKER_SINGLE_PEER_CONNECTION'],
            )
            worker_proc = None
            browser_proc = None
            sid = None
            ready_ev: dict[str, Any] = {}
            final_ev: dict[str, Any] = {}
            emergency = False
            started_wall = time.monotonic()

            try:
                worker_proc = subprocess.Popen(
                    [str(ROOT / 'voice_agent/.venv/bin/python'), 'worker.py', 'start'],
                    cwd=ROOT / 'voice_agent',
                    env=worker_env,
                    stdout=worker_log,
                    stderr=subprocess.STDOUT,
                )
                time.sleep(2.5)

                browser_proc = subprocess.Popen(
                    [shutil.which('node'), str(HERE / 'm5_cloud_startup_cleanup_verify.mjs'), backend_base, room_label, str(int(MAX_ROOM_SECONDS * 1000))],
                    cwd=ROOT,
                    env=dict(os.environ, PLAYWRIGHT_CORE_DIR=playwright_dir),
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    bufsize=1,
                )
                ready_fd, _, _ = select.select([browser_proc.stdout], [], [], MAX_ROOM_SECONDS + 10.0)
                if ready_fd:
                    line = browser_proc.stdout.readline()
                    if line:
                        ready_ev = json.loads(line)
                sid = ready_ev.get('sessionId')
                if not sid and backend_db:
                    row, _ = _db_session_by_id(backend_db, None)
                    if row:
                        sid = row['id']

                if ready_ev.get('event') == 'ready':
                    print(f'[{room_label}] warmPool={warm_pool} worker ready; disconnecting cleanly', flush=True)
                    browser_proc.stdin.write('\n')
                    browser_proc.stdin.flush()
                    end_fd, _, _ = select.select([browser_proc.stdout], [], [], 25.0)
                    if end_fd:
                        line = browser_proc.stdout.readline()
                        if line:
                            final_ev = json.loads(line)
                else:
                    final_ev = ready_ev
            finally:
                if browser_proc and browser_proc.poll() is None:
                    browser_proc.terminate()
                    try:
                        browser_proc.wait(timeout=4)
                    except subprocess.TimeoutExpired:
                        browser_proc.kill()
                        browser_proc.wait(timeout=5)
                if not sid and backend_db:
                    row, _ = _db_session_by_id(backend_db, None)
                    if row:
                        sid = row['id']

                # Poll local DB for natural M5.2 cleanup completion WITHOUT emergency deletion.
                t_clean = time.monotonic()
                session_row = None
                if sid and backend_db:
                    deadline = time.monotonic() + 20.0
                    while time.monotonic() < deadline:
                        session_row, _ = _db_session_by_id(backend_db, sid)
                        if session_row and session_row.get('status') in ('ended', 'failed'):
                            break
                        time.sleep(0.25)
                disconnect_to_ended_ms = round((time.monotonic() - t_clean) * 1000, 1)
                leases = _lease_count(backend_db) if backend_db else None
                cloud_after = asyncio.run(_cloud_room_exists(project, sid)) if sid else None

                # Emergency delete is ONLY a safety net and marks the strict gate FAILED.
                if cloud_after is True and sid:
                    try:
                        asyncio.run(_emergency_delete_room(project, sid))
                        emergency = True
                        cloud_after = asyncio.run(_cloud_room_exists(project, sid))
                    except Exception:
                        pass

                _stop_proc(worker_proc)
                worker_log.close()
                if worker_log_path.exists():
                    worker_log_path.write_text(_sanitize_text(worker_log_path.read_text(errors='replace'), scrub_list))
                    worker_log_path.chmod(0o600)

            backend_log_file.flush()
            b_logs = _parse_json_logs(backend_log_path) if backend_log_path else []
            w_logs = _parse_json_logs(worker_log_path)
            provision = next((v for v in reversed(b_logs) if v.get('event') == 'session_provision_timing' and (not sid or v.get('sessionId') == sid)), None)
            cleanup_events = [v.get('event') for v in b_logs if (not sid or v.get('sessionId') == sid) and str(v.get('event', '')).startswith('cleanup_')]
            w_ready = next((v for v in w_logs if v.get('message') == 'worker.ready'), None)
            w_warnings = [
                {'message': str(v.get('message', ''))[:160], 'level': v.get('level')}
                for v in w_logs
                if v.get('level') in ('ERROR', 'WARNING')
            ]
            events = (final_ev.get('events') or ready_ev.get('events') or [])
            startup_timing = next((e for e in events if e.get('event') == 'startup_timing'), {})
            connected_ms = next((e.get('elapsedMs') for e in events if e.get('event') == 'CONNECTED'), None)
            disconnect_ms = next((e.get('elapsedMs') for e in reversed(events) if e.get('event') == 'DISCONNECTING'), None)
            room_seconds = round((disconnect_ms - connected_ms) / 1000.0, 3) if (connected_ms is not None and disconnect_ms is not None) else None

            trial = {
                'roomIndex': idx,
                'arm': arm,
                'warmPool': warm_pool,
                'env': arm_env,
                'browserEvent': final_ev.get('event'),
                'browserError': final_ev.get('error'),
                'capFired': bool(final_ev.get('capFired')),
                'sessionId': sid,
                'authMs': provision.get('authMs') if provision else None,
                'roomProvisionMs': provision.get('roomProvisionMs') if provision else None,
                'dispatchMs': provision.get('dispatchMs') if provision else None,
                'backendTotalMs': provision.get('totalMs') if provision else None,
                'sdkImportMs': startup_timing.get('sdkImportMs'),
                'roomConnectMs': startup_timing.get('roomConnectMs'),
                'micCreateMs': startup_timing.get('micCreateMs'),
                'micPublishMs': startup_timing.get('micPublishMs'),
                'workerReadyMs': startup_timing.get('workerReadyMs'),
                'workerConnectMs': w_ready.get('connect_ms') if w_ready else None,
                'workerWaitParticipantMs': w_ready.get('wait_participant_ms') if w_ready else None,
                'workerSetAttributesMs': w_ready.get('set_attributes_ms') if w_ready else None,
                'roomSeconds': room_seconds,
                'wallElapsedSeconds': round(time.monotonic() - started_wall, 3),
                'disconnectUiMs': final_ev.get('disconnectUiMs'),
                'disconnectToEndedPollMs': disconnect_to_ended_ms,
                'cleanupEvents': cleanup_events,
                'sessionStatus': session_row.get('status') if session_row else None,
                'leases': leases,
                'cloudRoomAfter': cloud_after,
                'emergencyCloudCleanup': emergency,
                'workerWarnings': w_warnings,
                'browserErrors': final_ev.get('errors') or [],
            }
            trials.append(trial)
            print(
                f"[{room_label}] status={trial['browserEvent']} provision={trial['roomProvisionMs']}ms "
                f"connect={trial['roomConnectMs']}ms workerReady={trial['workerReadyMs']}ms "
                f"room={trial['roomSeconds']}s cleanup={trial['sessionStatus']}/leases={trial['leases']}/"
                f"cloud={trial['cloudRoomAfter']}/emergency={trial['emergencyCloudCleanup']}",
                flush=True,
            )
            if emergency or trial['cloudRoomAfter'] is not False or trial['sessionStatus'] != 'ended' or trial['leases'] != 0:
                raise RuntimeError(f'{room_label}: strict cleanup gate failed (emergency={emergency}, status={trial["sessionStatus"]}, leases={trial["leases"]}, cloud={trial["cloudRoomAfter"]})')
    finally:
        signal.alarm(0)
        _stop_proc(backend_proc)
        if backend_log_file:
            backend_log_file.close()
        if backend_db and backend_db.exists():
            backend_db.unlink()
        for p in run_dir.glob('*.log'):
            p.write_text(_sanitize_text(p.read_text(errors='replace'), scrub_list))
            p.chmod(0o600)

    summary = summarize_startup_cleanup(trials)
    report = {
        'mode': 'connection_only_zero_gnani_audio',
        'project': project_name,
        'gnaniAudioSeconds': 0,
        'llmCalls': 0,
        'ttsCalls': 0,
        'caps': {
            'maxRooms': MAX_ROOMS,
            'maxRoomSeconds': MAX_ROOM_SECONDS,
            'maxTotalRoomSeconds': MAX_TOTAL_ROOM_SECONDS,
            'maxParticipantSeconds': MAX_PARTICIPANT_SECONDS,
        },
        'summary': summary,
        'trials': trials,
    }
    out_file = RESULTS_DIR / 'proposal-a-startup-cleanup.json'
    out_file.write_text(json.dumps(report, indent=2) + '\n')
    out_file.chmod(0o600)

    if log_mlflow:
        import mlflow_tracker  # noqa: E402
        tracker = mlflow_tracker.LocalMlflowTracker()
        base_arm = (summary['arms'].get('baseline') or {}).get('stages') or {}
        opt_arm = (summary['arms'].get('optimized') or {}).get('stages') or {}
        warm_opt = [t['roomProvisionMs'] for t in trials if t['arm'] == 'optimized' and t['warmPool'] and t['roomProvisionMs'] is not None]
        tracker.log_run(
            run_name='m5-proposal-a-startup-cleanup-abba',
            params={
                'mode': 'connection_only',
                'schedule': 'baseline,optimized,optimized,baseline',
                'gnani_audio_s': 0,
                'llm_calls': 0,
                'tts_calls': 0,
            },
            metrics={
                'rooms': summary['rooms'],
                'total_room_seconds': summary['totalRoomSeconds'],
                'caps_ok': int(summary['capsOk']),
                'cleanup_all_no_emergency': int(summary['cleanupAllWithoutEmergencyPassed']),
                'baseline_provision_p50_ms': (base_arm.get('roomProvisionMs') or {}).get('p50Ms') or 0.0,
                'optimized_provision_p50_ms': (opt_arm.get('roomProvisionMs') or {}).get('p50Ms') or 0.0,
                'optimized_warm_provision_ms': warm_opt[0] if warm_opt else 0.0,
                'baseline_connect_p50_ms': (base_arm.get('roomConnectMs') or {}).get('p50Ms') or 0.0,
                'optimized_connect_p50_ms': (opt_arm.get('roomConnectMs') or {}).get('p50Ms') or 0.0,
                'baseline_worker_ready_p50_ms': (base_arm.get('workerReadyMs') or {}).get('p50Ms') or 0.0,
                'optimized_worker_ready_p50_ms': (opt_arm.get('workerReadyMs') or {}).get('p50Ms') or 0.0,
            },
            tags={'milestone': 'M5.1/M5.2', 'evidence_class': 'REAL_CLOUD_CONNECTION_ONLY'},
            artifacts={'proposal-a-startup-cleanup.json': report},
        )
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description='M5.1/M5.2 bounded Cloud startup & cleanup verification')
    parser.add_argument('--plan-only', action='store_true', help='Print schedule and caps without calling Cloud')
    parser.add_argument('--project', default='voiceai', help='LiveKit CLI project name (default: voiceai)')
    parser.add_argument('--mlflow', action='store_true', help='Log sanitized results to local MLflow')
    args = parser.parse_args()
    schedule = build_startup_abba_schedule()
    if args.plan_only:
        print(json.dumps({
            'mode': 'connection_only_zero_gnani_audio',
            'schedule': schedule,
            'caps': {
                'maxRooms': MAX_ROOMS,
                'maxRoomSeconds': MAX_ROOM_SECONDS,
                'maxTotalRoomSeconds': MAX_TOTAL_ROOM_SECONDS,
                'maxParticipantSeconds': MAX_PARTICIPANT_SECONDS,
                'gnaniAudioSeconds': 0,
                'llmCalls': 0,
                'ttsCalls': 0,
            },
            'strictCleanupNoEmergencyDelete': True,
            'approved': os.getenv('VOXRAFT_M5_CLOUD_APPROVED') == '1',
        }, indent=2))
        return 0
    if os.getenv('VOXRAFT_M5_CLOUD_APPROVED') != '1':
        raise SystemExit('M5 Cloud startup/cleanup verification requires VOXRAFT_M5_CLOUD_APPROVED=1')
    report = run_startup_cleanup_abba(project_name=args.project, log_mlflow=args.mlflow)
    print(json.dumps(report['summary'], indent=2))
    return 0 if report['summary']['cleanupAllWithoutEmergencyPassed'] and report['summary']['capsOk'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
