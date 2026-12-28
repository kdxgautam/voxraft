import asyncio
import logging
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import jwt
import pytest
from livekit import agents
from livekit.protocol import agent, models

import worker

SECRET = "offline-test-signature-only-" * 2


@pytest.fixture
def job(monkeypatch):
    monkeypatch.setenv("LIVEKIT_URL", "wss://test.livekit.cloud")
    monkeypatch.setenv("LIVEKIT_API_KEY", "test")
    monkeypatch.setenv("LIVEKIT_API_SECRET", SECRET)
    monkeypatch.setenv("LIVEKIT_AGENT_NAME", "test-agent")
    monkeypatch.setenv("VOXRAFT_LIVEKIT_MUTATIONS", "0")
    sid = str(uuid4())
    now = int(time.time())
    claims = dict(sessionId=sid, projectId="test-project", identity=f"u-{sid}", agentIdentity=f"a-{sid}",
                  room=f"vx-{sid}", mutationEnabled=False, iss="voxraft", aud="voxraft-worker", exp=now+180, iat=now)
    return agent.Job(room=models.Room(name=claims["room"]), agent_name="test-agent",
                     metadata=jwt.encode(claims, SECRET, algorithm="HS256"))


def context(job):
    events = {}
    sid = job.room.name[3:]
    local = SimpleNamespace(identity="a-" + sid, set_attributes=AsyncMock())
    room = SimpleNamespace(local_participant=local, name=job.room.name, on=events.__setitem__,
                           off=lambda name, fn: events.pop(name), events=events)
    return SimpleNamespace(job=job, room=room, connect=AsyncMock(), wait_for_participant=AsyncMock(),
                           add_shutdown_callback=Mock(), shutdown=Mock())


def test_named_dispatch_to_ready_and_cleanup(job, caplog):
    caplog.set_level(logging.INFO)
    assert isinstance(worker.build_server(), agents.AgentServer)
    ctx = context(job)
    req = SimpleNamespace(job=job, accept=AsyncMock())
    sid = job.room.name[3:]

    async def scenario():
        await worker.on_request(req)
        req.accept.assert_awaited_once_with(identity="a-" + sid)
        task = asyncio.create_task(worker.run_job(ctx))
        await asyncio.sleep(0)
        ctx.connect.assert_awaited_once_with(auto_subscribe=agents.AutoSubscribe.SUBSCRIBE_NONE)
        ctx.wait_for_participant.assert_awaited_once_with(identity="u-" + sid)
        ctx.room.local_participant.set_attributes.assert_awaited_once_with({"voxraft.ready": sid})
        leave = ctx.room.events["participant_disconnected"]
        leave(SimpleNamespace(identity="unrelated"))
        await asyncio.sleep(0)
        assert not task.done()
        leave(SimpleNamespace(identity="u-" + sid))
        await asyncio.wait_for(task, 1)
        await ctx.add_shutdown_callback.call_args.args[0]()

    asyncio.run(scenario())
    assert not ctx.room.events
    ctx.shutdown.assert_called_once()
    assert "worker.cleanup_complete" in caplog.text
    assert job.metadata not in caplog.text


@pytest.mark.parametrize("case", ["tampered", "expired", "room", "identity", "agentIdentity", "mutationEnabled",
                                  "issuer", "audience", "worker", "missing", "excessive"])
def test_invalid_dispatch_never_connects(job, case):
    claims = worker.verify(job)
    if case == "tampered":
        job.metadata = jwt.encode(claims, SECRET + "wrong", algorithm="HS256")
    elif case == "worker":
        job.agent_name = "other"
    elif case == "missing":
        job.metadata = ""
    else:
        claims.update({"expired": {"exp": 1}, "excessive": {"exp": claims["exp"] + 1},
                       "issuer": {"iss": "other"}, "audience": {"aud": "other"}}
                      .get(case, {case: "different"}))
        job.metadata = jwt.encode(claims, SECRET, algorithm="HS256")
    req = SimpleNamespace(job=job, reject=AsyncMock())
    asyncio.run(worker.on_request(req))
    req.reject.assert_awaited_once()
    ctx = context(job)
    asyncio.run(worker.run_job(ctx))
    ctx.connect.assert_not_called()
    ctx.shutdown.assert_called_once()


@pytest.mark.parametrize("case", ["cancel", "lost", "error", "timeout", "wrong_room"])
def test_cleanup_after_failure(job, case, caplog):
    ctx = context(job)
    if case == "error":
        ctx.connect.side_effect = RuntimeError("private-token-sentinel")
    if case == "timeout":
        ctx.wait_for_participant.side_effect = TimeoutError()
    if case == "wrong_room":
        ctx.room.name = "another-room"

    async def scenario():
        task = asyncio.create_task(worker.run_job(ctx))
        await asyncio.sleep(0)
        if case == "cancel":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            return
        if case == "lost":
            ctx.room.events["disconnected"]()
        await asyncio.wait_for(task, 1)

    asyncio.run(scenario())
    assert not ctx.room.events
    ctx.shutdown.assert_called_once()
    if case in {"timeout", "error", "wrong_room"}:
        ctx.room.local_participant.set_attributes.assert_not_called()
    assert "private-token-sentinel" not in caplog.text


