"""M4.8 offline worker reliability tests: serial RPC, stream recovery, startup timing, endpointing."""
import asyncio
import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from livekit import rtc
from livekit.agents import stt as stt_events

import turn_detection as td
import worker


def test_turn_detection_trailing_punct_and_bare_correction_lead_in():
    cfg = td.TurnConfig(strategy='adaptive', endpoint_ms=900, complete_endpoint_ms=350, ambiguous_endpoint_ms=900, continuation_ms=4000)

    # Trailing period on incomplete fragment ("Move the.") must await continuation and then drop.
    a = td.TurnAssembler('s', 'p', cfg)
    a.accept_final('s1', 'Move the.', 0)
    assert [e['kind'] for e in a.tick(900)] == ['awaiting_continuation']
    assert a.tick(2500) == []
    dropped = a.tick(4000)
    assert [e['kind'] for e in dropped] == ['turn_dropped']
    assert dropped[0]['reason'] == 'incomplete_fragment'

    # Bare correction lead-in ("No.") must wait and merge with continuation.
    b = td.TurnAssembler('s', 'p', cfg)
    b.accept_final('s1', 'No.', 0)
    assert [e['kind'] for e in b.tick(900)] == ['awaiting_continuation']
    b.accept_final('s2', 'Put it above the API gateway.', 1100)
    assert b.tick(1400) == []  # 300ms < 350ms
    # Wait: combined sentence has 7 words and matches MOVE? Wait "No. Put it above the API gateway." is not a simple pattern so keeps 900ms!
    assert b.tick(1800) == []
    turns = b.tick(2000)
    assert len(turns) == 1 and turns[0]['text'] == 'No. Put it above the API gateway.'


def test_endpointing_strategies_and_config_validation(monkeypatch):
    assert td.is_complete_command('Add Redis.') is True
    assert td.is_complete_command('Undo.') is True
    assert td.is_complete_command('Frontend.') is True
    assert td.is_complete_command('Move the.') is False
    assert td.is_complete_command('No.') is False
    assert td.is_complete_command('Create frontend API gateway, auth service,') is False

    # Short vs adaptive vs vad_adaptive timing
    for strategy, vad_end, expect_ms in [
        ('fixed', False, 900),
        ('short', False, 350),
        ('adaptive', False, 350),
        ('vad_adaptive', True, 250),
    ]:
        cfg = td.TurnConfig(strategy=strategy, endpoint_ms=900, complete_endpoint_ms=350, ambiguous_endpoint_ms=900)
        a = td.TurnAssembler('s', 'p', cfg)
        a.speech_started(0)
        a.accept_final('s1', 'Add Redis.', 100, end_ms=100 if vad_end else None)
        if vad_end:
            a.speech_ended(100)
        assert a.tick(100 + expect_ms - 50) == []
        emitted = a.tick(100 + expect_ms)
        assert len(emitted) == 1 and emitted[0]['kind'] == 'turn'

    monkeypatch.setenv('VOXRAFT_ENDPOINT_STRATEGY', 'unknown_strategy')
    with pytest.raises(ValueError, match='VOXRAFT_ENDPOINT_STRATEGY'):
        worker.endpoint_strategy()
    monkeypatch.delenv('VOXRAFT_ENDPOINT_STRATEGY')
    monkeypatch.setenv('VOXRAFT_WORKER_IDLE_PROCESSES', '9')
    with pytest.raises(ValueError, match='VOXRAFT_WORKER_IDLE_PROCESSES'):
        worker.worker_idle_processes()


