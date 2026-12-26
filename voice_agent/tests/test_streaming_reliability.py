"""Offline failure and sequencing cases; no room, microphone, or provider connection."""
from turn_detection import TurnAssembler, TurnConfig
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

from livekit import rtc
from livekit.agents import stt as stt_events
import worker


def kinds(events):
    return [event['kind'] for event in events]


def test_interim_revisions_and_repeated_final_are_one_completed_turn():
    a = TurnAssembler('session-a', 'project-a')
    assert kinds(a.accept_interim('Add', 0)) == ['interim']
    assert kinds(a.accept_interim('Add Red', 20)) == ['interim']
    assert a.accept_interim('Add Red', 30) == []
    assert kinds(a.accept_final('seg-1', 'Add Redis', 60)) == ['final_segment']
    assert a.accept_final('seg-1', 'Add Redis', 70) == []
    assert a.tick(900) == []
    result = a.tick(960)
    assert kinds(result) == ['turn']
    assert result[0]['text'] == 'Add Redis'
    assert result[0]['sessionId'] == 'session-a' and result[0]['projectId'] == 'project-a'
    assert a.tick(2000) == []


def test_two_final_segments_join_after_continuation_and_keep_timing():
    a = TurnAssembler('s', 'p', TurnConfig(endpoint_ms=100, continuation_ms=1000))
    a.speech_started(0)
    a.accept_final('a', 'Move the', 100, start_ms=0, end_ms=90, recognition_ms=100)
    assert kinds(a.tick(200)) == ['awaiting_continuation']
    a.accept_final('b', 'database below the API', 800, start_ms=650, end_ms=760, recognition_ms=800)
    turn = a.tick(900)[0]
    assert turn['kind'] == 'turn'
    assert turn['text'] == 'Move the database below the API'
    assert turn['segmentIds'] == ['a', 'b']
    assert (turn['startMs'], turn['endMs'], turn['recognitionMs']) == (0, 760, 800)


def test_long_pause_incomplete_never_becomes_command():
    a = TurnAssembler('s', 'p', TurnConfig(endpoint_ms=100, continuation_ms=1000))
    a.accept_final('a', 'Connect API to', 0)
    assert kinds(a.tick(100)) == ['awaiting_continuation']
    assert kinds(a.tick(1000)) == ['turn_dropped']
    assert a.tick(2000) == []


def test_identical_intentional_utterances_and_back_to_back_commands():
    a = TurnAssembler('s', 'p', TurnConfig(endpoint_ms=100))
    a.accept_final('a', 'Add Redis', 0)
    first = a.tick(100)[0]
    a.accept_final('b', 'Add Redis', 200)
    second = a.tick(300)[0]
    a.accept_final('c', 'Connect Redis to API', 400)
    third = a.tick(500)[0]
    assert [first['text'], second['text'], third['text']] == ['Add Redis', 'Add Redis', 'Connect Redis to API']
    assert len({first['turnId'], second['turnId'], third['turnId']}) == 3
    assert first['sequence'] < second['sequence'] < third['sequence']


def test_silence_noise_and_muted_input_without_provider_events_emit_no_turn():
    a = TurnAssembler('s', 'p')
    for now in (0, 100, 1000, 10000):
        assert a.tick(now) == []
    a.accept_interim('background noise', 10100)
    assert a.tick(20000) == []
    a.close()  # muted or terminated pipeline cannot deliver a late final
    assert a.accept_final('late', 'Add Redis', 20100) == []


def test_provider_reconnect_reuses_segment_id_but_drops_stale_epoch():
    a = TurnAssembler('s', 'p', TurnConfig(endpoint_ms=100))
    a.accept_final('id-1', 'Add API', 0)
    first = a.tick(100)[0]
    a.reset_stream()
    assert a.accept_final('id-2', 'Delete API', 200, stream_epoch=0) == []
    assert a.accept_final('id-1', 'Add Redis', 200, stream_epoch=1)
    second = a.tick(300)[0]
    assert first['text'] == 'Add API' and second['text'] == 'Add Redis'
    assert first['turnId'] != second['turnId']


def test_worker_termination_project_switch_or_logout_discards_pending_and_late_events():
    for reason in ('worker_termination', 'project_switch', 'logout'):
        old = TurnAssembler('old-session', 'old-project')
        old.accept_final('a', 'Move the', 0)
        old.close()
        fresh = TurnAssembler('new-session', 'new-project')
        assert old.accept_final('b', 'database below API', 100) == [], reason
        assert old.tick(5000) == [], reason
        fresh.accept_final('b', 'Add Redis', 100)
        turn = fresh.tick(1000)[0]
        assert (turn['sessionId'], turn['projectId']) == ('new-session', 'new-project')


