"""Approved, capped Cloud smoke for a CLI-configured isolated LiveKit project.

Run with backend/.venv/bin/python evals/livekit/cloud_smoke.py PROJECT_NAME.
The worker has no speech or model providers. The browser uses a fake microphone.
"""
import asyncio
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
from livekit.protocol import models

ROOT=Path(__file__).resolve().parents[2]
CONFIG=Path.home()/'.livekit/cli-config.yaml'
if len(sys.argv)!=2:
    raise SystemExit('Usage: python evals/livekit/cloud_smoke.py PROJECT_NAME')
if not os.environ.get('PLAYWRIGHT_CORE_DIR') or not shutil.which('node'):
    raise SystemExit('Set PLAYWRIGHT_CORE_DIR and install Node before running the smoke')
project_name=sys.argv[1]
project=next(p for p in yaml.safe_load(CONFIG.read_text())['projects'] if p['name']==project_name)
port_socket=socket.socket()
port_socket.bind(('127.0.0.1',0))
port=port_socket.getsockname()[1]
port_socket.close()
base=f'http://127.0.0.1:{port}'
env={k:os.environ[k] for k in ('PATH','HOME') if k in os.environ}
env.update(LIVEKIT_URL=project['url'],LIVEKIT_API_KEY=project['api_key'],
           LIVEKIT_API_SECRET=project['api_secret'],LIVEKIT_AGENT_NAME='voxraft-voice')
worker_env=dict(env)
start=time.monotonic()
def cap_exceeded(_signum,_frame):
    raise TimeoutError('Cloud smoke reached its 170-second local cap')
signal.signal(signal.SIGALRM,cap_exceeded)
signal.alarm(170)
log_dir=Path(tempfile.mkdtemp(prefix='voxraft-m1-cloud-'))
db=log_dir/'smoke.sqlite3'
backend_env=dict(env, AUTH_SECRET_KEY=secrets.token_hex(32),
                 VOXRAFT_VOICE_TRANSPORT='livekit',VOXRAFT_ENV='development',
                 STATIC_DIR=str(ROOT/'dist'),BOLCANVAS_DB_PATH=str(db))
backend_log=open(log_dir/'backend.log','w')
worker_log=open(log_dir/'worker.log','w')
backend=None
worker=None
browser=None
sid=None

def elapsed(): return round(time.monotonic()-start,2)
def line(timeout):
    ready,_,_=select.select([browser.stdout],[],[],timeout)
    return json.loads(browser.stdout.readline()) if ready else None
def row():
    if not db.exists(): return None
    with sqlite3.connect(db) as conn:
        conn.row_factory=sqlite3.Row
        try:
            item=conn.execute('select * from livekit_sessions order by created desc limit 1').fetchone()
        except sqlite3.OperationalError:return None
        return dict(item) if item else None

async def cloud_state(room):
    async with api.LiveKitAPI(url=project['url'],api_key=project['api_key'],api_secret=project['api_secret']) as client:
        rooms=await client.room.list_rooms(api.ListRoomsRequest(names=[room]))
        if not rooms.rooms:return {'exists':False,'participants':[]}
        participants=await client.room.list_participants(api.ListParticipantsRequest(room=room))
        return {'exists':True,'participants':[{'identity':p.identity,'joinedAt':p.joined_at,
                'kind':models.ParticipantInfo.Kind.Name(p.kind) if hasattr(models.ParticipantInfo,'Kind') else str(p.kind),
                'tracks':[models.TrackSource.Name(t.source) for t in p.tracks]}
                for p in participants.participants]}

try:
    backend=subprocess.Popen([str(ROOT/'backend/.venv/bin/uvicorn'),'main:app','--host','127.0.0.1','--port',str(port)],
        cwd=ROOT/'backend',env=backend_env,stdout=backend_log,stderr=subprocess.STDOUT)
    for _ in range(60):
        try:
            if httpx.get(base+'/api/health',timeout=0.5).status_code==200:break
        except Exception:pass
        time.sleep(0.2)
    else:raise RuntimeError('backend failed startup')
    worker=subprocess.Popen([str(ROOT/'voice_agent/.venv/bin/python'),'worker.py','start'],
        cwd=ROOT/'voice_agent',env=worker_env,stdout=worker_log,stderr=subprocess.STDOUT)
    browser=subprocess.Popen([shutil.which('node'),str(ROOT/'evals/livekit/cloud_smoke.mjs'),base],
        cwd=ROOT,env=dict(os.environ,PLAYWRIGHT_CORE_DIR=os.environ['PLAYWRIGHT_CORE_DIR']),
        stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,bufsize=1)
    event=line(75)
    if not event:raise RuntimeError('browser readiness timeout')
    print('browser',event['event'],'elapsed_s',elapsed(),'events',event.get('events',[]),flush=True)
    if event['event']!='ready':raise RuntimeError('browser did not reach worker readiness')
    info=row()
    if not info:raise RuntimeError('session row missing')
    sid=info['id']
    print('db status',info['status'],'lease',bool(info['lease']),'remaining_s',info['expires']-int(time.time()),flush=True)
    state=asyncio.run(cloud_state('vx-'+sid))
    print('cloud during',state,flush=True)
    browser.stdin.write('\n');browser.stdin.flush()
    event=line(20)
    print('browser end',event,flush=True)
    if not event or event['event']!='disconnected':raise RuntimeError('browser disconnect failed')
    for _ in range(20):
        info=row()
        if info and info['status']=='ended':break
        time.sleep(0.5)
    state=asyncio.run(cloud_state('vx-'+sid))
    with sqlite3.connect(db) as conn:
        leases=conn.execute('select count(*) from voice_sessions').fetchone()[0]
    print('db final',info['status'],'leases',leases,'cloud after',state,'elapsed_s',elapsed(),flush=True)
    if not info or info['status']!='ended' or leases or state['exists']:
        raise RuntimeError('Cloud room, local lease or session remained after disconnect')
finally:
    signal.alarm(0)
    if browser and browser.poll() is None:browser.kill()
    if sid:
        try:
            state=asyncio.run(cloud_state('vx-'+sid))
            if state['exists']:
                async def cleanup():
                    async with api.LiveKitAPI(url=project['url'],api_key=project['api_key'],api_secret=project['api_secret']) as client:
                        await client.room.delete_room(api.DeleteRoomRequest(room='vx-'+sid))
                asyncio.run(cleanup())
                print('emergency cleanup performed',flush=True)
        except Exception as exc:print('emergency cleanup error type',type(exc).__name__,flush=True)
    for proc in (worker,backend):
        if proc and proc.poll() is None:
            proc.terminate()
            try:proc.wait(timeout=5)
            except subprocess.TimeoutExpired:proc.kill()
    backend_log.close();worker_log.close()
    print('log_dir',log_dir,flush=True)
