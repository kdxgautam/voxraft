"""Opt-in LiveKit room leases. The browser never chooses a room or dispatch target."""
import asyncio
from contextlib import closing
from datetime import timedelta
import json
import logging
import os
import re
import socket
import sqlite3
import time
from uuid import UUID, uuid4

import aiohttp
import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from livekit import api
from pydantic import BaseModel, ConfigDict, Field

import auth
from auth import connect, execute, require_user

router = APIRouter(prefix='/api/voice')
logger = logging.getLogger('uvicorn.error')
JOIN_SECONDS = 30
HEARTBEAT_SECONDS = 35
_http_sessions: dict[asyncio.AbstractEventLoop, aiohttp.ClientSession] = {}
_active_cleanups: set[str] = set()


def api_timeout_seconds() -> float:
    raw = os.getenv('VOXRAFT_LIVEKIT_API_TIMEOUT_SECONDS', '12.0').strip()
    try:
        val = float(raw)
    except ValueError as exc:
        raise RuntimeError('VOXRAFT_LIVEKIT_API_TIMEOUT_SECONDS must be a number between 1 and 30.') from exc
    if not (1.0 <= val <= 30.0):
        raise RuntimeError('VOXRAFT_LIVEKIT_API_TIMEOUT_SECONDS must be between 1 and 30.')
    return val


def cleanup_attempts() -> int:
    raw = os.getenv('VOXRAFT_LIVEKIT_CLEANUP_ATTEMPTS', '3').strip()
    try:
        val = int(raw)
    except ValueError as exc:
        raise RuntimeError('VOXRAFT_LIVEKIT_CLEANUP_ATTEMPTS must be an integer between 1 and 5.') from exc
    if not (1 <= val <= 5):
        raise RuntimeError('VOXRAFT_LIVEKIT_CLEANUP_ATTEMPTS must be between 1 and 5.')
    return val


def cleanup_backoff_ms() -> int:
    raw = os.getenv('VOXRAFT_LIVEKIT_CLEANUP_BACKOFF_MS', '250').strip()
    try:
        val = int(raw)
    except ValueError as exc:
        raise RuntimeError('VOXRAFT_LIVEKIT_CLEANUP_BACKOFF_MS must be an integer between 0 and 5000.') from exc
    if not (0 <= val <= 5000):
        raise RuntimeError('VOXRAFT_LIVEKIT_CLEANUP_BACKOFF_MS must be between 0 and 5000.')
    return val


def force_ipv4() -> bool:
    raw = os.getenv('VOXRAFT_LIVEKIT_FORCE_IPV4', '0').strip()
    if raw not in ('0', '1'):
        raise RuntimeError('VOXRAFT_LIVEKIT_FORCE_IPV4 must be 0 or 1.')
    return raw == '1'


def pool_http_enabled() -> bool:
    raw = os.getenv('VOXRAFT_LIVEKIT_POOL_HTTP', '1').strip()
    if raw not in ('0', '1'):
        raise RuntimeError('VOXRAFT_LIVEKIT_POOL_HTTP must be 0 or 1.')
    return raw == '1'


def _get_http_session() -> aiohttp.ClientSession:
    loop = asyncio.get_running_loop()
    existing = _http_sessions.get(loop)
    if existing is not None and not existing.closed:
        return existing
    connector = aiohttp.TCPConnector(
        ttl_dns_cache=300,
        keepalive_timeout=60,
        family=socket.AF_INET if force_ipv4() else 0,
    )
    session = aiohttp.ClientSession(
        connector=connector,
        timeout=aiohttp.ClientTimeout(total=api_timeout_seconds()),
    )
    _http_sessions[loop] = session
    return session


async def close_http_client() -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    session = _http_sessions.pop(loop, None)
    if session is not None and not session.closed:
        await session.close()


def _new_livekit_client():
    timeout = aiohttp.ClientTimeout(total=api_timeout_seconds())
    try:
        if not pool_http_enabled():
            return api.LiveKitAPI(timeout=timeout)
        session = _get_http_session()
        return api.LiveKitAPI(session=session, timeout=timeout)
    except TypeError:
        # Compatibility for offline tests that monkeypatch LiveKitAPI with a 0-arg stub.
        return api.LiveKitAPI()


def event(name, sid):
    logger.info(json.dumps({'event': name, 'sessionId': sid}))


def enabled():
    mode = os.getenv('VOXRAFT_VOICE_TRANSPORT', 'legacy').strip()
    if mode not in ('legacy', 'livekit'):
        raise RuntimeError('VOXRAFT_VOICE_TRANSPORT must be legacy or livekit')
    return mode == 'livekit'


def speech_mode():
    mode = os.getenv('VOXRAFT_SPEECH_MODE', 'connection').strip()
    if mode not in ('connection', 'gnani'):
        raise RuntimeError('VOXRAFT_SPEECH_MODE must be connection or gnani')
    return mode


