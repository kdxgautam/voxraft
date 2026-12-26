"""M6 release-candidate security & reliability hardening tests (offline, zero external calls)."""
from __future__ import annotations

import asyncio
from contextlib import closing
import json
import logging
from pathlib import Path
import sys
import time

import httpx
import pytest
from fastapi.testclient import TestClient
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import auth  # noqa: E402
import livekit_sessions as lk  # noqa: E402
import main as backend_main  # noqa: E402
from main import app  # noqa: E402


@pytest.fixture
def m6_env(tmp_path, monkeypatch):
    monkeypatch.setenv('BOLCANVAS_DB_PATH', str(tmp_path / 'm6.sqlite3'))
    monkeypatch.setenv('AUTH_SECRET_KEY', 'm6-auth-secret-key-' * 4)
    for var in (
        'DATABASE_URL',
        'DATABASE_URL_UNPOOLED',
        'STATIC_DIR',
        'K_SERVICE',
        'VOXRAFT_ENV',
        'GNANI_MOCK_TRANSCRIPT',
        'GNANI_API_KEY',
        'OPENAI_API_KEY',
        'LIVEKIT_URL',
        'LIVEKIT_API_KEY',
        'LIVEKIT_API_SECRET',
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv('VOXRAFT_VOICE_TRANSPORT', 'legacy')
    auth.init_db()
    return tmp_path


def _sign_up(client: TestClient, email: str, headers: dict[str, str] | None = None) -> str:
    res = client.post(
        '/api/auth/sign-up',
        json={'email': email, 'password': 'm6-strong-password-2026'},
        headers=headers,
    )
    assert res.status_code == 201, res.text
    return res.json()['user']['id']


def test_c9_sentinel_secrets_never_leak_across_error_paths_logs_or_dist(m6_env, monkeypatch, caplog):
    sentinels = {
        'GNANI_API_KEY': 'SENTINEL_GNANI_KEY_9F8E7D6C5B4A',
        'OPENAI_API_KEY': 'SENTINEL_OPENAI_KEY_1A2B3C4D5E6F',
        'LIVEKIT_API_KEY': 'SENTINEL_LIVEKIT_KEY_7G8H9I0J1K2L',
        'LIVEKIT_API_SECRET': 'SENTINEL_LIVEKIT_SECRET_3M4N5O6P7Q8R9S0T1U2V',
        'AUTH_SECRET_KEY': 'SENTINEL_AUTH_SECRET_5W6X7Y8Z9A0B1C2D3E4F',
    }
    for k, v in sentinels.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv('VOXRAFT_VOICE_TRANSPORT', 'livekit')
    monkeypatch.setenv('LIVEKIT_URL', 'wss://sentinel-test.livekit.cloud')

    class ExplodingPlanner:
        def __init__(self):
            self.calls = 0

        async def post(self, url, **kwargs):
            self.calls += 1
            if self.calls == 1:
                raise httpx.ConnectError(f'boom leaking {sentinels["OPENAI_API_KEY"]}')
            return httpx.Response(
                500,
                text=f'upstream failed with {sentinels["OPENAI_API_KEY"]}',
                request=httpx.Request('POST', url),
            )

    prev = getattr(backend_main.app.state, 'planner_client', None)
    monkeypatch.setattr(backend_main.app.state, 'planner_client', ExplodingPlanner(), raising=False)

    caplog.set_level(logging.INFO, logger='uvicorn.error')
    responses = []
    try:
        with TestClient(app) as client:
            responses.append(client.get('/api/health'))
            responses.append(client.get('/api/auth/me'))  # 401
            responses.append(client.post('/api/plan', json={'text': 'Add Redis'}))  # 401
            _sign_up(client, 'sentinel@example.test')
            responses.append(
                client.put('/api/project', json={'project': {}}, headers={'origin': 'https://evil.example'})  # 403
            )
            responses.append(
                client.post('/api/plan', content=b'x' * 3_500_001, headers={'content-type': 'application/json'})  # 413
            )
            responses.append(
                client.post(
                    '/api/plan',
                    json={
                        'text': 'Could you carefully rearrange the dependencies for better flow?',
                        'diagram_context': {'type': 'architecture', 'purpose': ''},
                    },
                )  # 502 ConnectError
            )
            responses.append(
                client.post(
                    '/api/plan',
                    json={
                        'text': 'Could you carefully rearrange the dependencies for better flow?',
                        'diagram_context': {'type': 'architecture', 'purpose': ''},
                    },
                )  # 502 HTTP 500
            )
            responses.append(client.get('/api/shared/' + ('A' * 43)))  # 404
            # Trigger 503/502 on voice session creation without real LiveKit Cloud.
            monkeypatch.setattr(
                lk,
                '_provision',
                lambda _row: asyncio.sleep(0, result=None) if False else (_ for _ in ()).throw(RuntimeError(sentinels['LIVEKIT_API_SECRET'])),
            )
            proj = client.post(
                '/api/projects',
                json={'name': 'S', 'project': {'format': 'bolcanvas-project', 'version': 2, 'scene': {'nodes': []}}},
            )
            pid = proj.json()['id']
            responses.append(
                client.post('/api/voice/sessions', json={'projectId': pid, 'requestId': '00000000-0000-4000-8000-000000000001'})
            )
    finally:
        if prev is not None:
            backend_main.app.state.planner_client = prev

    for resp in responses:
        hdr_blob = json.dumps(dict(resp.headers))
        for name, val in sentinels.items():
            assert val not in resp.text, f'{name} leaked in response body ({resp.status_code})'
            assert val not in hdr_blob, f'{name} leaked in response headers ({resp.status_code})'

    log_blob = '\n'.join(rec.getMessage() for rec in caplog.records)
    for name, val in sentinels.items():
        assert val not in log_blob, f'{name} leaked in uvicorn.error logs'

    dist_dir = REPO / 'dist'
    if dist_dir.is_dir():
        for asset in dist_dir.rglob('*'):
            if asset.is_file() and asset.suffix in ('.js', '.css', '.html', '.json'):
                text = asset.read_text(errors='replace')
                for name, val in sentinels.items():
                    assert val not in text, f'{name} leaked in dist/{asset.relative_to(dist_dir)}'


def test_sec03_signin_lockout_is_ip_bound_and_global_quota_preserves_user_bucket(m6_env):
    proxied = ProxyHeadersMiddleware(app, trusted_hosts=['testclient', '127.0.0.1'])
    with TestClient(proxied) as client:
        uid = _sign_up(client, 'victim@example.test', headers={'x-forwarded-for': '203.0.113.5'})
        client.post('/api/auth/sign-out')

        # Attacker IP triggers 10 failed logins against victim's email -> 11th is 429 for attacker IP only.
        for i in range(10):
            r = client.post(
                '/api/auth/sign-in',
                json={'email': 'victim@example.test', 'password': f'wrong-{i}'},
                headers={'x-forwarded-for': '198.51.100.99'},
            )
            assert r.status_code == 401
        r_blocked = client.post(
            '/api/auth/sign-in',
            json={'email': 'victim@example.test', 'password': 'wrong-final'},
            headers={'x-forwarded-for': '198.51.100.99'},
        )
        assert r_blocked.status_code == 429

        # Victim on their own IP is NOT locked out.
        r_victim = client.post(
            '/api/auth/sign-in',
            json={'email': 'victim@example.test', 'password': 'm6-strong-password-2026'},
            headers={'x-forwarded-for': '203.0.113.5'},
        )
        assert r_victim.status_code == 200

    # Exhaust global AI daily bucket -> user bucket must NOT be created or incremented.
    now = int(time.time())
    with closing(auth.connect()) as db, db:
        auth.execute(db, 'INSERT INTO request_limits (key, window_start, count) VALUES (?, ?, ?)', ('ai-day:global', now, 200))
    with pytest.raises(auth.HTTPException) as exc:
        backend_main.ai_quota({'id': uid})
    assert exc.value.status_code == 429
    with closing(auth.connect()) as db:
        assert auth.execute(db, 'SELECT count FROM request_limits WHERE key = ?', (f'ai-day:{uid}',)).fetchone() is None

    # Exhaust global transcription bucket -> user bucket must NOT be created.
    with closing(auth.connect()) as db, db:
        auth.execute(db, 'INSERT INTO request_limits (key, window_start, count) VALUES (?, ?, ?)', ('transcribe:global', now, 300))
    with pytest.raises(auth.HTTPException) as exc2:
        backend_main.transcription_quota({'id': uid})
    assert exc2.value.status_code == 429
    with closing(auth.connect()) as db:
        assert auth.execute(db, 'SELECT count FROM request_limits WHERE key = ?', (f'transcribe:{uid}',)).fetchone() is None

    # Exhaust global voice-start bucket -> LiveKit claim must NOT consume user's voice-day bucket.
    with closing(auth.connect()) as db, db:
        auth.execute(db, 'INSERT INTO request_limits (key, window_start, count) VALUES (?, ?, ?)', ('voice-start:global', now, 60))
    lk.init_sessions()
    # Test direct global-first guard inside voice_stream too.
    import voice_stream as vs
    class FakeWS:
        headers = {'origin': 'http://localhost:5173', 'host': 'localhost:8000'}
        sent = []
        closed = False
        async def accept(self): pass
        async def send_json(self, val): self.sent.append(val)
        async def close(self, code=1000): self.closed = True
    ws = FakeWS()
    asyncio.run(vs.voice_stream(ws, {'id': uid}))
    assert ws.closed is True and ws.sent and ws.sent[0]['type'] == 'limit'
    with closing(auth.connect()) as db:
        assert auth.execute(db, 'SELECT count FROM request_limits WHERE key = ?', (f'voice-day:{uid}',)).fetchone() is None


def test_rel11_structured_error_logs_request_id_and_share_token_redaction(m6_env, caplog):
    caplog.set_level(logging.WARNING, logger='uvicorn.error')
    secret_token = 'T' * 43
    with TestClient(app) as client:
        r_ok = client.get('/api/health')
        assert r_ok.status_code == 200
        assert len(r_ok.headers.get('X-Request-Id', '')) == 16

        r_401 = client.get('/api/auth/me')
        assert r_401.status_code == 401
        assert len(r_401.headers.get('X-Request-Id', '')) == 16

        # Redaction helper handles both API and SPA share URLs.
        assert backend_main._redact_log_path(f'/api/shared/{secret_token}') == '/api/shared/[redacted]'
        assert backend_main._redact_log_path(f'/share/{secret_token}') == '/share/[redacted]'
        assert secret_token not in backend_main._redact_log_path(f'/api/shared/{secret_token}')

        _sign_up(client, 'logcheck@example.test')
        r_403 = client.put('/api/project', json={'project': {}}, headers={'origin': 'https://evil.example'})
        assert r_403.status_code == 403
        r_413 = client.post('/api/plan', content=b'x' * 3_500_001, headers={'content-type': 'application/json'})
        assert r_413.status_code == 413

    events = []
    for rec in caplog.records:
        msg = rec.getMessage()
        assert secret_token not in msg
        if msg.startswith('{'):
            payload = json.loads(msg)
            if payload.get('event') == 'http.error':
                events.append(payload)
    statuses = {e['status'] for e in events}
    assert {401, 403, 413}.issubset(statuses)
    for ev in events:
        assert set(ev.keys()) == {'event', 'requestId', 'method', 'path', 'status', 'durationMs'}


def test_sec10_production_rejects_gnani_mock_transcript(m6_env, monkeypatch):
    monkeypatch.setenv('STATIC_DIR', str(m6_env))
    monkeypatch.setenv('DATABASE_URL', 'postgresql://example.invalid/db')
    monkeypatch.setenv('GNANI_MOCK_TRANSCRIPT', 'Add Redis')
    with pytest.raises(RuntimeError, match='GNANI_MOCK_TRANSCRIPT'):
        auth.init_db()

    monkeypatch.setenv('VOXRAFT_ENV', 'development')
    monkeypatch.delenv('DATABASE_URL', raising=False)
    auth.init_db()


def test_rel06_auth_schema_uses_bigint_timestamps():
    src = Path(auth.__file__).read_text()
    for col in ('created_at', 'expires_at', 'updated_at', 'window_start'):
        assert f'{col} BIGINT NOT NULL' in src
        assert f'{col} INTEGER NOT NULL' not in src


def test_r5_offline_concurrent_plan_load_200_commands(m6_env):
    async def run_load():
        user = {'id': 'r5-user'}
        cmds = ['Add Frontend', 'Add API Gateway', 'Add Redis', 'Connect Frontend to Redis', 'Undo']
        t0 = time.perf_counter()

        async def one(i: int):
            s = time.perf_counter()
            req = backend_main.PlanRequest(
                text=cmds[i % len(cmds)],
                diagram_context={'type': 'architecture', 'purpose': ''},
            )
            res = await backend_main.plan(req, user=user)
            assert res.get('mode') == 'fallback' and res.get('actions')
            return (time.perf_counter() - s) * 1000.0

        durations = await asyncio.gather(*(one(i) for i in range(200)))
        total_ms = (time.perf_counter() - t0) * 1000.0
        assert len(durations) == 200
        assert max(durations) < 100.0, f'event-loop stall {max(durations):.1f}ms >= 100ms'
        assert total_ms < 5000.0

    asyncio.run(run_load())
