"""M5.1 worker startup configuration tests (no Cloud I/O)."""
from __future__ import annotations

import pytest

import worker


def test_worker_single_peer_connection_parsing(monkeypatch):
    monkeypatch.delenv('VOXRAFT_WORKER_SINGLE_PEER_CONNECTION', raising=False)
    assert worker.worker_single_peer_connection() is None
    monkeypatch.setenv('VOXRAFT_WORKER_SINGLE_PEER_CONNECTION', 'true')
    assert worker.worker_single_peer_connection() is True
    monkeypatch.setenv('VOXRAFT_WORKER_SINGLE_PEER_CONNECTION', 'false')
    assert worker.worker_single_peer_connection() is False
    monkeypatch.setenv('VOXRAFT_WORKER_SINGLE_PEER_CONNECTION', 'maybe')
    with pytest.raises(ValueError):
        worker.worker_single_peer_connection()
