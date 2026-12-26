"""Offline M3.1 semantic checks for correction handling, unsupported styles, and STT punctuation."""
import asyncio
import json
import sys
from pathlib import Path

import httpx
import pytest
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import main
from main import PlanRequest, fallback, plan


def test_correction_with_mocked_planner_replaces_kafka_with_redis(monkeypatch):
    monkeypatch.setenv('OPENAI_API_KEY', 'offline-test-key')
    captured = []

    class FakeClient:
        async def post(self, url, **kwargs):
            captured.append(json.loads(kwargs['json']['messages'][1]['content']))
            content = json.dumps({'actions': [{'type': 'ADD_NODE', 'label': 'Redis'}], 'question': None})
            return httpx.Response(
                200,
                request=httpx.Request('POST', url),
                json={'choices': [{'message': {'content': content}}]},
            )

    monkeypatch.setattr(main.app.state, 'planner_client', FakeClient(), raising=False)
    request = PlanRequest(
        text='No, use Redis instead',
        revision_of='Add Kafka',
        previous_actions=[{'type': 'ADD_NODE', 'label': 'Kafka'}],
        nodes=[{'id': 'n1', 'label': 'Frontend'}, {'id': 'n2', 'label': 'Kafka'}],
        diagram_context={'type': 'architecture'},
    )
    result = asyncio.run(plan(request))
    assert result == {'actions': [{'type': 'ADD_NODE', 'label': 'Redis'}], 'mode': 'llm'}
    assert captured[0]['revision_of'] == 'Add Kafka'
    assert captured[0]['previous_actions'] == [{'type': 'ADD_NODE', 'label': 'Kafka'}]


def test_correction_without_planner_returns_503_reason(monkeypatch):
    for name in ('OPENAI_API_KEY', 'AGENTROUTER_API_KEY', 'AgentRouter_API_KEY',
                 'LLM_API_KEY', 'OPENROUTER_API_KEY', 'LLM_BASE_URL', 'LLM_MODEL'):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(plan(PlanRequest(text='No, use Redis instead', revision_of='Add Kafka')))
    assert exc.value.status_code == 503
    assert 'configured AI planner' in exc.value.detail


def test_make_this_believe_rejected_without_planner(monkeypatch):
    for name in ('OPENAI_API_KEY', 'AGENTROUTER_API_KEY', 'AgentRouter_API_KEY',
                 'LLM_API_KEY', 'OPENROUTER_API_KEY', 'LLM_BASE_URL', 'LLM_MODEL'):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(plan(PlanRequest(text='Make this believe.', diagram_context={'type': 'architecture'})))
    assert exc.value.status_code == 422


def test_move_with_stray_stt_period_parses_deterministically():
    actions = fallback('Move the. API gateway above the database.')
    assert actions == [{'type': 'MOVE_NODE', 'target': 'API gateway', 'direction': 'above', 'relativeTo': 'database'}]
