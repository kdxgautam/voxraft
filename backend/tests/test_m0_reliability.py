"""M0 reliability and security regression tests (see docs/livekit/reliability-audit.md).

Tests without a marker pin safeguards that exist today and must survive the LiveKit migration.
Tests marked xfail(strict=True) reproduce a confirmed gap. When a milestone fixes the gap the
strict marker turns the unexpected pass into a failure, which is the cue to remove the marker
and update the audit entry.
"""
import asyncio
import sys
import time
from pathlib import Path

import jwt
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import auth
import voice_stream as relay
from main import app

PROJECT = {'format': 'bolcanvas-project', 'version': 2, 'scene': {'nodes': [{'id': 'a', 'label': 'Private block'}]}, 'logs': [], 'latest': ''}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv('BOLCANVAS_DB_PATH', str(tmp_path / 'm0.sqlite3'))
    monkeypatch.setenv('AUTH_SECRET_KEY', 'test-secret-' * 8)
    for name in ('DATABASE_URL', 'DATABASE_URL_UNPOOLED', 'GNANI_API_KEY', 'OPENAI_API_KEY', 'STATIC_DIR'):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


def sign_up(client, email):
    response = client.post('/api/auth/sign-up', json={'email': email, 'password': 'correct-horse-battery'})
    assert response.status_code == 201
    return response.json()['user']['id']


# --- Existing safeguards -------------------------------------------------------------------------

def test_projects_http_cross_account_isolation(env):
    with TestClient(app) as owner, TestClient(app) as other:
        sign_up(owner, 'owner@example.com')
        sign_up(other, 'other@example.com')
        project_id = owner.post('/api/projects', json={'name': 'Owner diagram', 'project': PROJECT}).json()['id']
        token = owner.post(f'/api/projects/{project_id}/share').json()['token']
        base = f'/api/projects/{project_id}'
        assert other.get(base).status_code == 404
        assert other.put(base, json={'project': {**PROJECT, 'latest': 'tampered'}}).status_code == 404
        assert other.patch(base, json={'name': 'stolen'}).status_code == 404
        assert other.delete(base).status_code == 404
        assert other.get(f'{base}/share').status_code == 404
        assert other.post(f'{base}/share').status_code == 404
        assert other.delete(f'{base}/share').status_code == 404
        assert project_id not in [item['id'] for item in other.get('/api/projects').json()['projects']]
        assert owner.get(base).json()['project']['latest'] == ''
        assert owner.get(f'{base}/share').json()['token'] == token


def test_share_view_is_anonymous_read_only_and_minimal(env):
    with TestClient(app) as owner, TestClient(app) as anonymous:
        sign_up(owner, 'owner@example.com')
        project_id = owner.post('/api/projects', json={'name': 'Shared', 'project': {**PROJECT, 'logs': [{'text': 'private spoken command'}], 'latest': 'private'}}).json()['id']
        token = owner.post(f'/api/projects/{project_id}/share').json()['token']
        shared = anonymous.get(f'/api/shared/{token}')
        assert shared.status_code == 200
        assert set(shared.json()) == {'name', 'updated_at', 'diagram', 'files'}
        assert set(shared.json()['diagram']) == {'nodes', 'edges', 'containers', 'extras'}
        assert 'private spoken command' not in shared.text
        assert anonymous.get('/api/shared/not-a-valid-token').status_code == 404
        assert anonymous.put(f'/api/projects/{project_id}', json={'project': PROJECT}).status_code == 401
        owner.delete(f'/api/projects/{project_id}/share')
        assert anonymous.get(f'/api/shared/{token}').status_code == 404


def test_expired_revoked_and_mis_scoped_sessions_are_rejected(env):
    with TestClient(app) as client:
        user_id = sign_up(client, 'member@example.com')
        assert client.get('/api/auth/me').status_code == 200
        cookie = client.cookies.get('bolcanvas_session')
        claims = jwt.decode(cookie, options={'verify_signature': False})
        with auth.connect() as db:
            db.execute('UPDATE sessions SET expires_at = ? WHERE id = ?', (int(time.time()) - 5, claims['jti']))
        assert client.get('/api/auth/me').status_code == 401
        with TestClient(app) as wrong_audience:
            forged = jwt.encode({**claims, 'aud': 'someone-else'}, auth.secret_key(), algorithm='HS256')
            wrong_audience.cookies.set('bolcanvas_session', forged)
            assert wrong_audience.get('/api/auth/me').status_code == 401
        with TestClient(app) as unsigned:
            unsigned.cookies.set('bolcanvas_session', jwt.encode(claims, key='', algorithm='none'))
            assert unsigned.get('/api/auth/me').status_code == 401
        assert user_id == claims['sub']