def test_consecutive_turns_execute_serially_and_snapshot_latest_revision(monkeypatch):
    ended = asyncio.Event()
    bound = SimpleNamespace(track_publications={'mic': SimpleNamespace(
        source=rtc.TrackSource.SOURCE_MICROPHONE, set_subscribed=lambda _: None)})
    rev = {'value': 5}
    order = []

    async def perform_rpc(**kwargs):
        payload = json.loads(kwargs['payload'])
        if kwargs['method'] == 'vx.scene.snapshot.v1':
            order.append(('snapshot', payload['transcript'], rev['value']))
            return json.dumps({
                'version': 1, 'commandId': payload['commandId'],
                'turnId': payload['turnId'], 'sessionId': 's', 'projectId': 'p',
                'sequence': payload['sequence'], 'sceneRevision': rev['value'], 'contextEpoch': 0,
                'selection': {'nodeId': None, 'nodeIds': [], 'edgeId': None},
            })
        await asyncio.sleep(0.08)  # slow submit forces turn 2 to wait in serial RPC queue
        rev['value'] += 1
        order.append(('submit', payload['transcript'], payload['expectedRevision'], rev['value']))
        return json.dumps({
            'commandId': payload['commandId'], 'turnId': payload['turnId'],
            'sequence': payload['sequence'], 'outcome': 'applied', 'committedRevision': rev['value'],
        })

    local = SimpleNamespace(publish_data=AsyncMock(), perform_rpc=perform_rpc)
    ctx = SimpleNamespace(room=SimpleNamespace(remote_participants={'u-s': bound}, local_participant=local,
        on=lambda *_: None, off=lambda *_: None))

    class Audio:
        @staticmethod
        def from_participant(**_): return Audio()
        async def __aiter__(self):
            while not ended.is_set():
                await asyncio.sleep(0.01)
                if False: yield None
        async def aclose(self): pass

    class Stream:
        def push_frame(self, _): pass
        def end_input(self): pass
        async def __aiter__(self):
            yield SimpleNamespace(type=stt_events.SpeechEventType.FINAL_TRANSCRIPT, request_id='a', alternatives=[SimpleNamespace(text='Add Redis')])
            await asyncio.sleep(0.18)
            yield SimpleNamespace(type=stt_events.SpeechEventType.FINAL_TRANSCRIPT, request_id='b', alternatives=[SimpleNamespace(text='Add Kafka')])
            while not ended.is_set():
                await asyncio.sleep(0.01)
        async def aclose(self): pass

    class Recognizer:
        def __init__(self, **_): self.value = Stream()
        def stream(self): return self.value
        async def aclose(self): pass

    monkeypatch.setenv('VOXRAFT_ENDPOINT_STRATEGY', 'adaptive')
    monkeypatch.setenv('VOXRAFT_ENDPOINT_MS', '100')
    monkeypatch.setenv('VOXRAFT_COMPLETE_ENDPOINT_MS', '100')
    monkeypatch.setattr(worker.rtc.AudioStream, 'from_participant', Audio.from_participant)
    monkeypatch.setattr(worker.gnani, 'STT', Recognizer)

    async def scenario():
        task = asyncio.create_task(worker.run_speech(
            ctx, {'sessionId': 's', 'projectId': 'p', 'identity': 'u-s', 'mutationEnabled': True}, ended
        ))
        await asyncio.sleep(0.75)
        ended.set()
        await asyncio.wait_for(task, 2)

    asyncio.run(scenario())
    # Turn 2 snapshot must observe rev 6 (after Turn 1 committed), never stale rev 5.
    assert order == [
        ('snapshot', 'Add Redis', 5),
        ('submit', 'Add Redis', 5, 6),
        ('snapshot', 'Add Kafka', 6),
        ('submit', 'Add Kafka', 6, 7),
    ]


def test_transient_provider_stream_closure_restarts_once_and_recovers(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    ended = asyncio.Event()
    bound = SimpleNamespace(track_publications={'mic': SimpleNamespace(
        source=rtc.TrackSource.SOURCE_MICROPHONE, set_subscribed=lambda _: None)})
    local = SimpleNamespace(publish_data=AsyncMock())
    ctx = SimpleNamespace(room=SimpleNamespace(remote_participants={'u-s': bound}, local_participant=local,
        on=lambda *_: None, off=lambda *_: None))
    attempts = {'count': 0}

    class Audio:
        @staticmethod
        def from_participant(**_): return Audio()
        async def __aiter__(self):
            while not ended.is_set():
                await asyncio.sleep(0.01)
                yield SimpleNamespace(frame=object())
        async def aclose(self): pass

    class Stream:
        def __init__(self, idx): self.idx = idx
        def push_frame(self, _): pass
        def end_input(self): pass
        async def __aiter__(self):
            if self.idx == 1:
                await asyncio.sleep(0.02)
                return  # transient close triggers 1 restart
            yield SimpleNamespace(type=stt_events.SpeechEventType.START_OF_SPEECH, alternatives=[])
            while not ended.is_set():
                await asyncio.sleep(0.01)
        async def aclose(self): pass

    class Recognizer:
        def __init__(self, **_):
            attempts['count'] += 1
            self.value = Stream(attempts['count'])
        def stream(self): return self.value
        async def aclose(self): pass

    monkeypatch.setenv('VOXRAFT_MAX_STT_RESTARTS', '1')
    monkeypatch.setattr(worker.rtc.AudioStream, 'from_participant', Audio.from_participant)
    monkeypatch.setattr(worker.gnani, 'STT', Recognizer)

    async def scenario():
        task = asyncio.create_task(worker.run_speech(
            ctx, {'sessionId': 's', 'projectId': 'p', 'identity': 'u-s', 'mutationEnabled': False}, ended
        ))
        await asyncio.sleep(0.75)
        ended.set()
        await asyncio.wait_for(task, 2)

    asyncio.run(scenario())
    events = [json.loads(call.args[0]) for call in local.publish_data.await_args_list]
    kinds = [e['kind'] for e in events]
    assert 'pipeline_reconnecting' in kinds
    assert 'pipeline_ready' in kinds
    assert 'pipeline_failed' not in kinds
    assert attempts['count'] == 2
    assert 'worker.speech_initialized' in caplog.text
    assert 'worker.first_provider_event' in caplog.text