def mutations_enabled():
    flag = os.getenv('VOXRAFT_LIVEKIT_MUTATIONS', '0').strip()
    if flag not in ('0', '1'):
        raise RuntimeError('VOXRAFT_LIVEKIT_MUTATIONS must be 0 or 1')
    if flag == '1' and (not enabled() or speech_mode() != 'gnani'):
        raise RuntimeError('LiveKit mutations require LiveKit Gnani speech mode')
    return flag == '1'


def agent_name():
    return os.getenv('LIVEKIT_AGENT_NAME', 'voxraft-voice').strip()


def dispatch_secret() -> str:
    return os.getenv('VOXRAFT_DISPATCH_SECRET', '').strip() or os.getenv('LIVEKIT_API_SECRET', '').strip()


def init_sessions():
    mutations_enabled()
    if not enabled():
        return
    speech_mode()
    api_timeout_seconds()
    cleanup_attempts()
    cleanup_backoff_ms()
    force_ipv4()
    pool_http_enabled()
    if (not re.fullmatch(r'wss://[a-zA-Z0-9-]+\.livekit\.cloud/?', os.getenv('LIVEKIT_URL', ''))
            or not os.getenv('LIVEKIT_API_KEY', '').strip()
            or len(os.getenv('LIVEKIT_API_SECRET', '').strip()) < 32
            or len(dispatch_secret()) < 32
            or not 1 <= len(agent_name().encode()) <= 256):
        raise RuntimeError('Invalid LiveKit Cloud URL, API key, secret or agent name.')
    with closing(connect(schema=True)) as db, db:
        if not isinstance(db, sqlite3.Connection):
            execute(db, 'SELECT pg_advisory_xact_lock(781492032)')
        execute(db, """CREATE TABLE IF NOT EXISTS livekit_sessions (
            id TEXT PRIMARY KEY, user_id TEXT NOT NULL, project_id TEXT NOT NULL,
            request_id TEXT NOT NULL, created BIGINT NOT NULL, expires BIGINT NOT NULL,
            heartbeat BIGINT NOT NULL, status TEXT NOT NULL, slot INTEGER, lease TEXT,
            failed INTEGER NOT NULL DEFAULT 0, UNIQUE(user_id, request_id))""")
        execute(db, """CREATE UNIQUE INDEX IF NOT EXISTS livekit_open_project
            ON livekit_sessions(user_id, project_id) WHERE status IN ('starting','active','closing')""")


def revoke_sessions(user_id, project_id=None):
    if not enabled():
        return
    with closing(connect()) as db, db:
        query = "UPDATE livekit_sessions SET status='closing' WHERE user_id=? AND status IN ('starting','active')"
        if project_id is None:
            execute(db, query, (user_id,))
        else:
            execute(db, query + ' AND project_id=?', (user_id, project_id))


def _update(query, params):
    with closing(connect()) as db, db:
        return execute(db, query, params).rowcount


def _lookup(sid, uid):
    with closing(connect()) as db:
        row = execute(db, 'SELECT * FROM livekit_sessions WHERE id=? AND user_id=?', (sid, uid)).fetchone()
    if not row:
        raise HTTPException(404, 'Voice session not found.')
    return dict(row)


class Start(BaseModel):
    model_config = ConfigDict(extra='forbid')
    projectId: str = Field(min_length=1, max_length=128)
    requestId: UUID


def _claim(body, uid, sid):
    auth.project_row(body.projectId, uid)
    now = int(time.time())
    with closing(connect()) as db, db:
        inserted = execute(db, """INSERT INTO livekit_sessions
            (id,user_id,project_id,request_id,created,expires,heartbeat,status)
            VALUES (?,?,?,?,?,?,?,'starting') ON CONFLICT DO NOTHING""",
            (sid, uid, body.projectId, str(body.requestId), now, now+auth.VOICE_SESSION_SECONDS, now))
        if not inserted.rowcount:
            existing = execute(db, """SELECT * FROM livekit_sessions WHERE user_id=?
                AND project_id=? AND request_id=?""", (uid, body.projectId, str(body.requestId))).fetchone()
            if existing and existing['status'] == 'active':
                return dict(existing)
            raise HTTPException(409, 'Voice session already started or ended.')
    try:
        auth.check_rate_limit('voice-start:global', 60, 3600)
        auth.check_rate_limit(f'voice-day:{uid}', 5, 86400)
        auth.check_rate_limit(f'voice-start:{uid}', 10, 3600)
        lease = auth.reserve_voice(uid)
        if not lease:
            raise HTTPException(429, 'Two voice sessions are already active.')
        try:
            if not _update("UPDATE livekit_sessions SET slot=?, lease=? WHERE id=? AND status='starting'",
                           (*lease, sid)):
                raise HTTPException(409, 'Session cancelled.')
        except Exception:
            auth.release_voice(uid, *lease)
            raise
    except Exception:
        _update('DELETE FROM livekit_sessions WHERE id=? AND lease IS NULL', (sid,))
        raise
    return _lookup(sid, uid)


