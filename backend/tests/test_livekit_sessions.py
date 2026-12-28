"""Real cookie authentication, SQLite, SDK request construction and JWTs. No Cloud I/O."""
import asyncio
from contextlib import closing
from pathlib import Path
import sys
import time
from unittest.mock import AsyncMock
from uuid import uuid4

import jwt
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import auth
import livekit_sessions as lk
from main import app

PATH = '/api/voice/sessions'
SECRET = 'isolated-test-secret' * 3


def sign_up(client, name):
    result = client.post('/api/auth/sign-up', json={'email': f'{name}@example.org', 'password': 'test-password-1234'})
    assert result.status_code == 201
    return result.json()['user']['id']


@pytest.fixture
def session(tmp_path, monkeypatch):
    for name in ['DATABASE_URL', 'DATABASE_URL_UNPOOLED', 'STATIC_DIR']:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('BOLCANVAS_DB_PATH', str(tmp_path/'accounts.sqlite3'))
    monkeypatch.setenv('VOXRAFT_VOICE_TRANSPORT', 'livekit')
    monkeypatch.setenv('LIVEKIT_URL', 'wss://test.livekit.cloud')
    monkeypatch.setenv('LIVEKIT_API_KEY', 'test-key')
    monkeypatch.setenv('LIVEKIT_API_SECRET', SECRET)
    monkeypatch.delenv('LIVEKIT_AGENT_NAME', raising=False)
    cloud = AsyncMock()
    cloud.__aenter__.return_value = cloud
    monkeypatch.setattr(lk.api, 'LiveKitAPI', lambda: cloud)
    with TestClient(app) as client:
        uid = sign_up(client, 'owner')
        project = auth.create_project({'project': {'format':'bolcanvas-project','version':2,'scene': {'nodes': [{'id':'a'}]}}}, {'id':uid})
        yield client, cloud, {'projectId':project['id'], 'requestId':str(uuid4())}, uid


def count_leases():
    with closing(auth.connect()) as db:
        return auth.execute(db, 'SELECT COUNT(*) n FROM voice_sessions').fetchone()['n']


def test_legacy_default_and_fail_closed(monkeypatch):
    monkeypatch.delenv('VOXRAFT_VOICE_TRANSPORT', raising=False)
    monkeypatch.delenv('LIVEKIT_API_SECRET', raising=False)
    assert lk.config() == {'transport':'legacy', 'speechMode':'connection', 'mutationEnabled':False}
    monkeypatch.setenv('VOXRAFT_LIVEKIT_MUTATIONS', '1')
    with pytest.raises(RuntimeError, match='require LiveKit Gnani'):
        lk.init_sessions()
    monkeypatch.delenv('VOXRAFT_LIVEKIT_MUTATIONS')
    for mode in ('livekit', 'unknown'):
        monkeypatch.setenv('VOXRAFT_VOICE_TRANSPORT', mode)
        with pytest.raises(RuntimeError):
            lk.init_sessions()


def test_grants_and_idempotent_lifecycle(session):
    client, cloud, body, uid = session
    start = client.post(PATH, json=body)
    assert start.status_code == 200 and start.headers['cache-control'] == 'no-store'
    data = start.json()
    path = PATH + '/' + data['sessionId']
    assert client.post(PATH, json=body).json()['sessionId'] == data['sessionId']
    assert client.post(PATH, json={**body, 'requestId': str(uuid4())}).status_code == 409
    assert client.get(path).json()['status'] == 'active'
    claims = jwt.decode(data['token'], SECRET, algorithms=['HS256'], issuer='test-key')
    assert claims['sub'] == data['identity'] and claims['exp']-claims['nbf'] <= 30
    assert claims['video'] == dict(roomJoin=True, room=data['room'], canPublish=True,
                                  canPublishSources=['microphone'], canPublishData=False,
                                  canSubscribe=False, canUpdateOwnMetadata=False)
    cloud.agent_dispatch.create_dispatch.assert_awaited_once()
    job = cloud.agent_dispatch.create_dispatch.await_args.args[0]
    assert job.room == data['room'] and job.agent_name == 'voxraft-voice'
    info = jwt.decode(job.metadata, SECRET, algorithms=['HS256'], audience='voxraft-worker', issuer='voxraft')
    assert all(data[key] == info[key] for key in ('room','sessionId','identity','agentIdentity'))
    assert info['projectId'] == body['projectId']
    assert uid not in str(data) and SECRET not in str(data)
    with pytest.raises(jwt.InvalidTokenError):
        jwt.decode(data['token'], SECRET+'invalid', algorithms=['HS256'])
    assert count_leases() == 1
    for _ in range(2):
        assert client.delete(path).json()['status'] == 'ended'
    assert count_leases() == 0
    cloud.room.remove_participant.assert_awaited_once()
    cloud.room.delete_room.assert_awaited_once()
    assert client.post(PATH, json=body).status_code == 409


