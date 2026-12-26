"""M5.1, M5.2, and M5.8 offline regression tests (cleanup reconciliation, pooling, SEC-06, PG SQL audit)."""
from __future__ import annotations

import ast
import asyncio
from contextlib import closing
from pathlib import Path
import re
import sys
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import auth  # noqa: E402
import livekit_sessions as lk  # noqa: E402
from main import app  # noqa: E402

SECRET = 'm5-isolated-test-secret' * 3


@pytest.fixture
def env(tmp_path, monkeypatch):
    for name in ('DATABASE_URL', 'DATABASE_URL_UNPOOLED', 'STATIC_DIR'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('BOLCANVAS_DB_PATH', str(tmp_path / 'm5.sqlite3'))
    monkeypatch.setenv('VOXRAFT_VOICE_TRANSPORT', 'livekit')
    monkeypatch.setenv('LIVEKIT_URL', 'wss://test.livekit.cloud')
    monkeypatch.setenv('LIVEKIT_API_KEY', 'test-key')
    monkeypatch.setenv('LIVEKIT_API_SECRET', SECRET)
    monkeypatch.setenv('VOXRAFT_LIVEKIT_API_TIMEOUT_SECONDS', '1.0')
    monkeypatch.setenv('VOXRAFT_LIVEKIT_CLEANUP_ATTEMPTS', '3')
    monkeypatch.setenv('VOXRAFT_LIVEKIT_CLEANUP_BACKOFF_MS', '10')
    monkeypatch.setenv('VOXRAFT_LIVEKIT_FORCE_IPV4', '0')
    lk._active_cleanups.clear()
    with TestClient(app) as client:
        yield client
    lk._active_cleanups.clear()


def _sign_up(client, name='owner'):
    res = client.post('/api/auth/sign-up', json={'email': f'{name}@example.org', 'password': 'test-password-1234'})
    assert res.status_code == 201
    return res.json()['user']['id']


def _seed_session(uid: str, project_id: str, *, status='active', created_offset=0, expires_offset=120, heartbeat_offset=0):
    sid = str(uuid4())
    now = int(time.time())
    slot, token = auth.reserve_voice(uid)
    with closing(auth.connect()) as db, db:
        auth.execute(
            db,
            """INSERT INTO livekit_sessions (id, user_id, project_id, request_id, created, expires, heartbeat, status, slot, lease, failed)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)""",
            (sid, uid, project_id, str(uuid4()), now + created_offset, now + expires_offset, now + heartbeat_offset, status, slot, token),
        )
    return sid


def _row(sid: str):
    with closing(auth.connect()) as db:
        return dict(auth.execute(db, 'SELECT * FROM livekit_sessions WHERE id=?', (sid,)).fetchone())


def _lease_count():
    with closing(auth.connect()) as db:
        return auth.execute(db, 'SELECT COUNT(*) AS n FROM voice_sessions').fetchone()['n']


def test_m4_cleanup_timeout_is_retried_verified_absent_and_releases_lease(env, monkeypatch):
    uid = _sign_up(env)
    project = auth.create_project({'project': {'format': 'bolcanvas-project', 'version': 2, 'scene': {'nodes': []}}}, {'id': uid})
    sid = _seed_session(uid, project['id'], status='active')

    attempts = {'count': 0, 'listed': 0}

    class RoomStub:
        async def remove_participant(self, _req):
            attempts['count'] += 1
            if attempts['count'] == 1:
                raise TimeoutError('simulated 6s timeout from M4 Room 1')

        async def delete_room(self, _req):
            return None

        async def list_rooms(self, _req):
            attempts['listed'] += 1
            return SimpleNamespace(rooms=[])

    class ClientStub:
        room = RoomStub()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

    monkeypatch.setattr(lk.api, 'LiveKitAPI', lambda **_: ClientStub())
    asyncio.run(lk._close(sid))
    assert attempts['count'] == 2
    assert attempts['listed'] == 1
    assert _row(sid)['status'] == 'ended'
    assert _row(sid)['lease'] is None
    assert _lease_count() == 0


def test_room_still_present_retries_and_exhaustion_reconciles_on_next_reap(env, monkeypatch):
    uid = _sign_up(env)
    project = auth.create_project({'project': {'format': 'bolcanvas-project', 'version': 2, 'scene': {'nodes': []}}}, {'id': uid})
    sid = _seed_session(uid, project['id'], status='active')
    state = {'lists': 0}

    class RoomStub:
        async def remove_participant(self, _req):
            return None

        async def delete_room(self, _req):
            return None

        async def list_rooms(self, _req):
            state['lists'] += 1
            # Still present for the first 3 attempts (exhausts first _close); absent on sweep 4.
            return SimpleNamespace(rooms=[object()] if state['lists'] <= 3 else [])

    class ClientStub:
        room = RoomStub()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

    monkeypatch.setattr(lk.api, 'LiveKitAPI', lambda **_: ClientStub())
    asyncio.run(lk._close(sid))
    assert _row(sid)['status'] == 'closing'
    assert _lease_count() == 1
    assert state['lists'] == 3

    reconciled = asyncio.run(lk.reap())
    assert reconciled == 1
    assert state['lists'] == 4
    assert _row(sid)['status'] == 'ended'
    assert _lease_count() == 0


def test_concurrent_close_deduplicates_external_cleanup(env, monkeypatch):
    uid = _sign_up(env)
    project = auth.create_project({'project': {'format': 'bolcanvas-project', 'version': 2, 'scene': {'nodes': []}}}, {'id': uid})
    sid = _seed_session(uid, project['id'], status='active')
    calls = {'remove': 0}

    class RoomStub:
        async def remove_participant(self, _req):
            calls['remove'] += 1
            await asyncio.sleep(0.05)

        async def delete_room(self, _req):
            return None

        async def list_rooms(self, _req):
            return SimpleNamespace(rooms=[])

    class ClientStub:
        room = RoomStub()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

    monkeypatch.setattr(lk.api, 'LiveKitAPI', lambda **_: ClientStub())

    async def scenario():
        await asyncio.gather(lk._close(sid), lk._close(sid), lk._close(sid))

    asyncio.run(scenario())
    assert calls['remove'] == 1
    assert _row(sid)['status'] == 'ended'
    assert _lease_count() == 0


def test_reconcile_startup_recovers_closing_expired_and_orphaned_leases(env, monkeypatch):
    uid = _sign_up(env)
    project = auth.create_project({'project': {'format': 'bolcanvas-project', 'version': 2, 'scene': {'nodes': []}}}, {'id': uid})
    s_closing = _seed_session(uid, project['id'], status='closing', expires_offset=-5)
    # Seed an orphaned expired lease directly with no livekit_sessions row.
    with closing(auth.connect()) as db, db:
        auth.execute(db, 'INSERT INTO voice_sessions (user_id, slot, token, expires_at) VALUES (?, 9, ?, ?)',
                     (uid, 'orphan-tok', int(time.time()) - 10))
    assert _lease_count() == 2

    cloud = AsyncMock()
    cloud.__aenter__.return_value = cloud
    cloud.room.list_rooms = AsyncMock(return_value=SimpleNamespace(rooms=[]))
    monkeypatch.setattr(lk.api, 'LiveKitAPI', lambda **_: cloud)

    count = asyncio.run(lk.reconcile_startup())
    assert count == 1
    assert _row(s_closing)['status'] == 'ended'
    assert _lease_count() == 0


def test_shared_http_session_reused_and_closed(env):
    async def scenario():
        s1 = lk._get_http_session()
        s2 = lk._get_http_session()
        assert s1 is s2
        assert not s1.closed
        await lk.close_http_client()
        assert s1.closed

    asyncio.run(scenario())


@pytest.mark.parametrize(
    'key,value',
    [
        ('VOXRAFT_LIVEKIT_API_TIMEOUT_SECONDS', '0.5'),
        ('VOXRAFT_LIVEKIT_API_TIMEOUT_SECONDS', '99'),
        ('VOXRAFT_LIVEKIT_CLEANUP_ATTEMPTS', '0'),
        ('VOXRAFT_LIVEKIT_CLEANUP_ATTEMPTS', '9'),
        ('VOXRAFT_LIVEKIT_CLEANUP_BACKOFF_MS', '-1'),
        ('VOXRAFT_LIVEKIT_FORCE_IPV4', 'yes'),
    ],
)
def test_livekit_cleanup_and_network_config_validation(monkeypatch, key, value):
    monkeypatch.setenv('VOXRAFT_VOICE_TRANSPORT', 'livekit')
    monkeypatch.setenv(key, value)
    with pytest.raises(RuntimeError):
        lk.init_sessions()


def test_sec06_change_password_rate_limits_user_and_ip(env):
    _sign_up(env, 'sec06')
    statuses = [
        env.post('/api/auth/change-password', json={'current_password': f'wrong-pass-{i}', 'new_password': 'new-valid-password-1'}).status_code
        for i in range(11)
    ]
    assert statuses[:10] == [401] * 10
    assert statuses[10] == 429
    # Even the valid password is blocked once the account limit is hit.
    blocked = env.post('/api/auth/change-password', json={'current_password': 'test-password-1234', 'new_password': 'new-valid-password-2'})
    assert blocked.status_code == 429


def test_livekit_sessions_sql_is_postgresql_compatible():
    source = (BACKEND / 'livekit_sessions.py').read_text()
    tree = ast.parse(source)
    sql_literals = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            val = node.value.strip()
            if re.match(r'^(?:SELECT|INSERT|UPDATE|DELETE|CREATE)\b', val, re.I):
                sql_literals.append(val)
    assert len(sql_literals) >= 8
    forbidden = ('INSERT OR', 'AUTOINCREMENT', 'DATETIME(', 'STRFTIME(', 'INTEGER PRIMARY KEY')
    for sql in sql_literals:
        upper = sql.upper()
        for bad in forbidden:
            assert bad not in upper, f'SQLite-only construct {bad!r} found in: {sql}'