def test_voice_websocket_requires_session_and_allowed_origin(env, monkeypatch):
    constructed = []
    monkeypatch.setattr(relay, 'GnaniSTTStreamClient', lambda **kwargs: constructed.append(kwargs))
    monkeypatch.setenv('GNANI_API_KEY', 'sentinel-gnani-key')
    with TestClient(app) as client:
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect('/api/voice/stream', headers={'origin': 'http://localhost:5173'}):
                pass
        sign_up(client, 'voice@example.com')
        with pytest.raises(WebSocketDisconnect) as denied:
            with client.websocket_connect('/api/voice/stream', headers={'origin': 'https://evil.example'}):
                pass
        assert denied.value.code == 1008
        with auth.connect() as db:
            assert db.execute("SELECT count(*) FROM request_limits WHERE key LIKE 'voice-%'").fetchone()[0] == 0
            assert db.execute('SELECT count(*) FROM voice_sessions').fetchone()[0] == 0
    assert constructed == []


# --- Confirmed gaps (strict xfail) ----------------------------------------------------------------

def test_voice_lease_is_released_when_the_socket_dies_early(env, monkeypatch):
    released = []
    monkeypatch.setattr(relay, 'check_rate_limit', lambda *args: None)
    monkeypatch.setattr(relay, 'reserve_voice', lambda *args: (0, 'lease'))
    monkeypatch.setattr(relay, 'release_voice', lambda *args: released.append(args))

    class DeadSocket:
        headers = {'origin': 'http://localhost:5173', 'host': 'localhost:8000'}
        async def accept(self): pass
        async def send_json(self, value): raise RuntimeError('client already gone')
        async def close(self, code=1000): pass

    try:
        asyncio.run(relay.voice_stream(DeadSocket(), {'id': 'u'}))
    except RuntimeError:
        pass
    assert released, 'voice lease stays reserved until it expires (up to 180 s)'


def test_change_password_is_rate_limited(env):
    with TestClient(app) as client:
        sign_up(client, 'member@example.com')
        statuses = [client.post('/api/auth/change-password', json={'current_password': f'wrong-password-{index}', 'new_password': 'brand-new-password'}).status_code for index in range(11)]
        assert statuses[-1] == 429


def test_forwarded_for_cannot_bypass_the_signup_ip_limit(env):
    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware
    proxied = ProxyHeadersMiddleware(app, trusted_hosts=['127.0.0.1'])
    with TestClient(proxied) as client:
        statuses = [client.post('/api/auth/sign-up', json={'email': f'user{index}@example.com', 'password': 'correct-horse-battery'},
                                headers={'x-forwarded-for': f'198.51.100.{index}, 203.0.113.9'}).status_code for index in range(6)]
    assert statuses[-1] == 429, statuses


@pytest.mark.parametrize('path', ['/api/transcribe', '/api/voice/sessions', '/api/plan'])
@pytest.mark.parametrize('cookie', [b'', b'bolcanvas_session=invalid'])
def test_unauthenticated_upload_is_rejected_before_the_body_is_buffered(env, path, cookie):
    async def drive():
        consumed = 0
        remaining = 12
        sent = []
        async def receive():
            nonlocal consumed, remaining
            if not remaining:
                return {'type': 'http.disconnect'}
            remaining -= 1
            consumed += 1_000_000
            return {'type': 'http.request', 'body': b'x' * 1_000_000, 'more_body': bool(remaining)}
        async def send(message): sent.append(message)
        scope = {'type': 'http', 'asgi': {'version': '3.0'}, 'http_version': '1.1', 'method': 'POST', 'path': path,
                 'raw_path': path.encode(), 'query_string': b'', 'root_path': '', 'scheme': 'http', 'client': ('203.0.113.9', 1),
                 'server': ('testserver', 80), 'headers': [(b'cookie', cookie), (b'host', b'testserver'), (b'content-type', b'multipart/form-data; boundary=x')]}
        await app(scope, receive, send)
        assert sent[0]["status"] == 401
        return consumed
    assert asyncio.run(drive()) < 128_000


def test_production_boot_requires_a_database_url(env, monkeypatch):
    monkeypatch.setenv('STATIC_DIR', str(env))
    with pytest.raises(RuntimeError):
        auth.init_db()


@pytest.mark.parametrize('trust', ['*', '127.0.0.1, *', '0.0.0.0/0', '::/0'])
def test_reject_wildcard_proxy_trust(env, monkeypatch, trust):
    monkeypatch.setenv('FORWARDED_ALLOW_IPS', trust)
    with pytest.raises(RuntimeError, match='reverse proxies'):
        auth.init_db()


def test_managed_runtime_cannot_enable_local_sqlite(env, monkeypatch):
    monkeypatch.setenv('K_SERVICE', 'voxraft')
    monkeypatch.setenv('VOXRAFT_ENV', 'development')
    with pytest.raises(RuntimeError, match='DATABASE_URL'):
        auth.init_db()