def test_mutation_opt_in_is_bound_to_ticket_and_dispatch(session, monkeypatch):
    client, cloud, body, _ = session
    monkeypatch.setenv('VOXRAFT_SPEECH_MODE', 'gnani')
    monkeypatch.setenv('GNANI_API_KEY', 'offline-test-key')
    monkeypatch.setenv('VOXRAFT_LIVEKIT_MUTATIONS', '1')
    assert client.get('/api/voice/config').json()['mutationEnabled'] is True
    response = client.post(PATH, json=body)
    assert response.status_code == 200
    ticket = response.json()
    assert ticket['mutationEnabled'] is True
    participant = jwt.decode(ticket['token'], SECRET, algorithms=['HS256'], issuer='test-key')
    assert participant['video']['canPublishData'] is True
    job = cloud.agent_dispatch.create_dispatch.await_args.args[0]
    dispatch = jwt.decode(job.metadata, SECRET, algorithms=['HS256'], audience='voxraft-worker', issuer='voxraft')
    assert dispatch['mutationEnabled'] is True
    assert client.delete(PATH + '/' + ticket['sessionId']).status_code == 200


def test_unauthorized_and_cross_account(session):
    client, cloud, body, _ = session
    assert client.post(PATH, json={**body,'room':'forged'}).status_code == 422
    path = PATH + '/' + client.post(PATH, json=body).json()['sessionId']
    client.cookies.clear()
    assert client.post(PATH, json=body).status_code == 401
    sign_up(client, 'other')
    assert client.post(PATH, json=body).status_code == 404
    assert client.get(path).status_code == client.delete(path).status_code == 404
    cloud.room.delete_room.assert_not_awaited()


@pytest.mark.parametrize('failure', ['room','dispatch'])
def test_failed_provision_and_cleanup_retry(session, failure):
    client, cloud, body, _ = session
    call = cloud.room.create_room if failure == 'room' else cloud.agent_dispatch.create_dispatch
    call.side_effect = RuntimeError(SECRET)
    cloud.room.delete_room.side_effect = [TimeoutError(), None]
    result = client.post(PATH, json=body)
    assert result.status_code == 503 and SECRET not in result.text
    asyncio.run(lk.reap())
    assert cloud.room.delete_room.await_count == 2 and count_leases() == 0


@pytest.mark.parametrize('cause', ['logout','heartbeat','expired','project'])
def test_abandoned_sessions(session, cause):
    client, cloud, body, _ = session
    path = PATH + '/' + client.post(PATH, json=body).json()['sessionId']
    if cause == 'logout':
        assert client.post('/api/auth/sign-out').is_success
        assert client.get(path).status_code == 401
    elif cause == 'project':
        assert client.delete('/api/projects/'+body['projectId']).is_success
    else:
        lk._update("UPDATE livekit_sessions SET heartbeat=0" if cause == 'heartbeat'
                   else "UPDATE livekit_sessions SET expires=0,created=0", ())
        assert client.get(path).json()['status'] == 'closing'
    asyncio.run(lk.reap())
    cloud.room.delete_room.assert_awaited_once()
    assert count_leases() == 0


def test_status_heartbeat_renews_active_session_before_sweep(session):
    client, cloud, body, _ = session
    sid = client.post(PATH, json=body).json()['sessionId']
    lk._update('UPDATE livekit_sessions SET heartbeat=? WHERE id=?',
               (int(time.time()) - lk.HEARTBEAT_SECONDS + 2, sid))
    assert client.get(PATH + '/' + sid).json()['status'] == 'active'
    with closing(auth.connect()) as db:
        renewed = auth.execute(db, 'SELECT heartbeat FROM livekit_sessions WHERE id=?', (sid,)).fetchone()['heartbeat']
    assert renewed >= int(time.time()) - 1
    assert sid not in lk._due()
    cloud.room.delete_room.assert_not_awaited()


def test_quota_shared_with_legacy(session):
    client, cloud, body, uid = session
    for _ in range(5):
        auth.check_rate_limit('voice-day:'+uid, 5, 86400)
    assert client.post(PATH,json=body).status_code == 429
    cloud.room.create_room.assert_not_awaited()
    assert count_leases() == 0


