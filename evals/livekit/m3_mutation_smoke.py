"""Approved, bounded M3 Cloud smoke. One disposable browser project; no full corpus.

Usage: PLAYWRIGHT_CORE_DIR=/tmp/pw backend/.venv/bin/python evals/livekit/m3_mutation_smoke.py voiceai
No planner credentials enter the backend process; one correction uses an authored browser mock.
"""
import asyncio
import hashlib
import json
import os
import select
import secrets
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
import yaml
from livekit import api

ROOT=Path(__file__).resolve().parents[2]
CONFIG=Path.home()/'.livekit/cli-config.yaml'
ROOM_HARD_SECONDS=85  # starts at ticket creation; connected time is strictly shorter
OVERALL_SECONDS=135

def secret(name):
    path=ROOT/'backend/.env'
    for line in path.read_text().splitlines():
        if line.startswith(name+'='):
            value=line.split('=',1)[1].strip().strip('"\'')
            if value:return value
    raise RuntimeError(f'{name} is not configured locally')

def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0))
        return sock.getsockname()[1]

def db_session(db):
    if not db.exists():return None,0
    with sqlite3.connect(db) as conn:
        conn.row_factory=sqlite3.Row
        try:
            rows=conn.execute('select id,status,created,expires from livekit_sessions').fetchall()
        except sqlite3.OperationalError:return None,0
    return (dict(rows[-1]) if rows else None),len(rows)

def lease_count(db):
    with sqlite3.connect(db) as conn:
        try:return conn.execute('select count(*) from voice_sessions').fetchone()[0]
        except sqlite3.OperationalError:return None

async def cloud_room(project,sid):
    async with api.LiveKitAPI(url=project['url'],api_key=project['api_key'],api_secret=project['api_secret']) as client:
        result=await client.room.list_rooms(api.ListRoomsRequest(names=['vx-'+sid]))
        return bool(result.rooms)

async def delete_cloud_room(project,sid):
    async with api.LiveKitAPI(url=project['url'],api_key=project['api_key'],api_secret=project['api_secret']) as client:
        await client.room.delete_room(api.DeleteRoomRequest(room='vx-'+sid))

def json_log(path):
    values=[]
    for line in path.read_text().splitlines():
        try:values.append(json.loads(line[line.index('{'):]))
        except (ValueError,json.JSONDecodeError):pass
    return values

def verify_manifest_clips(manifest_path, audio_root, selected_ids):
    """Verify required smoke WAVs exist, match SHA-256 hashes, and stay under the preflight cap."""
    manifest=json.loads(Path(manifest_path).read_text())
    selected=set(selected_ids)
    rows={item['id']:item for item in manifest['recordings'] if item['id'] in selected}
    if set(rows)!=selected:
        raise RuntimeError('smoke audio manifest is incomplete')
    for item in rows.values():
        wav=Path(audio_root)/item['file']
        if hashlib.sha256(wav.read_bytes()).hexdigest()!=item['sha256']:
            raise RuntimeError(f"smoke audio hash mismatch for {item['id']}")
    planned_audio=sum(item['durationSeconds'] for item in rows.values())
    if planned_audio>=30:
        raise RuntimeError('scheduled audio exceeds preflight limit')
    return rows, planned_audio