def test_missing_credentials_fail_before_registration(job, monkeypatch):
    monkeypatch.delenv("LIVEKIT_API_SECRET")
    with pytest.raises(ValueError):
        worker.build_server()


def test_mutation_flag_requires_gnani_mode(job, monkeypatch):
    monkeypatch.setenv('VOXRAFT_LIVEKIT_MUTATIONS', '1')
    with pytest.raises(ValueError, match='Gnani speech mode'):
        worker.validate_config()


def test_turn_rpc_retries_same_payload_after_lost_ack(job):
    claims = worker.verify(job)
    claims['mutationEnabled'] = True
    turn = {'turnId': str(uuid4()), 'text': 'Add Redis', 'sequence': 7}
    calls = []
    async def perform_rpc(**kwargs):
        calls.append(kwargs)
        if kwargs['method'] == 'vx.scene.snapshot.v1':
            base = __import__('json').loads(kwargs['payload'])
            return __import__('json').dumps({'version': 1, 'commandId': base['commandId'],
                'turnId': turn['turnId'], 'sequence': turn['sequence'],
                'sessionId': claims['sessionId'], 'projectId': claims['projectId'],
                'sceneRevision': 3, 'contextEpoch': 1,
                'selection': {'nodeId': None, 'nodeIds': [], 'edgeId': None}})
        if len([item for item in calls if item['method'] == 'vx.command.submit.v1']) == 1:
            raise TimeoutError('lost acknowledgement')
        return __import__('json').dumps({'commandId': f"voice:{turn['turnId']}",
            'turnId': turn['turnId'], 'sequence': turn['sequence'], 'outcome': 'applied'})
    asyncio.run(worker.submit_turn_rpc(SimpleNamespace(perform_rpc=perform_rpc), claims, turn, asyncio.Event()))
    assert [item['method'] for item in calls] == ['vx.scene.snapshot.v1', 'vx.command.submit.v1', 'vx.command.submit.v1']
    assert calls[1]['payload'] == calls[2]['payload']


def test_turn_rpc_stops_before_submit_after_disconnect(job):
    claims = worker.verify(job)
    claims['mutationEnabled'] = True
    ended = asyncio.Event()
    async def perform_rpc(**_kwargs):
        ended.set()
        return '{}'
    local = SimpleNamespace(perform_rpc=AsyncMock(side_effect=perform_rpc))
    asyncio.run(worker.submit_turn_rpc(local, claims,
        {'turnId': str(uuid4()), 'text': 'Add Redis', 'sequence': 1}, ended))
    local.perform_rpc.assert_awaited_once()


def test_smoke_replay_probe_uses_same_command_identity(job, caplog):
    caplog.set_level(logging.INFO)
    claims = worker.verify(job);claims['mutationEnabled'] = True
    turn = {'turnId': str(uuid4()), 'text': 'Add Redis', 'sequence': 2}
    calls = []
    async def perform_rpc(**kwargs):
        payload = __import__('json').loads(kwargs['payload']);calls.append(payload)
        if kwargs['method'] == 'vx.scene.snapshot.v1':
            return __import__('json').dumps({'version': 1, 'commandId': payload['commandId'],
                'turnId': turn['turnId'], 'sessionId': claims['sessionId'], 'projectId': claims['projectId'],
                'sequence': 2, 'sceneRevision': 0, 'contextEpoch': 0,
                'selection': {'nodeId': None, 'nodeIds': [], 'edgeId': None}})
        outcome = 'rejected' if payload['transcript'].endswith(' conflict') else 'applied'
        return __import__('json').dumps({'commandId': payload['commandId'], 'turnId': turn['turnId'],
            'sequence': 2, 'outcome': outcome, 'committedRevision': 1,
            'replayed': len(calls) > 2, 'reason': 'command_id_conflict' if outcome == 'rejected' else None})
    asyncio.run(worker.submit_turn_rpc(SimpleNamespace(perform_rpc=perform_rpc), claims, turn, asyncio.Event(), True))
    assert len(calls) == 4
    assert calls[1] == calls[2]
    assert {item['commandId'] for item in calls} == {f"voice:{turn['turnId']}"}
    assert 'worker.command_replay_checked' in caplog.text


def test_sanitize_keyterms_filters_invalid_duplicates_and_limits():
    raw = ['  Redis  ', 'redis', 'x', 'a' * 65, 'bad<|tok|>en', 'Auth Service', 123, 'API Gateway']
    result = worker.sanitize_keyterms(raw, limit=2)
    assert result == ['Redis', 'badtoken']
    full = worker.sanitize_keyterms(raw)
    assert full == ['Redis', 'badtoken', 'Auth Service', 'API Gateway']
    assert len(worker.sanitize_keyterms([f'term{i}' for i in range(250)], limit=250)) == 200


