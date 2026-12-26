"""Approved-only paired transport driver. Never import from the default dry run."""
import asyncio
import hashlib
import json
import os
import secrets
import shutil
import socket
import sqlite3
import subprocess
import tempfile
import time
from pathlib import Path

import httpx
import websockets
import yaml
from livekit import api

from smoke import MAX_SESSION_SECONDS, write_wav

ROOT = Path(__file__).resolve().parents[2]
RECOGNITION_CONFIG = {'model': 'prisma-v3.0', 'language': 'en-IN',
                      'format': 'transcribe', 'sampleRateHz': 16000, 'keyTerms': []}


def verify_matching_recognition_config(previous_run=None):
    legacy_source = ROOT / 'backend/voice_stream.py'
    worker_source = ROOT / 'voice_agent/worker.py'
    legacy_text, worker_text = legacy_source.read_text(), worker_source.read_text()
    expected_legacy = ('GNANI_STREAM_MODEL", "prisma-v3.0"', 'GNANI_LANGUAGE", "en-IN"',
                       'format="transcribe"', 'sample_rate=16000')
    expected_worker = ('model="prisma-v3.0"', 'GNANI_STT_LANGUAGE", "en-IN"',
                       'format="transcribe"', 'sample_rate=16000', 'use_streaming=True')
    if (not all(value in legacy_text for value in expected_legacy)
            or not all(value in worker_text for value in expected_worker)):
        raise ValueError('Legacy and LiveKit Gnani recognition configuration differs')
    if previous_run and (legacy_source.stat().st_mtime >= previous_run.stat().st_mtime
                         or worker_source.stat().st_mtime >= previous_run.stat().st_mtime):
        raise ValueError('Recognition source changed after the earlier legacy run')
    return RECOGNITION_CONFIG.copy()


def credential(name):
    value = os.getenv(name, '').strip()
    if value:
        return value
    path = ROOT / 'backend/.env'
    if path.exists():
        for line in path.read_text().splitlines():
            if line.startswith(name + '='):
                return line.split('=', 1)[1].strip().strip('"\'')
    raise ValueError(f'{name} must be configured locally')


def cloud_project():
    wanted = os.getenv('VOXRAFT_M2_LIVEKIT_PROJECT', '').strip()
    if not wanted:
        raise ValueError('Set VOXRAFT_M2_LIVEKIT_PROJECT to an isolated CLI project name')
    config = yaml.safe_load((Path.home() / '.livekit/cli-config.yaml').read_text())
    match = [item for item in config['projects'] if item['name'] == wanted]
    if len(match) != 1:
        raise ValueError('Named LiveKit CLI project not found')
    return match[0]


def open_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