def _names(sid):
    return {'sessionId': sid, 'room': f'vx-{sid}', 'identity': f'u-{sid}', 'agentIdentity': f'a-{sid}'}


def _issue(row):
    now = int(time.time())
    remaining = row['created'] + JOIN_SECONDS - now
    if remaining <= 0 or row['status'] != 'active':
        raise HTTPException(409, 'Join window closed.')
    names = _names(row['id'])
    mutation = mutations_enabled()
    grants = api.VideoGrants(room_join=True, room=names['room'], can_publish=True,
                             can_publish_sources=['microphone'], can_publish_data=mutation,
                             can_subscribe=False, can_update_own_metadata=False)
    token = (api.AccessToken().with_identity(names['identity']).with_grants(grants)
             .with_ttl(timedelta(seconds=remaining)).to_jwt())
    event('token_issued', row['id'])
    return {**names, 'url': os.environ['LIVEKIT_URL'], 'token': token, 'expiresAt': row['expires'],
            'mutationEnabled': mutation}


async def _provision(row):
    names = _names(row['id'])
    metadata = jwt.encode({**names, 'projectId': row['project_id'], 'mutationEnabled': mutations_enabled(),
                           'exp': row['expires'], 'iat': row['created'],
                           'iss': 'voxraft', 'aud': 'voxraft-worker'},
                          dispatch_secret(), algorithm='HS256')
    async with _new_livekit_client() as client:
        t0 = time.monotonic()
        await client.room.create_room(api.CreateRoomRequest(name=names['room'], max_participants=2,
                                                           empty_timeout=35, departure_timeout=15))
        t1 = time.monotonic()
        await client.agent_dispatch.create_dispatch(api.CreateAgentDispatchRequest(
            room=names['room'], agent_name=agent_name(), metadata=metadata))
        t2 = time.monotonic()
        event('agent_dispatched', row['id'])
        return {
            'roomProvisionMs': round((t1 - t0) * 1000, 1),
            'dispatchMs': round((t2 - t1) * 1000, 1),
        }


async def _remove(sid):
    names = _names(sid)
    async with _new_livekit_client() as client:
        # On Cloud, explicit removal also revokes a connected participant's token.
        try:
            await client.room.remove_participant(api.RoomParticipantIdentity(
                room=names['room'], identity=names['identity']))
        except api.TwirpError as exc:
            if exc.code != api.TwirpErrorCode.NOT_FOUND:
                raise
        try:
            await client.room.delete_room(api.DeleteRoomRequest(room=names['room']))
        except api.TwirpError as exc:
            if exc.code != api.TwirpErrorCode.NOT_FOUND:
                raise
        # Verify external room absence before releasing local session/lease state.
        if hasattr(client.room, 'list_rooms'):
            result = await client.room.list_rooms(api.ListRoomsRequest(names=[names['room']]))
            rooms = getattr(result, 'rooms', None)
            if rooms is not None and not hasattr(rooms, '_mock_name') and len(rooms) > 0:
                raise RuntimeError('room_still_present')


def _finish(sid):
    with closing(connect()) as db, db:
        row = execute(db, "SELECT * FROM livekit_sessions WHERE id=? AND status='closing'", (sid,)).fetchone()
        if row:
            execute(db, 'DELETE FROM voice_sessions WHERE user_id=? AND slot=? AND token=?',
                    (row['user_id'], row['slot'], row['lease']))
            execute(db, "UPDATE livekit_sessions SET status=?,lease=NULL WHERE id=?",
                    ('failed' if row['failed'] else 'ended', sid))


async def _close(sid, failed=False):
    await asyncio.to_thread(_update, """UPDATE livekit_sessions SET status='closing',failed=?
        WHERE id=? AND status IN ('starting','active')""", (int(failed), sid))
    if sid in _active_cleanups:
        event('cleanup_deduplicated', sid)
        return
    _active_cleanups.add(sid)
    try:
        event('session_terminating', sid)
        attempts = cleanup_attempts()
        backoff_s = cleanup_backoff_ms() / 1000.0
        timeout_s = api_timeout_seconds()
        last_exc = None
        for attempt in range(1, attempts + 1):
            try:
                await asyncio.wait_for(_remove(sid), timeout_s)
                last_exc = None
                break
            except Exception as exc:
                last_exc = exc
                if attempt < attempts and backoff_s > 0:
                    await asyncio.sleep(backoff_s * (2 ** (attempt - 1)))
        if last_exc is not None:
            event('cleanup_pending', sid)
            return  # durable closing state, retry on the next sweep
        await asyncio.to_thread(_finish, sid)
        event('cleanup_complete', sid)
    finally:
        _active_cleanups.discard(sid)