def build_acceptance_report(*, result, worker_values, session_row, session_count, leases,
                            cloud_after, emergency, hard_hit, started_elapsed, expected_clips=5, sid=None):
    """Evaluate all offline/post-run M3 smoke acceptance gates without touching network or disk."""
    summaries=[value for value in worker_values if value.get('message')=='worker.speech_summary']
    replay=[value for value in worker_values if value.get('message')=='worker.command_replay_checked']
    errors=[value for value in worker_values if value.get('level') in ('ERROR','WARNING')]
    voice_events=result.get('events',[])
    connected=next((e['elapsedMs'] for e in voice_events if e.get('event')=='CONNECTED'),None)
    disconnect=next((e['elapsedMs'] for e in reversed(voice_events) if e.get('event')=='DISCONNECTING'),None)
    room_seconds=round((disconnect-connected)/1000,3) if connected is not None and disconnect is not None else None
    audio_frames=summaries[0].get('audio_frames') if len(summaries)==1 else None
    speech=[step for step in result.get('steps',[]) if step.get('kind')=='speech']
    turn_ids=[step.get('turn',{}).get('turnId') for step in speech]
    def receipt_matches(step):
        turn_id=step.get('turn',{}).get('turnId')
        receipt=step.get('receipt')
        if not turn_id or not isinstance(receipt,dict):
            return False
        if receipt.get('commandId')!='voice:'+turn_id:
            return False
        if receipt.get('turnId') not in (None,turn_id):
            return False
        if receipt.get('replayed') is True or receipt.get('reason')=='command_id_conflict':
            return False
        return True
    coverage_ok=(len(speech)==expected_clips and len(set(turn_ids))==expected_clips and all(turn_ids)
        and all(receipt_matches(step) for step in speech))
    stored=result.get('stored') or {}
    final_scene=result.get('finalScene') or {}
    persistence_ok=(stored.get('status')==200 and final_scene.get('revision') is not None
        and stored.get('revision')==final_scene.get('revision')
        and stored.get('nodes')==len(final_scene.get('nodes',[]))
        and stored.get('edges')==len(final_scene.get('edges',[])))
    acceptance_errors=[]
    if not coverage_ok:acceptance_errors.append('five distinct matched turn receipts missing')
    if not persistence_ok:acceptance_errors.append('final scene persistence mismatch')
    if len(summaries)!=1:acceptance_errors.append('worker audio summary missing or duplicated')
    if len(replay)!=1:acceptance_errors.append('RPC replay/conflict probe missing or duplicated')
    if session_row is None or session_row['status']!='ended' or session_count!=1 or leases!=0 or cloud_after is not False:
        acceptance_errors.append('session cleanup incomplete')
    if room_seconds is None or room_seconds>=90 or (audio_frames is not None and audio_frames*.02>=90):
        acceptance_errors.append('usage cap or metering failure')
    return {'status':'accepted' if result.get('event')=='complete' and not acceptance_errors else 'incomplete',
        'browserStatus':result.get('event','failed'),'acceptanceErrors':acceptance_errors,
        'projectId':result.get('projectId'),
        'sessionId':sid or result.get('sessionId'),'steps':result.get('steps',[]),'events':voice_events,
        'finalScene':result.get('finalScene'),'stored':result.get('stored'),
        'plannerMockCalls':result.get('plannerMockCalls',0),'browserErrors':result.get('errors',[]),
        'browserError':result.get('error'),'hardCapFired':hard_hit or result.get('capFired',False),
        'roomSeconds':room_seconds,'participantSecondsUpperBound':round(room_seconds*2,3) if room_seconds is not None else None,
        'workerAudioFrames':audio_frames,'workerAudioSecondsApprox':round(audio_frames*.02,3) if audio_frames is not None else None,
        'workerStreamSummaryPresent':len(summaries)==1,'replayChecks':len(replay),
        'workerErrors':[{'message':e.get('message'),'level':e.get('level'),'failure_type':e.get('failure_type')} for e in errors],
        'sessionStatus':session_row['status'] if session_row else None,'sessionRows':session_count,'leases':leases,
        'cloudRoomAfter':cloud_after,'emergencyCloudCleanup':emergency,
        'elapsedSeconds':round(started_elapsed,3)}