def test_turn_rpc_forwards_snapshot_keyterms_to_callback(job):
    claims = worker.verify(job)
    claims['mutationEnabled'] = True
    turn = {'turnId': str(uuid4()), 'text': 'Add Redis', 'sequence': 3}
    received = []
    async def perform_rpc(**kwargs):
        payload = __import__('json').loads(kwargs['payload'])
        if kwargs['method'] == 'vx.scene.snapshot.v1':
            return __import__('json').dumps({
                'version': 1, 'commandId': payload['commandId'],
                'turnId': turn['turnId'], 'sessionId': claims['sessionId'], 'projectId': claims['projectId'],
                'sequence': 3, 'sceneRevision': 1, 'contextEpoch': 0,
                'selection': {'nodeId': None, 'nodeIds': [], 'edgeId': None},
                'keyterms': ['Payments API', 'Redis'],
            })
        return __import__('json').dumps({
            'commandId': payload['commandId'], 'turnId': turn['turnId'],
            'sequence': 3, 'outcome': 'applied', 'committedRevision': 2,
        })
    asyncio.run(worker.submit_turn_rpc(
        SimpleNamespace(perform_rpc=perform_rpc),
        claims, turn, asyncio.Event(), on_keyterms=received.append
    ))
    assert received == [['Payments API', 'Redis']]


def test_gnani_plugin_accepts_worker_keyterms_and_topic_offline():
    from livekit.plugins import gnani
    terms = worker.sanitize_keyterms(worker.DEFAULT_STT_KEYTERMS)
    stt = gnani.STT(model='prisma-v3.0', language='en-IN', format='transcribe',
                    sample_rate=16000, use_streaming=True, api_key='offline-test-key',
                    keyterms=terms, topic=worker.DIAGRAM_STT_TOPIC)
    assert 'Redis' in terms and 'Auth Service' in terms and 'blue' in terms
    assert stt is not None


def test_diagram_topic_is_neutral_and_excludes_evaluation_entities():
    lowered = worker.DIAGRAM_STT_TOPIC.lower()
    for forbidden in ('redis', 'frontend', 'api gateway', 'auth service', 'postgresql', 'kafka', 'no, use'):
        assert forbidden not in lowered, f'unexpected corpus term in neutral topic: {forbidden}'
    assert len(worker.DIAGRAM_STT_TOPIC) <= 400


def test_stt_adaptation_mode_validation(job, monkeypatch):
    monkeypatch.setenv('VOXRAFT_STT_ADAPTATION', 'baseline')
    assert worker.stt_adaptation_mode() == 'baseline'
    worker.validate_config()
    monkeypatch.setenv('VOXRAFT_STT_ADAPTATION', 'keyterms')
    assert worker.stt_adaptation_mode() == 'keyterms'
    worker.validate_config()
    monkeypatch.setenv('VOXRAFT_STT_ADAPTATION', 'keyterms_topic')
    assert worker.stt_adaptation_mode() == 'keyterms_topic'
    worker.validate_config()
    monkeypatch.setenv('VOXRAFT_STT_ADAPTATION', 'invalid_mode')
    with pytest.raises(ValueError, match='VOXRAFT_STT_ADAPTATION'):
        worker.validate_config()


def test_dispatch_secret_and_cloud_agents_injected_urls(job, monkeypatch):
    # Regional / internal TLS URLs injected by LiveKit Cloud Agents pass; plaintext ws/http fail.
    for good in ('wss://kd-59hnrjh1.livekit.cloud', 'wss://agent-ap-south.internal.livekit.cloud:443', 'https://kd-59hnrjh1.livekit.cloud/'):
        monkeypatch.setenv('LIVEKIT_URL', good)
        worker.validate_config()
    for bad in ('ws://kd-59hnrjh1.livekit.cloud', 'http://localhost:7880', ''):
        monkeypatch.setenv('LIVEKIT_URL', bad)
        with pytest.raises(ValueError):
            worker.validate_config()

    monkeypatch.setenv('LIVEKIT_URL', 'wss://kd-59hnrjh1.livekit.cloud')
    alt_secret = 'dedicated-dispatch-signing-secret-' * 2
    monkeypatch.setenv('VOXRAFT_DISPATCH_SECRET', alt_secret)
    monkeypatch.setenv('LIVEKIT_API_SECRET', 'short-cloud-injected')
    worker.validate_config()

    claims = jwt.decode(job.metadata, SECRET, algorithms=['HS256'], audience='voxraft-worker', issuer='voxraft')
    job.metadata = jwt.encode(claims, alt_secret, algorithm='HS256')
    assert worker.verify(job)['sessionId'] == claims['sessionId']
    job.metadata = jwt.encode(claims, SECRET, algorithm='HS256')
    with pytest.raises(jwt.InvalidSignatureError):
        worker.verify(job)
