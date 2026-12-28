"""Isolated PostgreSQL integration tests (skipped unless VOXRAFT_TEST_POSTGRES_URL is set)."""
from __future__ import annotations

import asyncio
from contextlib import closing
from pathlib import Path
import sys
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import os
import pytest
from fastapi.testclient import TestClient

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import auth  # noqa: E402
import livekit_sessions as lk  # noqa: E402
from main import app  # noqa: E402

PG_URL = os.getenv('VOXRAFT_TEST_POSTGRES_URL', '').strip()
pytestmark = pytest.mark.skipif(not PG_URL, reason='VOXRAFT_TEST_POSTGRES_URL is not configured')
SECRET = 'pg-isolated-test-secret' * 3


@pytest.fixture
def pg_env(monkeypatch):
    monkeypatch.setenv('DATABASE_URL', PG_URL)
    monkeypatch.setenv('DATABASE_URL_UNPOOLED', PG_URL)
    monkeypatch.delenv('STATIC_DIR', raising=False)
    monkeypatch.setenv('VOXRAFT_VOICE_TRANSPORT', 'livekit')
    monkeypatch.setenv('LIVEKIT_URL', 'wss://test.livekit.cloud')
    monkeypatch.setenv('LIVEKIT_API_KEY', 'test-key')
    monkeypatch.setenv('LIVEKIT_API_SECRET', SECRET)
    monkeypatch.setenv('VOXRAFT_LIVEKIT_API_TIMEOUT_SECONDS', '2.0')
    monkeypatch.setenv('VOXRAFT_LIVEKIT_CLEANUP_ATTEMPTS', '3')
    monkeypatch.setenv('VOXRAFT_LIVEKIT_CLEANUP_BACKOFF_MS', '10')
    monkeypatch.setenv('VOXRAFT_LIVEKIT_FORCE_IPV4', '0')
    lk._active_cleanups.clear()

    # Reset tables cleanly between tests on the isolated test database.
    auth.init_db()
    lk.init_sessions()
    with closing(auth.connect()) as db, db:
        for tbl in ('livekit_sessions', 'voice_sessions', 'request_limits', 'diagram_shares', 'diagram_projects', 'sessions', 'users'):
            auth.execute(db, f'DELETE FROM {tbl}')

    with TestClient(app) as client:
        yield client
    lk._active_cleanups.clear()


def _sign_up(client, name='pguser'):
    res = client.post('/api/auth/sign-up', json={'email': f'{name}@example.org', 'password': 'test-password-1234'})
    assert res.status_code == 201
    return res.json()['user']['id']


def _seed_session(uid: str, project_id: str, *, status='active', expires_offset=120):
    sid = str(uuid4())
    now = int(time.time())
    slot, token = auth.reserve_voice(uid)
    with closing(auth.connect()) as db, db:
        auth.execute(
            db,
            """INSERT INTO livekit_sessions (id, user_id, project_id, request_id, created, expires, heartbeat, status, slot, lease, failed)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)""",
            (sid, uid, project_id, str(uuid4()), now, now + expires_offset, now, status, slot, token),
        )
    return sid


def _row(sid: str):
    with closing(auth.connect()) as db:
        return dict(auth.execute(db, 'SELECT * FROM livekit_sessions WHERE id=?', (sid,)).fetchone())


def _lease_count():
    with closing(auth.connect()) as db:
        return auth.execute(db, 'SELECT COUNT(*) AS n FROM voice_sessions').fetchone()['n']


def test_pg_schema_auth_sec06_projects_and_share(pg_env):
    uid = _sign_up(pg_env, 'owner')
    assert pg_env.get('/api/auth/me').json()['user']['id'] == uid

    # Project CRUD + share link
    created = pg_env.post('/api/projects', json={'name': 'PG Arch', 'project': {'format': 'bolcanvas-project', 'version': 2, 'scene': {'nodes': [], 'edges': []}}})
    assert created.status_code == 201
    pid = created.json()['id']
    share = pg_env.post(f'/api/projects/{pid}/share')
    assert share.status_code == 200
    token = share.json()['token']
    assert pg_env.get(f'/api/shared/{token}').status_code == 200
    assert pg_env.delete(f'/api/projects/{pid}/share').status_code == 200

    # SEC-06 change-password rate limiting on real PostgreSQL
    statuses = [
        pg_env.post('/api/auth/change-password', json={'current_password': f'wrong-{i}', 'new_password': 'new-password-1234'}).status_code
        for i in range(11)
    ]
    assert statuses[:10] == [401] * 10
    assert statuses[10] == 429