def main():
    if os.getenv('VOXRAFT_M3_PROVIDER_APPROVED')!='1':
        raise SystemExit('M3 external smoke requires the explicit approval marker')
    if len(sys.argv)!=2 or sys.argv[1]!='voiceai':
        raise SystemExit('Usage: m3_mutation_smoke.py voiceai (previously authorized CLI project)')
    if not os.getenv('PLAYWRIGHT_CORE_DIR') or not shutil.which('node'):
        raise SystemExit('PLAYWRIGHT_CORE_DIR and Node are required')
    config=yaml.safe_load(CONFIG.read_text())
    project=next((p for p in config['projects'] if p['name']==sys.argv[1]),None)
    if not project:raise SystemExit('voiceai CLI project is unavailable')
    gnani=secret('GNANI_API_KEY')
    selected={'rec-0007','rec-0004','rec-0010','rec-0014','rec-0022'}
    verify_manifest_clips(ROOT/'evals/audio-corpus/manifest.json', ROOT/'evals/audio-corpus', selected)
    output=Path(tempfile.mkdtemp(prefix='voxraft-m3-smoke-'));output.chmod(0o700)
    db=output/'smoke.sqlite3';port=free_port();base=f'http://127.0.0.1:{port}'
    common={k:os.environ[k] for k in ('PATH','HOME') if k in os.environ}
    common.update(LIVEKIT_URL=project['url'],LIVEKIT_API_KEY=project['api_key'],
        LIVEKIT_API_SECRET=project['api_secret'],LIVEKIT_AGENT_NAME='voxraft-voice',
        VOXRAFT_VOICE_TRANSPORT='livekit',VOXRAFT_SPEECH_MODE='gnani',
        VOXRAFT_LIVEKIT_MUTATIONS='1')
    backend_env=dict(common,VOXRAFT_ENV='development',STATIC_DIR=str(ROOT/'dist'),
        BOLCANVAS_DB_PATH=str(db),AUTH_SECRET_KEY=secrets.token_hex(32))
    worker_env=dict(common,GNANI_API_KEY=gnani,GNANI_STT_LANGUAGE='en-IN',
        VOXRAFT_M3_SMOKE_REPLAY_ONCE='1')
    backend_log=(output/'backend.log').open('w');worker_log=(output/'worker.log').open('w')
    browser_error=(output/'browser.stderr.log').open('w')
    for path in ('backend.log','worker.log','browser.stderr.log'):(output/path).chmod(0o600)
    backend=worker=browser=None
    browser_events=[];sid=None;ticket_seen_at=None;hard_hit=False
    started=time.monotonic()
    def overdue(_sig,_frame):raise TimeoutError('overall M3 smoke cap exceeded')
    signal.signal(signal.SIGALRM,overdue);signal.alarm(OVERALL_SECONDS)
    try:
        backend=subprocess.Popen([str(ROOT/'backend/.venv/bin/uvicorn'),'main:app','--host','127.0.0.1','--port',str(port)],
            cwd=ROOT/'backend',env=backend_env,stdout=backend_log,stderr=subprocess.STDOUT)
        for _ in range(60):
            try:
                if httpx.get(base+'/api/health',timeout=.5).status_code==200:break
            except httpx.HTTPError:pass
            time.sleep(.2)
        else:raise RuntimeError('backend startup failed')
        worker=subprocess.Popen([str(ROOT/'voice_agent/.venv/bin/python'),'worker.py','start'],
            cwd=ROOT/'voice_agent',env=worker_env,stdout=worker_log,stderr=subprocess.STDOUT)
        browser=subprocess.Popen([shutil.which('node'),str(ROOT/'evals/livekit/m3_mutation_smoke.mjs'),base],
            cwd=ROOT,env=dict(os.environ,PLAYWRIGHT_CORE_DIR=os.environ['PLAYWRIGHT_CORE_DIR']),
            stdout=subprocess.PIPE,stderr=browser_error,text=True,bufsize=1)
        while True:
            row,count=db_session(db)
            if count>1:raise RuntimeError('more than one Cloud session was provisioned')
            if row and ticket_seen_at is None:
                sid=row['id'];ticket_seen_at=time.monotonic()
            if ticket_seen_at and time.monotonic()-ticket_seen_at>ROOM_HARD_SECONDS:
                hard_hit=True;raise TimeoutError('room hard cap reached')
            if browser.poll() is not None:
                remaining=browser.stdout.read()
                for line in remaining.splitlines():
                    try:browser_events.append(json.loads(line))
                    except json.JSONDecodeError:pass
                break
            ready,_,_=select.select([browser.stdout],[],[],.25)
            if ready:
                line=browser.stdout.readline()
                if line:
                    try:
                        event=json.loads(line);browser_events.append(event)
                        if event.get('event')=='ready':print('ready project isolated; room timer active',flush=True)
                    except json.JSONDecodeError:pass
        if browser.returncode!=0 or not browser_events or browser_events[-1].get('event')!='complete':
            reason=browser_events[-1].get('error') if browser_events else 'browser produced no result'
            raise RuntimeError(f'browser smoke failed: {reason}')
        if browser_events[-1].get('capFired'):
            hard_hit=True;raise TimeoutError('browser room hard cap fired')
    finally:
        signal.alarm(0)
        if browser and browser.poll() is None:browser.kill();browser.wait(timeout=5)
        row,count=db_session(db)
        if row:sid=row['id']
        cloud_before=None;emergency=False
        if sid:
            try:
                cloud_before=asyncio.run(cloud_room(project,sid))
                if cloud_before:
                    asyncio.run(delete_cloud_room(project,sid));emergency=True
            except Exception as exc:
                print('cloud cleanup error type',type(exc).__name__,flush=True)
        for proc in (worker,backend):
            if proc and proc.poll() is None:
                proc.terminate()
                try:proc.wait(timeout=5)
                except subprocess.TimeoutExpired:proc.kill();proc.wait(timeout=5)
        backend_log.close();worker_log.close();browser_error.close()
        worker_values=json_log(output/'worker.log')
        row,count=db_session(db)
        leases=lease_count(db) if db.exists() else None
        cloud_after=asyncio.run(cloud_room(project,sid)) if sid else None
        result=browser_events[-1] if browser_events else {}
        report=build_acceptance_report(
            result=result,
            worker_values=worker_values,
            session_row=row,
            session_count=count,
            leases=leases,
            cloud_after=cloud_after,
            emergency=emergency,
            hard_hit=hard_hit,
            started_elapsed=time.monotonic()-started,
            sid=sid,
        )
        report_path=output/'report.json';report_path.write_text(json.dumps(report,indent=2));report_path.chmod(0o600)
        print(json.dumps({key:report[key] for key in ('status','acceptanceErrors','hardCapFired','roomSeconds','participantSecondsUpperBound',
            'workerAudioSecondsApprox','workerStreamSummaryPresent','replayChecks','plannerMockCalls','sessionStatus',
            'sessionRows','leases','cloudRoomAfter','emergencyCloudCleanup','elapsedSeconds')}),flush=True)
        print('private_report',report_path,flush=True)

if __name__=='__main__':
    main()
