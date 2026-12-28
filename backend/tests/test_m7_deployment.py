"""M7 deployment hardening & readiness regression tests (offline, zero external calls)."""
from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import subprocess
import sys
import threading
import time

import jwt
import pytest
from fastapi.testclient import TestClient

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import auth  # noqa: E402
import main as backend_main  # noqa: E402
from main import app  # noqa: E402


@pytest.fixture
def m7_env(tmp_path, monkeypatch):
    monkeypatch.setenv('BOLCANVAS_DB_PATH', str(tmp_path / 'm7.sqlite3'))
    monkeypatch.setenv('AUTH_SECRET_KEY', 'm7-auth-secret-key-' * 4)
    for var in (
        'DATABASE_URL',
        'DATABASE_URL_UNPOOLED',
        'STATIC_DIR',
        'K_SERVICE',
        'VOXRAFT_ENV',
        'GNANI_MOCK_TRANSCRIPT',
        'VOXRAFT_ARGON2_CONCURRENCY',
        'VOICE_ALLOWED_ORIGINS',
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv('VOXRAFT_VOICE_TRANSPORT', 'legacy')
    auth._hash_sem = None
    auth.init_db()
    return tmp_path


def test_rel03_argon2_concurrency_bounds_and_validation(m7_env, monkeypatch):
    assert auth.argon2_concurrency() == 4
    for bad in ('0', '17', 'abc', '-1'):
        monkeypatch.setenv('VOXRAFT_ARGON2_CONCURRENCY', bad)
        with pytest.raises(RuntimeError, match='VOXRAFT_ARGON2_CONCURRENCY'):
            auth.init_db()

    monkeypatch.setenv('VOXRAFT_ARGON2_CONCURRENCY', '2')
    auth._hash_sem = None
    active = 0
    peak = 0
    lock = threading.Lock()

    class SlowHasher:
        def hash(self, pw: str) -> str:
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            time.sleep(0.05)
            with lock:
                active -= 1
            return f'hashed:{pw}'

        def verify(self, pw: str, digest: str) -> bool:
            return digest == f'hashed:{pw}'

    monkeypatch.setattr(auth, '_passwords', SlowHasher())
    threads = [threading.Thread(target=auth._hash_password, args=(f'pw-{i}',)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert peak == 2


def test_rel05_incremental_legacy_migration_skips_migrated_rows(m7_env, monkeypatch):
    with closing(auth.connect()) as db, db:
        auth.execute(
            db,
            'INSERT INTO users (id, email, password_hash, created_at) VALUES (?, ?, ?, ?)',
            ('legacy-u1', 'legacy@example.test', 'hash', 1),
        )
        legacy_body = json.dumps({
            'format': 'bolcanvas-project',
            'version': 2,
            'scene': {'context': {'purpose': 'Old Arch'}, 'nodes': []},
        })
        auth.execute(
            db,
            'INSERT INTO projects (user_id, body, updated_at) VALUES (?, ?, ?)',
            ('legacy-u1', legacy_body, 100),
        )

    # First run migrates the row.
    auth.init_db()
    with closing(auth.connect()) as db:
        row = auth.execute(db, 'SELECT name FROM diagram_projects WHERE id = ?', ('legacy-u1',)).fetchone()
        assert row and row['name'] == 'Old Arch'

    # Second run must skip already-migrated rows (zero json.loads calls).
    calls = 0
    real_loads = json.loads

    def counting_loads(*args, **kwargs):
        nonlocal calls
        calls += 1
        return real_loads(*args, **kwargs)

    monkeypatch.setattr(auth.json, 'loads', counting_loads)
    auth.init_db()
    assert calls == 0


def test_sec07_session_cap_prunes_oldest_sessions(m7_env, monkeypatch):
    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware
    clock = [int(time.time())]
    monkeypatch.setattr(auth.time, 'time', lambda: clock[0])
    proxied = ProxyHeadersMiddleware(app, trusted_hosts=['testclient', '127.0.0.1'])
    with TestClient(proxied) as client:
        res = client.post(
            '/api/auth/sign-up',
            json={'email': 'cap@example.test', 'password': 'strong-password-2026'},
            headers={'x-forwarded-for': '203.0.113.1'},
        )
        assert res.status_code == 201
        tokens = [client.cookies.get('bolcanvas_session')]
        for i in range(11):
            clock[0] += 1
            r = client.post(
                '/api/auth/sign-in',
                json={'email': 'cap@example.test', 'password': 'strong-password-2026'},
                headers={'x-forwarded-for': f'203.0.113.{i + 2}'},
            )
            assert r.status_code == 200
            tokens.append(client.cookies.get('bolcanvas_session'))

    with closing(auth.connect()) as db:
        count = auth.execute(db, 'SELECT COUNT(*) AS n FROM sessions').fetchone()['n']
    assert count == auth.MAX_SESSIONS_PER_USER

    # Oldest 2 tokens must be revoked; newest token must stay valid.
    with TestClient(app) as old_client:
        old_client.cookies.set(auth.COOKIE, tokens[0])
        assert old_client.get('/api/auth/me').status_code == 401
        old_client.cookies.set(auth.COOKIE, tokens[1])
        assert old_client.get('/api/auth/me').status_code == 401
    with TestClient(app) as new_client:
        new_client.cookies.set(auth.COOKIE, tokens[-1])
        assert new_client.get('/api/auth/me').status_code == 200
    assert jwt.decode(tokens[-1], options={'verify_signature': False})['jti']


def test_sec08_shared_endpoint_headers_and_rate_limit(m7_env):
    with TestClient(app) as owner:
        assert owner.post('/api/auth/sign-up', json={'email': 'sh@example.test', 'password': 'strong-password-2026'}).status_code == 201
        pid = owner.post(
            '/api/projects',
            json={'name': 'ShareTest', 'project': {'format': 'bolcanvas-project', 'version': 2, 'scene': {'nodes': []}}},
        ).json()['id']
        token = owner.post(f'/api/projects/{pid}/share').json()['token']

    with TestClient(app) as anon:
        first = anon.get(f'/api/shared/{token}')
        assert first.status_code == 200
        assert first.headers.get('cache-control') == 'private, no-store'
        assert first.headers.get('x-robots-tag') == 'noindex, nofollow'
        last_status = 200
        for _ in range(120):
            last_status = anon.get(f'/api/shared/{token}').status_code
        assert last_status == 429


def test_sec09_production_rejects_localhost_origin_and_hardens_csp(m7_env):
    env = {
        **{k: v for k, v in __import__('os').environ.items() if k in ('PATH', 'HOME')},
        'VOXRAFT_ENV': 'production',
        'STATIC_DIR': str(m7_env),
        'AUTH_SECRET_KEY': 'prod-test-secret-' * 4,
        'DATABASE_URL': 'postgresql://example.invalid/voxraft',
        'VOICE_ALLOWED_ORIGINS': 'https://voxraft.example',
    }
    res = subprocess.run(
        [
            sys.executable,
            '-c',
            (
                'import main\n'
                'assert "http://localhost:5173" not in main._allowed_origins()\n'
                'assert "http://127.0.0.1:5173" not in main._allowed_origins()\n'
                'assert main._allowed_origins() == ["https://voxraft.example"]\n'
                'from fastapi.testclient import TestClient\n'
                'client = TestClient(main.app, base_url="https://voxraft.example")\n'
                'r_bad = client.post("/api/auth/sign-in", json={"email":"a@b.test","password":"x"}, headers={"origin":"http://localhost:5173"})\n'
                'assert r_bad.status_code == 403, r_bad.status_code\n'
                'csp = r_bad.headers["content-security-policy"]\n'
                'for directive in ("base-uri \'self\'", "object-src \'none\'", "form-action \'self\'", "frame-ancestors \'none\'"):\n'
                '    assert directive in csp, csp\n'
            ),
        ],
        cwd=BACKEND,
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert res.returncode == 0, res.stderr


def test_ready_endpoint_reports_backend_and_transport(m7_env, monkeypatch):
    with TestClient(app) as client:
        r = client.get('/api/ready')
        assert r.status_code == 200
        assert r.json() == {'status': 'ok', 'database': 'sqlite', 'voiceTransport': 'legacy'}

        def broken_db():
            raise RuntimeError('db down')

        monkeypatch.setattr(auth, 'check_db_ready', broken_db)
        r_down = client.get('/api/ready')
        assert r_down.status_code == 503
        assert 'db down' not in r_down.text