def test_segment_limit_bounds_memory_and_discards_oversized_turn():
    a = TurnAssembler('s', 'p', TurnConfig(endpoint_ms=100, max_segments=2))
    a.accept_final('a', 'Connect', 0)
    a.accept_final('b', 'API', 1)
    dropped = a.accept_final('c', 'to Database', 2)
    assert kinds(dropped) == ['turn_dropped']
    assert dropped[0]['reason'] == 'segment_limit'
    assert a.tick(1000) == []


def test_worker_subscribes_only_bound_microphone_and_stops_cleanly(monkeypatch):
    ended = asyncio.Event()
    resumed = asyncio.Event()
    mic = SimpleNamespace(source=rtc.TrackSource.SOURCE_MICROPHONE, set_subscribed=lambda value: subscribed.append(value))
    camera = SimpleNamespace(source=rtc.TrackSource.SOURCE_CAMERA, set_subscribed=lambda value: wrong.append(value))
    subscribed, wrong = [], []
    bound = SimpleNamespace(track_publications={'camera': camera, 'mic': mic})
    other = SimpleNamespace(track_publications={'mic': camera})
    local = SimpleNamespace(publish_data=AsyncMock())
    handlers = {}
    ctx = SimpleNamespace(room=SimpleNamespace(remote_participants={'u-s': bound, 'other': other}, local_participant=local,
        on=handlers.__setitem__, off=lambda name, _: handlers.pop(name, None)))
    selected, recognizer_options = [], []

    class Audio:
        @staticmethod
        def from_participant(**kwargs):
            selected.append(kwargs)
            return Audio()

        async def __aiter__(self):
            while not ended.is_set():
                await asyncio.sleep(.01)
                if False:
                    yield None

        async def aclose(self):
            pass

    class RecognizerStream:
        def push_frame(self, frame):
            pass

        def end_input(self):
            pass

        async def __aiter__(self):
            yield SimpleNamespace(type=stt_events.SpeechEventType.START_OF_SPEECH, alternatives=[])
            await resumed.wait()
            yield SimpleNamespace(type=stt_events.SpeechEventType.START_OF_SPEECH, alternatives=[])
            while not ended.is_set():
                await asyncio.sleep(.01)

        async def aclose(self):
            pass

    class Recognizer:
        def __init__(self, **kwargs):
            recognizer_options.append(kwargs)
            self.stream_obj = RecognizerStream()

        def stream(self):
            return self.stream_obj

        async def aclose(self):
            pass

    monkeypatch.setattr(worker.rtc.AudioStream, 'from_participant', Audio.from_participant)
    monkeypatch.setattr(worker.gnani, 'STT', Recognizer)

    async def scenario():
        task = asyncio.create_task(worker.run_speech(ctx, {'sessionId': 's', 'projectId': 'p', 'identity': 'u-s'}, ended))
        await asyncio.sleep(.03)
        handlers['reconnecting']()
        resumed.set()
        await asyncio.sleep(.03)
        ended.set()
        await asyncio.wait_for(task, 1)

    asyncio.run(scenario())
    assert subscribed == [True] and wrong == []
    assert selected[0]['participant'] is bound
    assert selected[0]['track_source'] == rtc.TrackSource.SOURCE_MICROPHONE
    assert recognizer_options[0]['format'] == 'transcribe'
    assert 'Redis' in recognizer_options[0]['keyterms']
    assert 'Auth Service' in recognizer_options[0]['keyterms']
    assert 'API Gateway' in recognizer_options[0]['keyterms']
    assert 'Database' in recognizer_options[0]['keyterms']
    assert 'blue' in recognizer_options[0]['keyterms']
    assert isinstance(recognizer_options[0]['topic'], str) and len(recognizer_options[0]['topic']) <= 400
    events = [json.loads(call.args[0]) for call in local.publish_data.await_args_list]
    assert sum(event['kind'] == 'pipeline_ready' for event in events) == 2
    assert all(event['sessionId'] == 's' and event['projectId'] == 'p' for event in events)
    assert all(call.kwargs['destination_identities'] == ['u-s'] for call in local.publish_data.await_args_list)