async def legacy(base, pcm):
    async with httpx.AsyncClient(base_url=base, timeout=10) as client:
        stamp = secrets.token_hex(6)
        response = await client.post('/api/auth/sign-up', json={
            'email': f'm2-legacy-{stamp}@example.test', 'password': 'm2-smoke-password-2026'})
        response.raise_for_status()
        cookie = '; '.join(f'{k}={v}' for k, v in client.cookies.items())
        url = base.replace('http://', 'ws://') + '/api/voice/stream'
        events = []
        started = time.monotonic()
        async with websockets.connect(url, origin=base, additional_headers={'Cookie': cookie},
                                      open_timeout=10, close_timeout=5) as ws:
            await ws.send(json.dumps({'type': 'config', 'keyTerms': []}))
            async with asyncio.timeout(20):
                while True:
                    event = json.loads(await ws.recv())
                    events.append({'atMs': round((time.monotonic()-started)*1000), **event})
                    if event.get('type') in ('ready', 'fallback', 'limit'):
                        break
            if events[-1]['type'] != 'ready':
                raise RuntimeError('legacy provider stream did not become ready')
            async def receiver():
                try:
                    async for message in ws:
                        event = json.loads(message)
                        events.append({'atMs': round((time.monotonic()-started)*1000), **event})
                except websockets.ConnectionClosed:
                    pass
            incoming = asyncio.create_task(receiver())
            try:
                playback_start_ms = round((time.monotonic()-started)*1000)
                for offset in range(0, len(pcm), 1024):
                    frame = pcm[offset:offset+1024]
                    await ws.send(frame.ljust(1024, b'\0'))
                    await asyncio.sleep(1024 / (16000 * 2))
                await asyncio.sleep(5)
                await ws.send('stop')
                await asyncio.wait_for(incoming, 5)
            finally:
                incoming.cancel()
                await asyncio.gather(incoming, return_exceptions=True)
        return {'status': 'complete', 'socketClosed': True, 'events': events,
                'elapsedMs': round((time.monotonic()-started)*1000),
                'playbackStartMs': playback_start_ms,
                'framesSent': (len(pcm)+1023)//1024, 'paddedBytes': (-len(pcm)) % 1024,
                'submittedAudioSeconds': ((len(pcm)+1023)//1024)*1024/32000}


async def room_absent(project, sid):
    async with api.LiveKitAPI(url=project['url'], api_key=project['api_key'],
                              api_secret=project['api_secret']) as client:
        result = await client.room.list_rooms(api.ListRoomsRequest(names=['vx-'+sid]))
        return not result.rooms


def reusable_legacy(run_path, paired_wav, report, schedule):
    verify_matching_recognition_config(run_path)
    previous = json.loads(run_path.read_text())
    legacy_arm = previous.get('arms', {}).get('legacy', {})
    cleanup = previous.get('cleanup', {})
    source_wav = run_path.parent / 'paired.wav'
    if (previous.get('schedule') != schedule
            or previous.get('accounting', {}).get('pcmFramesPerArm') != report['pcmFramesPerArm']
            or not source_wav.is_file()
            or hashlib.sha256(source_wav.read_bytes()).digest() != hashlib.sha256(paired_wav.read_bytes()).digest()
            or legacy_arm.get('status') != 'complete' or legacy_arm.get('socketClosed') is not True
            or cleanup.get('legacyProviderStreamClosed') is not True
            or cleanup.get('legacyProviderSentFrames') != legacy_arm.get('framesSent')
            or legacy_arm.get('submittedAudioSeconds') != report['legacySubmittedAudioSeconds']):
        raise ValueError('Prior legacy run is not a verified identical-WAV arm')
    return legacy_arm, cleanup['legacyProviderSentFrames']


def execute(report, pcm, schedule, resume_legacy_run=None):
    if os.getenv('VOXRAFT_M2_PROVIDER_APPROVED') != '1':
        raise RuntimeError('Provider approval marker missing')
    gnani_key = credential('GNANI_API_KEY')
    project = cloud_project()
    recognition_config = verify_matching_recognition_config(resume_legacy_run)
    if not os.getenv('PLAYWRIGHT_CORE_DIR') or not shutil.which('node'):
        raise ValueError('Set PLAYWRIGHT_CORE_DIR and install Node')
    root_env = {k: os.environ[k] for k in ('PATH','HOME') if k in os.environ}
    root_env.update(LIVEKIT_URL=project['url'], LIVEKIT_API_KEY=project['api_key'],
                    LIVEKIT_API_SECRET=project['api_secret'], LIVEKIT_AGENT_NAME='voxraft-voice',
                    GNANI_API_KEY=gnani_key, VOXRAFT_SPEECH_MODE='gnani',
                    GNANI_STREAM_MODEL='prisma-v3.0', GNANI_LANGUAGE='en-IN',
                    GNANI_STT_LANGUAGE='en-IN')
    output = Path(tempfile.mkdtemp(prefix='voxraft-m2-smoke-'))
    output.chmod(0o700)
    wav = output / 'paired.wav'
    write_wav(wav, pcm)
    wav.chmod(0o600)
    legacy_result = None
    reused_frames = None
    if resume_legacy_run:
        legacy_result, reused_frames = reusable_legacy(resume_legacy_run, wav, report, schedule)
    port = open_port()
    base = f'http://127.0.0.1:{port}'
    db = output / 'smoke.sqlite3'
    backend_env = dict(root_env, VOXRAFT_VOICE_TRANSPORT='livekit', VOXRAFT_ENV='development',
                       STATIC_DIR=str(ROOT/'dist'), BOLCANVAS_DB_PATH=str(db),
                       AUTH_SECRET_KEY=secrets.token_hex(32))
    backend_log = (output / 'backend.log').open('w')
    worker_log = (output / 'worker.log').open('w')
    (output/'backend.log').chmod(0o600)
    (output/'worker.log').chmod(0o600)
    backend = worker = browser = None
    sid = None
    livekit_result = None
    began = time.monotonic()
    try:
        backend = subprocess.Popen([str(ROOT/'backend/.venv/bin/uvicorn'), 'main:app', '--host','127.0.0.1',
                                    '--port',str(port)], cwd=ROOT/'backend', env=backend_env,
                                   stdout=backend_log, stderr=subprocess.STDOUT)
        for _ in range(60):
            try:
                if httpx.get(base+'/api/health', timeout=.5).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(.2)
        else:
            raise RuntimeError('backend startup failed')
        worker = subprocess.Popen([str(ROOT/'voice_agent/.venv/bin/python'), 'worker.py','start'],
                                  cwd=ROOT/'voice_agent', env=root_env,
                                  stdout=worker_log, stderr=subprocess.STDOUT)
        if not resume_legacy_run:
            legacy_result = asyncio.run(asyncio.wait_for(legacy(base, pcm), MAX_SESSION_SECONDS+10))
        asset = next((ROOT/'dist/assets').glob('livekit-client.esm-*.js')).name
        browser = subprocess.run([shutil.which('node'), str(ROOT/'evals/audio-corpus/smoke_browser.mjs'),
                                  base, str(wav), asset], cwd=ROOT,
                                 env=dict(os.environ, PLAYWRIGHT_CORE_DIR=os.environ['PLAYWRIGHT_CORE_DIR']),
                                 capture_output=True, text=True, timeout=MAX_SESSION_SECONDS+30)
        if browser.returncode or not browser.stdout.strip():
            raise RuntimeError('LiveKit browser smoke failed')
        livekit_result = json.loads(browser.stdout.strip().splitlines()[-1])
        if livekit_result.get('status') != 'complete':
            raise RuntimeError('LiveKit browser smoke failed')
        if (livekit_result.get('playbackCompleted') is not True
                or livekit_result.get('connectedThroughPlayback') is not True):
            raise RuntimeError('LiveKit playback continuity was not verified')
        heartbeats = livekit_result.get('heartbeatTimesMs', [])
        if (len(heartbeats) < 2 or any(right - left > 12000 for left, right in zip(heartbeats, heartbeats[1:]))
                or livekit_result['roomDisconnectedAtMs'] - heartbeats[-1] > 15000):
            raise RuntimeError('LiveKit session heartbeat continuity was not verified')
        if livekit_result.get('cleanupRequestStatus') != 200:
            raise RuntimeError('LiveKit session cleanup request failed')
        if livekit_result['roomDisconnectedAtMs'] - livekit_result['roomConnectedAtMs'] > MAX_SESSION_SECONDS*1000:
            raise RuntimeError('LiveKit room exceeded connected time cap')
        if abs(livekit_result['decodedAudioSeconds'] - report['submittedSecondsPerArm']) > .02:
            raise RuntimeError('LiveKit decoded WAV duration differs from scheduled PCM')
        sid = livekit_result['sessionId']
        for _ in range(20):
            with sqlite3.connect(db) as conn:
                rows = conn.execute('SELECT id,status FROM livekit_sessions ORDER BY created DESC LIMIT 1').fetchall()
                leases = conn.execute('SELECT count(*) FROM voice_sessions').fetchone()[0]
            if rows and rows[0][1] == 'ended' and leases == 0 and asyncio.run(room_absent(project, rows[0][0])):
                break
            time.sleep(.5)
        else:
            raise RuntimeError('Cloud room or local lease did not clean up')
        cleanup = {'roomAbsent':True,'zeroLeases':True,'sessionEnded':True,
                   'legacySocketClosed':legacy_result['socketClosed']}
        legacy_closed = []
        for line in (output/'backend.log').read_text().splitlines():
            try: value = json.loads(line[line.index('{'):])
            except (ValueError, json.JSONDecodeError): continue
            if value.get('event') == 'legacy.stt_stream_closed':
                legacy_closed.append(value)
        confirmed_legacy_frames = reused_frames if resume_legacy_run else sum(item['sentFrames'] for item in legacy_closed)
        if confirmed_legacy_frames != legacy_result['framesSent']:
            raise RuntimeError('legacy provider stream did not confirm all padded frames and closure')
        cleanup['legacyProviderStreamClosed'] = True
        cleanup['legacyProviderSentFrames'] = confirmed_legacy_frames
        worker_summaries = []
        for _ in range(20):
            worker_summaries = []
            for line in (output/'worker.log').read_text().splitlines():
                try: value = json.loads(line[line.index('{'):])
                except (ValueError, json.JSONDecodeError): continue
                if value.get('message') == 'worker.speech_summary':
                    worker_summaries.append(value)
            if worker_summaries:
                break
            time.sleep(.5)
        if len(worker_summaries) != 1 or worker_summaries[0].get('stream_instances') != 1:
            raise RuntimeError('worker provider stream termination summary missing')
        if worker_summaries[0].get('audio_frames', 0) * .02 < report['workerAudioCoverageFloorSeconds']:
            raise RuntimeError('LiveKit worker audio coverage is incomplete')
        cleanup['workerStreamSummaryPresent'] = True
        cleanup['workerAudioFrames'] = worker_summaries[0]['audio_frames']
        cleanup['workerProviderAudioSecondsApprox'] = round(worker_summaries[0]['audio_frames']*.02,3)
        result = {'status':'complete','schedule':schedule,'recognitionConfig':recognition_config,
                  'accounting':{**report,
                  'legacyPaddedBytes':legacy_result['paddedBytes'],
                  'legacySubmittedAudioSeconds':legacy_result['submittedAudioSeconds'],
                  'legacyReusedFromPriorRun':bool(resume_legacy_run)},
                  'arms':{'legacy':legacy_result,'livekit':livekit_result},'cleanup':cleanup}
        result_path = output/'run.json'
        result_path.write_text(json.dumps(result,indent=2))
        result_path.chmod(0o600)
        print(json.dumps({'status':'complete','outputDir':str(output),
                          'legacyReusedFromPriorRun':bool(resume_legacy_run),
                          'submittedSecondsBothArms':round(legacy_result['submittedAudioSeconds']+report['submittedSecondsPerArm'],3),
                          'newProviderAudioSecondsApprox':round((0 if resume_legacy_run else legacy_result['submittedAudioSeconds'])+worker_summaries[0]['audio_frames']*.02,3),
                          'elapsedSeconds':round(time.monotonic()-began,2),
                          'cleanupVerified':True}))
    finally:
        if db.exists():
            try:
                with sqlite3.connect(db) as conn:
                    row = conn.execute('SELECT id FROM livekit_sessions ORDER BY created DESC LIMIT 1').fetchone()
                sid = sid or (row[0] if row else None)
            except sqlite3.Error:
                pass
        if sid:
            try:
                async def emergency():
                    async with api.LiveKitAPI(url=project['url'], api_key=project['api_key'],
                                              api_secret=project['api_secret']) as client:
                        await client.room.delete_room(api.DeleteRoomRequest(room='vx-'+sid))
                if not asyncio.run(room_absent(project,sid)):
                    asyncio.run(emergency())
            except Exception:
                print(json.dumps({'status':'cleanup_unverified','outputDir':str(output)}))
        if browser is not None and browser.stderr:
            path = output/'browser-stderr.log'
            path.write_text(browser.stderr)
            path.chmod(0o600)
        for process in (worker,backend):
            if process and process.poll() is None:
                process.terminate()
                try: process.wait(timeout=5)
                except subprocess.TimeoutExpired: process.kill()
        backend_log.close(); worker_log.close()
