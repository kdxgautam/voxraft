"""Offline tests for the M5.1/M5.2 bounded Cloud startup & cleanup verification suite."""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import m5_cloud_startup_cleanup_verify as mod  # noqa: E402


def test_startup_abba_schedule_and_caps():
    sched = mod.build_startup_abba_schedule()
    assert [x['arm'] for x in sched] == ['baseline', 'optimized', 'optimized', 'baseline']
    assert sched[0]['env']['VOXRAFT_LIVEKIT_POOL_HTTP'] == '0'
    assert sched[1]['env']['VOXRAFT_LIVEKIT_POOL_HTTP'] == '1'
    assert sched[1]['env']['VOXRAFT_LIVEKIT_FORCE_IPV4'] == '1'
    assert sched[1]['env']['VOXRAFT_WORKER_SINGLE_PEER_CONNECTION'] == 'false'


def test_strict_no_emergency_delete_gate():
    summary = mod.summarize_startup_cleanup([
        {'arm': 'baseline', 'roomProvisionMs': 6800, 'dispatchMs': 90, 'roomConnectMs': 6000, 'workerReadyMs': 23000, 'roomSeconds': 24, 'sessionStatus': 'ended', 'leases': 0, 'cloudRoomAfter': False, 'emergencyCloudCleanup': False},
        {'arm': 'optimized', 'roomProvisionMs': 220, 'dispatchMs': 85, 'roomConnectMs': 4100, 'workerReadyMs': 12500, 'roomSeconds': 18, 'sessionStatus': 'ended', 'leases': 0, 'cloudRoomAfter': False, 'emergencyCloudCleanup': False},
    ])
    assert summary['capsOk'] is True
    assert summary['cleanupAllWithoutEmergencyPassed'] is True

    bad = mod.summarize_startup_cleanup([
        {'arm': 'optimized', 'roomProvisionMs': 220, 'roomSeconds': 18, 'sessionStatus': 'closing', 'leases': 1, 'cloudRoomAfter': False, 'emergencyCloudCleanup': True},
    ])
    assert bad['cleanupAllWithoutEmergencyPassed'] is False