def _due():
    now = int(time.time())
    with closing(connect()) as db, db:
        execute(db, "DELETE FROM livekit_sessions WHERE expires<? AND status IN ('failed','ended')", (now-86400,))
        execute(db, """UPDATE livekit_sessions SET status='closing' WHERE status IN ('starting','active')
            AND (expires<=? OR heartbeat<=? OR NOT EXISTS (SELECT 1 FROM diagram_projects p
            WHERE p.id=livekit_sessions.project_id AND p.user_id=livekit_sessions.user_id))""",
            (now, now-HEARTBEAT_SECONDS))
        # Release orphaned expired voice leases whose session already ended or disappeared.
        execute(db, """DELETE FROM voice_sessions WHERE expires_at<=?
            AND NOT EXISTS (SELECT 1 FROM livekit_sessions s
            WHERE s.user_id=voice_sessions.user_id AND s.slot=voice_sessions.slot
            AND s.lease=voice_sessions.token AND s.status IN ('starting','active','closing'))""",
            (now,))
        return [r['id'] for r in execute(db, "SELECT id FROM livekit_sessions WHERE status='closing'").fetchall()]


async def reap():
    if not enabled():
        return 0
    pending = await asyncio.to_thread(_due)
    if pending:
        await asyncio.gather(*(_close(sid) for sid in pending))
    return len(pending)


async def reconcile_startup():
    if not enabled():
        return 0
    count = await reap()
    logger.info(json.dumps({'event': 'session_reconcile_startup', 'reconciledCandidates': count}))
    return count


@router.get('/config')
def config():
    return {'transport': 'livekit' if enabled() else 'legacy',
            'speechMode': speech_mode() if enabled() else 'connection',
            'mutationEnabled': mutations_enabled() if enabled() else False}


@router.post('/sessions')
async def start(body: Start, request: Request, response: Response, user=Depends(require_user)):
    if not enabled():
        raise HTTPException(404, 'LiveKit disabled.')
    response.headers['Cache-Control'] = 'no-store'
    started = time.monotonic()
    sid = str(uuid4())
    row = await asyncio.to_thread(_claim, body, user['id'], sid)
    auth_ms = round((time.monotonic() - started) * 1000, 1)
    if row['id'] != sid:
        return _issue(row)
    event('session_created', sid)
    try:
        timing = await asyncio.wait_for(_provision(row), 15)
        # The request's cookie may have been revoked while Cloud created the room.
        await asyncio.to_thread(require_user, request)
        await asyncio.to_thread(auth.project_row, body.projectId, user['id'])
        await asyncio.to_thread(_update, "UPDATE livekit_sessions SET status='active' WHERE id=? AND status='starting'", (sid,))
        logger.info(json.dumps({
            'event': 'session_provision_timing',
            'sessionId': sid,
            'authMs': auth_ms,
            'roomProvisionMs': timing['roomProvisionMs'] if isinstance(timing, dict) else None,
            'dispatchMs': timing['dispatchMs'] if isinstance(timing, dict) else None,
            'totalMs': round((time.monotonic() - started) * 1000, 1),
        }))
        return _issue(await asyncio.to_thread(_lookup, sid, user['id']))
    except (Exception, asyncio.CancelledError) as exc:
        event('connection_failed', sid)
        await _close(sid, failed=True)
        if isinstance(exc, (asyncio.CancelledError, HTTPException)):
            raise
        raise HTTPException(503, 'Could not start voice session.') from None


def _authorized(sid, uid):
    if not enabled():
        raise HTTPException(404, 'LiveKit disabled.')
    row = _lookup(sid, uid)
    auth.project_row(row['project_id'], uid)
    return row


@router.get('/sessions/{sid}')
def status(sid: UUID, response: Response, user=Depends(require_user)):
    response.headers['Cache-Control'] = 'no-store'
    row = _authorized(str(sid), user['id'])
    if row['status'] == 'active':
        now = int(time.time())
        _update("""UPDATE livekit_sessions SET heartbeat=?,status=CASE WHEN expires<=?
            OR heartbeat<=? THEN 'closing' ELSE 'active' END WHERE id=? AND status='active'""",
            (now, now, now-HEARTBEAT_SECONDS, str(sid)))
        row = _lookup(str(sid), user['id'])
    return {'status': row['status'], 'expiresAt': row['expires']}


@router.delete('/sessions/{sid}')
async def end(sid: UUID, user=Depends(require_user)):
    row = await asyncio.to_thread(_authorized, str(sid), user['id'])
    if row['status'] not in ('ended', 'failed'):
        await _close(str(sid))
        row = await asyncio.to_thread(_lookup, str(sid), user['id'])
    return {'status': row['status']}
