"""M4.8 offline backend tests: startup timing logs and extended lease renewal."""
import json
import logging
from pathlib import Path
import sys
import time
from unittest.mock import AsyncMock
from uuid import uuid4

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import auth
import livekit_sessions as lk
from main import app

SECRET = 'm4-offline-backend-test-secret-' * 2


def test_session_provision_timing_logged_without_secrets(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger='uvicorn.error')
    monkeypatch.delenv('DATABASE_URL', raising=False)
    monkeypatch.delenv('STATIC_DIR', raising=False)
    monkeypatch.setenv('BOLCANVAS_DB_PATH', str(tmp_path / 'm4.sqlite3'))
    monkeypatch.setenv('VOXRAFT_VOICE_TRANSPORT', 'livekit')
    monkeypatch.setenv('LIVEKIT_URL', 'wss://test.livekit.cloud')
    monkeypatch.setenv('LIVEKIT_API_KEY', 'test-key')
    monkeypatch.setenv('LIVEKIT_API_SECRET', SECRET)
    cloud = AsyncMock()
    cloud.__aenter__.return_value = cloud
    monkeypatch.setattr(lk.api, 'LiveKitAPI', lambda: cloud)

    with TestClient(app) as client:
        uid = client.post('/api/auth/sign-up', json={'email': 'm4@example.org', 'password': 'test-password-1234'}).json()['user']['id']
        project = auth.create_project({'project': {'format': 'bolcanvas-project', 'version': 2, 'scene': {'nodes': []}}}, {'id': uid})
        res = client.post('/api/voice/sessions', json={'projectId': project['id'], 'requestId': str(uuid4())})
        assert res.status_code == 200
        sid = res.json()['sessionId']

        # Extended session heartbeat renewal across multiple windows
        for _ in range(3):
            lk._update('UPDATE livekit_sessions SET heartbeat=? WHERE id=?',
                       (int(time.time()) - lk.HEARTBEAT_SECONDS + 5, sid))
            assert client.get(f'/api/voice/sessions/{sid}').json()['status'] == 'active'

        assert client.delete(f'/api/voice/sessions/{sid}').json()['status'] == 'ended'

    timing_logs = []
    for record in caplog.records:
        if 'session_provision_timing' in record.getMessage():
            timing_logs.append(json.loads(record.getMessage()))
    assert len(timing_logs) == 1
    row = timing_logs[0]
    assert set(('authMs', 'roomProvisionMs', 'dispatchMs', 'totalMs')).issubset(row.keys())
    assert all(isinstance(row[k], (int, float)) and row[k] >= 0 for k in ('authMs', 'roomProvisionMs', 'dispatchMs', 'totalMs'))
    assert SECRET not in caplog.text
    assert 'm4@example.org' not in caplog.text