def test_provider_stream_closure_reports_failure_without_secret(monkeypatch, caplog):
    bound = SimpleNamespace(track_publications={'mic': SimpleNamespace(
        source=rtc.TrackSource.SOURCE_MICROPHONE, set_subscribed=lambda _: None)})
    local = SimpleNamespace(publish_data=AsyncMock())
    handlers = {}
    ctx = SimpleNamespace(room=SimpleNamespace(remote_participants={'u-s': bound}, local_participant=local,
        on=handlers.__setitem__, off=lambda name, _: handlers.pop(name, None)))

    class Audio:
        @staticmethod
        def from_participant(**_):
            return Audio()

        async def __aiter__(self):
            if False:
                yield None

        async def aclose(self):
            pass

    class Stream:
        def end_input(self):
            pass

        async def __aiter__(self):
            if False:
                yield None

        async def aclose(self):
            pass

    class Recognizer:
        def __init__(self, **_):
            self.value = Stream()

        def stream(self):
            return self.value

        async def aclose(self):
            pass

    monkeypatch.setattr(worker.rtc.AudioStream, 'from_participant', Audio.from_participant)
    monkeypatch.setattr(worker.gnani, 'STT', Recognizer)
    asyncio.run(worker.run_speech(ctx, {'sessionId': 's', 'projectId': 'p', 'identity': 'u-s'}, asyncio.Event()))
    events = [json.loads(call.args[0]) for call in local.publish_data.await_args_list]
    assert events[-1]['kind'] == 'pipeline_failed'
    assert events[-1]['errorType'] == 'RuntimeError'
    assert 'private-token-sentinel' not in caplog.text


def test_audio_track_end_immediately_before_participant_leave_is_clean(monkeypatch):
    ended = asyncio.Event()
    bound = SimpleNamespace(track_publications={'mic': SimpleNamespace(
        source=rtc.TrackSource.SOURCE_MICROPHONE, set_subscribed=lambda _: None)})
    local = SimpleNamespace(publish_data=AsyncMock())
    ctx = SimpleNamespace(room=SimpleNamespace(remote_participants={'u-s': bound}, local_participant=local,
        on=lambda *_: None, off=lambda *_: None))

    class Audio:
        @staticmethod
        def from_participant(**_): return Audio()
        async def __aiter__(self):
            if False: yield None
        async def aclose(self): pass

    class Stream:
        def end_input(self): pass
        async def __aiter__(self):
            while True: await asyncio.sleep(.01)
            if False: yield None
        async def aclose(self): pass

    class Recognizer:
        def __init__(self, **_): self.value = Stream()
        def stream(self): return self.value
        async def aclose(self): pass

    monkeypatch.setattr(worker.rtc.AudioStream, 'from_participant', Audio.from_participant)
    monkeypatch.setattr(worker.gnani, 'STT', Recognizer)

    async def scenario():
        task = asyncio.create_task(worker.run_speech(ctx, {'sessionId': 's', 'projectId': 'p', 'identity': 'u-s'}, ended))
        await asyncio.sleep(.01)
        ended.set()
        await task

    asyncio.run(scenario())
    events = [json.loads(call.args[0]) for call in local.publish_data.await_args_list]
    assert not any(event['kind'] == 'pipeline_failed' for event in events)