def test_pg_voice_quotas_and_unique_open_project_index(pg_env):
    import psycopg
    uid = _sign_up(pg_env, 'quota')
    pid = auth.create_project({'project': {'format': 'bolcanvas-project', 'version': 2, 'scene': {'nodes': []}}}, {'id': uid})['id']
    s1 = _seed_session(uid, pid, status='active')
    assert _lease_count() == 1

    # Partial unique index must prevent a second open session for the same (user_id, project_id).
    with pytest.raises(psycopg.IntegrityError):
        with closing(auth.connect()) as db, db:
            now = int(time.time())
            auth.execute(
                db,
                """INSERT INTO livekit_sessions (id, user_id, project_id, request_id, created, expires, heartbeat, status, slot, lease, failed)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 'active', 1, 'tok2', 0)""",
                (str(uuid4()), uid, pid, str(uuid4()), now, now + 120, now),
            )
    assert _row(s1)['status'] == 'active'


def test_pg_m52_cleanup_retry_dedup_and_restart_recovery_without_emergency_delete(pg_env, monkeypatch):
    uid = _sign_up(pg_env, 'cleanup')
    p1 = auth.create_project({'project': {'format': 'bolcanvas-project', 'version': 2, 'scene': {'nodes': []}}}, {'id': uid})['id']
    p2 = auth.create_project({'project': {'format': 'bolcanvas-project', 'version': 2, 'scene': {'nodes': []}}}, {'id': uid})['id']
    s1 = _seed_session(uid, p1, status='active')
    state = {'remove_calls': 0, 'list_calls': 0}

    class RoomStub:
        async def remove_participant(self, _req):
            state['remove_calls'] += 1
            if state['remove_calls'] == 1:
                raise TimeoutError('simulated timeout on attempt 1')

        async def delete_room(self, _req):
            return None

        async def list_rooms(self, _req):
            state['list_calls'] += 1
            return SimpleNamespace(rooms=[])

    class ClientStub:
        room = RoomStub()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

    monkeypatch.setattr(lk.api, 'LiveKitAPI', lambda **_: ClientStub())

    # Concurrent close calls deduplicate and recover from first timeout cleanly.
    async def close_concurrent():
        await asyncio.gather(lk._close(s1), lk._close(s1))

    asyncio.run(close_concurrent())
    assert state['remove_calls'] == 2
    assert state['list_calls'] == 1
    assert _row(s1)['status'] == 'ended'
    assert _row(s1)['lease'] is None
    assert _lease_count() == 0

    # Simulated API restart: closing session + orphaned expired lease reconciled automatically.
    s2 = _seed_session(uid, p2, status='closing', expires_offset=-5)
    with closing(auth.connect()) as db, db:
        auth.execute(
            db,
            'INSERT INTO voice_sessions (user_id, slot, token, expires_at) VALUES (?, 9, ?, ?)',
            (uid, 'pg-orphan-tok', int(time.time()) - 10),
        )
    assert _lease_count() == 2
    count = asyncio.run(lk.reconcile_startup())
    assert count == 1
    assert _row(s2)['status'] == 'ended'
    assert _lease_count() == 0


def test_pg_project_limit_concurrent_and_bigint_columns(pg_env):
    from concurrent.futures import ThreadPoolExecutor

    uid = _sign_up(pg_env, 'concurrent_limit')
    expected_bigint = {
        ('users', 'created_at'),
        ('sessions', 'expires_at'),
        ('projects', 'updated_at'),
        ('diagram_projects', 'created_at'),
        ('diagram_projects', 'updated_at'),
        ('diagram_shares', 'created_at'),
        ('request_limits', 'window_start'),
        ('voice_sessions', 'expires_at'),
        ('livekit_sessions', 'created'),
        ('livekit_sessions', 'expires'),
        ('livekit_sessions', 'heartbeat'),
    }
    with closing(auth.connect()) as db:
        rows = auth.execute(
            db,
            """SELECT table_name, column_name, data_type
               FROM information_schema.columns
               WHERE table_schema = current_schema() AND data_type IN ('bigint', 'integer')""",
        ).fetchall()
    types = {(r['table_name'], r['column_name']): r['data_type'] for r in rows}
    for key in expected_bigint:
        assert types.get(key) == 'bigint', f'{key} expected bigint, got {types.get(key)}'

    def try_create(i: int) -> int:
        try:
            auth.create_project(
                {'name': f'P{i}', 'project': {'format': 'bolcanvas-project', 'version': 2, 'scene': {'nodes': []}}},
                {'id': uid},
            )
            return 201
        except auth.HTTPException as exc:
            return exc.status_code

    with ThreadPoolExecutor(max_workers=8) as pool:
        statuses = list(pool.map(try_create, range(16)))
    assert statuses.count(201) == auth.PROJECT_LIMIT
    assert statuses.count(429) == 16 - auth.PROJECT_LIMIT
    with closing(auth.connect()) as db:
        actual = auth.execute(db, 'SELECT COUNT(*) AS n FROM diagram_projects WHERE user_id = ?', (uid,)).fetchone()['n']
    assert actual == auth.PROJECT_LIMIT


def test_pg_concurrent_init_db_advisory_lock(pg_env):
    from concurrent.futures import ThreadPoolExecutor

    def bootstrap(_i: int) -> bool:
        auth.init_db()
        lk.init_sessions()
        return True

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(bootstrap, range(4)))
    assert results == [True, True, True, True]