def test_join_expiration_and_late_retry(session, monkeypatch):
    from datetime import datetime, timezone
    client, cloud, body, _ = session
    ticket = client.post(PATH, json=body).json()
    claims = jwt.decode(ticket['token'], SECRET, algorithms=['HS256'])
    lk._update('UPDATE livekit_sessions SET created=created-31', ())
    assert client.post(PATH, json=body).status_code == 409
    cloud.agent_dispatch.create_dispatch.assert_awaited_once()

    class ExpiredClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromtimestamp(claims['exp']+1, timezone.utc)

    monkeypatch.setattr(jwt.api_jwt, 'datetime', ExpiredClock)
    with pytest.raises(jwt.ExpiredSignatureError):
        jwt.decode(ticket['token'], SECRET, algorithms=['HS256'])


def test_cookie_revoked_while_dispatching(session):
    client, cloud, body, uid = session
    cloud.agent_dispatch.create_dispatch.side_effect = lambda _: lk._update(
        'DELETE FROM sessions WHERE user_id=?', (uid,))
    assert client.post(PATH, json=body).status_code == 401
    cloud.room.delete_room.assert_awaited_once()
    assert count_leases() == 0


def test_overlapping_start_cannot_dispatch_twice(session):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    client, cloud, body, _ = session
    entered, resume = Event(), Event()

    async def delayed_dispatch(_):
        entered.set()
        assert await asyncio.to_thread(resume.wait, 5)

    cloud.agent_dispatch.create_dispatch.side_effect = delayed_dispatch
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(client.post, PATH, json=body)
        try:
            assert entered.wait(5)
            assert client.post(PATH, json=body).status_code == 409
            assert count_leases() == 1
        finally:
            resume.set()
        data = first.result().json()
    cloud.agent_dispatch.create_dispatch.assert_awaited_once()
    assert client.delete(PATH+'/'+data['sessionId']).json()['status'] == 'ended'
    assert count_leases() == 0


def test_secret_free_config_and_origin_policy(session):
    client, cloud, body, _ = session
    assert client.get('/api/voice/config').json() == {'transport':'livekit', 'speechMode':'connection', 'mutationEnabled':False}
    assert client.post(PATH, json=body, headers={'origin':'https://other.invalid'}).status_code == 403
    assert client.post(PATH, json={**body, 'projectId':'p'*17000}).status_code == 413
    cloud.room.create_room.assert_not_awaited()


def test_shadow_route_is_scoped_and_observational(session):
    client, cloud, body, uid = session
    ticket = client.post(PATH, json=body).json()
    payload = {'sessionId': ticket['sessionId'], 'projectId': body['projectId'],
               'turnId': str(uuid4()), 'text': 'Add Redis', 'sequence': 1}
    before = dict(auth.project_row(body['projectId'], uid))
    result = client.post('/api/voice/shadow', json=payload)
    assert result.status_code == 200
    assert result.json() == {'route': 'deterministic_candidate', 'potentialCommand': True,
                             'eligibleForDeterministicParser': True, 'requiresPlanner': False,
                             'reason': 'parser_match'}
    assert dict(auth.project_row(body['projectId'], uid)) == before
    assert client.post('/api/voice/shadow', json={**payload, 'text': 'Move the'}).json()['route'] == 'clarification'
    assert client.post('/api/voice/shadow', json={**payload, 'text': 'Do not delete Redis'}).json()['route'] == 'rejected'
    assert client.post('/api/voice/shadow', json={**payload, 'projectId': str(uuid4())}).status_code == 404
    assert client.post('/api/voice/shadow', json={**payload, 'unknown': 'x'}).status_code == 422
    cloud.agent_dispatch.create_dispatch.assert_awaited_once()
    client.delete(PATH+'/'+ticket['sessionId'])


def test_dispatch_secret_overrides_livekit_api_secret(session, monkeypatch):
    client, cloud, body, _ = session
    alt_secret = 'dedicated-dispatch-signing-secret-' * 2
    monkeypatch.setenv('VOXRAFT_DISPATCH_SECRET', alt_secret)
    ticket = client.post(PATH, json=body).json()
    job = cloud.agent_dispatch.create_dispatch.await_args.args[0]
    info = jwt.decode(job.metadata, alt_secret, algorithms=['HS256'], audience='voxraft-worker', issuer='voxraft')
    assert info['sessionId'] == ticket['sessionId']
    with pytest.raises(jwt.InvalidSignatureError):
        jwt.decode(job.metadata, SECRET, algorithms=['HS256'], audience='voxraft-worker', issuer='voxraft')
    client.delete(PATH + '/' + ticket['sessionId'])