def test_worker_updates_recognizer_keyterms_only_when_snapshot_changes(monkeypatch):
    ended = asyncio.Event()
    bound = SimpleNamespace(track_publications={'mic': SimpleNamespace(
        source=rtc.TrackSource.SOURCE_MICROPHONE, set_subscribed=lambda _: None)})
    snapshots = iter([['Payments API', 'Redis'], ['Payments API', 'Redis'], ['Billing Service', 'Redis']])
    update_calls = []

    async def perform_rpc(**kwargs):
        payload = json.loads(kwargs['payload'])
        if kwargs['method'] == 'vx.scene.snapshot.v1':
            return json.dumps({
                'version': 1, 'commandId': payload['commandId'],
                'turnId': payload['turnId'], 'sessionId': 's', 'projectId': 'p',
                'sequence': payload['sequence'], 'sceneRevision': 0, 'contextEpoch': 0,
                'selection': {'nodeId': None, 'nodeIds': [], 'edgeId': None},
                'keyterms': next(snapshots),
            })
        return json.dumps({
            'commandId': payload['commandId'], 'turnId': payload['turnId'],
            'sequence': payload['sequence'], 'outcome': 'no_change', 'committedRevision': 0,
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
            for idx in range(3):
                yield SimpleNamespace(
                    type=stt_events.SpeechEventType.FINAL_TRANSCRIPT,
                    request_id=f'seg-{idx}',
                    alternatives=[SimpleNamespace(text='Add Redis')],
                )
                await asyncio.sleep(0.25)
            while not ended.is_set():
                await asyncio.sleep(0.01)
        async def aclose(self): pass

    class Recognizer:
        def __init__(self, **_): self.value = Stream()
        def stream(self): return self.value
        def update_options(self, *, keyterms): update_calls.append(list(keyterms))
        async def aclose(self): pass

    monkeypatch.setenv('VOXRAFT_ENDPOINT_MS', '100')
    monkeypatch.setattr(worker.rtc.AudioStream, 'from_participant', Audio.from_participant)
    monkeypatch.setattr(worker.gnani, 'STT', Recognizer)

    async def scenario():
        task = asyncio.create_task(worker.run_speech(
            ctx, {'sessionId': 's', 'projectId': 'p', 'identity': 'u-s', 'mutationEnabled': True}, ended
        ))
        await asyncio.sleep(1.05)
        ended.set()
        await asyncio.wait_for(task, 1)

    asyncio.run(scenario())
    assert len(update_calls) == 2
    assert update_calls[0][0] == 'Payments API'
    assert update_calls[1][0] == 'Billing Service'


def test_stt_adaptation_modes_control_keyterms_topic_and_updates(monkeypatch):
    results = {}
    for mode in ('baseline', 'keyterms', 'keyterms_topic'):
        ended = asyncio.Event()
        bound = SimpleNamespace(track_publications={'mic': SimpleNamespace(
            source=rtc.TrackSource.SOURCE_MICROPHONE, set_subscribed=lambda _: None)})
        captured = {'init': None, 'updates': []}

        async def perform_rpc(**kwargs):
            payload = json.loads(kwargs['payload'])
            if kwargs['method'] == 'vx.scene.snapshot.v1':
                return json.dumps({
                    'version': 1, 'commandId': payload['commandId'],
                    'turnId': payload['turnId'], 'sessionId': 's', 'projectId': 'p',
                    'sequence': payload['sequence'], 'sceneRevision': 0, 'contextEpoch': 0,
                    'selection': {'nodeId': None, 'nodeIds': [], 'edgeId': None},
                    'keyterms': ['Custom Node', 'Redis'],
                })
            return json.dumps({
                'commandId': payload['commandId'], 'turnId': payload['turnId'],
                'sequence': payload['sequence'], 'outcome': 'no_change', 'committedRevision': 0,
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
                yield SimpleNamespace(
                    type=stt_events.SpeechEventType.FINAL_TRANSCRIPT,
                    request_id='seg-0',
                    alternatives=[SimpleNamespace(text='Add Redis')],
                )
                while not ended.is_set():
                    await asyncio.sleep(0.01)
            async def aclose(self): pass

        class Recognizer:
            def __init__(self, **kwargs):
                captured['init'] = kwargs
                self.value = Stream()
            def stream(self): return self.value
            def update_options(self, *, keyterms): captured['updates'].append(list(keyterms))
            async def aclose(self): pass

        monkeypatch.setenv('VOXRAFT_STT_ADAPTATION', mode)
        monkeypatch.setenv('VOXRAFT_ENDPOINT_MS', '100')
        monkeypatch.setattr(worker.rtc.AudioStream, 'from_participant', Audio.from_participant)
        monkeypatch.setattr(worker.gnani, 'STT', Recognizer)

        async def scenario():
            task = asyncio.create_task(worker.run_speech(
                ctx, {'sessionId': 's', 'projectId': 'p', 'identity': 'u-s', 'mutationEnabled': True}, ended
            ))
            await asyncio.sleep(0.3)
            ended.set()
            await asyncio.wait_for(task, 1)

        asyncio.run(scenario())
        results[mode] = captured

    assert results['baseline']['init']['keyterms'] is None
    assert results['baseline']['init']['topic'] is None
    assert results['baseline']['updates'] == []

    assert 'Redis' in results['keyterms']['init']['keyterms']
    assert results['keyterms']['init']['topic'] is None
    assert len(results['keyterms']['updates']) == 1

    assert 'Redis' in results['keyterms_topic']['init']['keyterms']
    assert results['keyterms_topic']['init']['topic'] == worker.DIAGRAM_STT_TOPIC
    assert len(results['keyterms_topic']['updates']) == 1
