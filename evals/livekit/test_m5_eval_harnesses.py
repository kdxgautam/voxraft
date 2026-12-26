"""Offline tests for M5.3, M5.4, and M5.5 evaluation harnesses (no external calls)."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import m5_planner_eval as planner_mod  # noqa: E402
import m5_speech_endpointing_runner as speech_mod  # noqa: E402


def test_m53_speech_partitions_and_over_bias():
    records = [
        {
            'partition': 'frozen_corpus',
            'reference': 'add redis',
            'hypothesis': 'add redis',
            'entities': ['redis'],
            'intendedCorrect': True,
        },
        {
            'partition': 'challenge_set',
            'reference': 'add reddish',
            'hypothesis': 'add redis',
            'entities': [],
            'customName': 'reddish',
            'intendedCorrect': False,
        },
        {
            'partition': 'multi_speaker',
            'reference': 'add clickhouse',
            'hypothesis': 'add clickhouse',
            'entities': ['clickhouse'],
            'unseenEntity': True,
            'intendedCorrect': True,
        },
    ]
    scored = speech_mod.score_speech_partitions(records, boosted_keyterms={'redis'})
    assert set(scored.keys()) == {'frozen_corpus', 'challenge_set', 'multi_speaker'}
    assert scored['frozen_corpus']['wer'] == 0.0
    assert scored['challenge_set']['vocabOverBiasCount'] == 1
    assert scored['challenge_set']['customNameOk'] == 0
    assert scored['multi_speaker']['unseenEntityAccuracy'] == 1.0


def test_m54_abba_schedule_and_canvas_paint_aggregation():
    sched = speech_mod.build_abba_schedule(repetitions=2)
    assert [t['endpointStrategy'] for t in sched] == [
        'fixed', 'adaptive', 'adaptive', 'fixed',
        'adaptive', 'fixed', 'fixed', 'adaptive',
    ]
    agg = speech_mod.aggregate_endpointing_trials([
        {'endpointStrategy': 'fixed', 'speechEndToFinalMs': 1200, 'finalToTurnMs': 920, 'turnToReceiptMs': 200, 'speechEndToCanvasPaintMs': 2380, 'prematureCompletion': False, 'incorrectMerge': False},
        {'endpointStrategy': 'adaptive', 'speechEndToFinalMs': 1220, 'finalToTurnMs': 410, 'turnToReceiptMs': 210, 'speechEndToCanvasPaintMs': 1900, 'prematureCompletion': False, 'incorrectMerge': False},
    ])
    assert agg['adaptive']['stages']['speechEndToCanvasPaintMs']['p50Ms'] == 1900.0
    assert agg['fixed']['stages']['finalToTurnMs']['p50Ms'] == 920.0
    assert agg['adaptive']['prematureCompletionRate'] == 0.0


def test_m55_planner_eval_mock_and_approval_gate(monkeypatch):
    monkeypatch.delenv('VOXRAFT_M5_PLANNER_APPROVED', raising=False)
    with pytest.raises(PermissionError):
        asyncio.run(planner_mod.run_planner_eval(mode='live', split='dev'))

    report = asyncio.run(planner_mod.run_planner_eval(mode='mock', split='dev', log_mlflow=False))
    assert report['casesEvaluated'] >= 15
    assert report['invalidActionCount'] == 0
    assert report['estimatedCostUsd'] == 0.0
    assert planner_mod.estimate_cost_usd(10_000, 2_000) == pytest.approx(0.0027)


def test_m55_planner_auth_error_stops_immediately_and_correction_payload():
    import httpx

    fixtures = planner_mod.load_fixtures()
    cases = {c['id']: c for c in planner_mod.load_planner_cases('dev', include_live_only=True)}
    payload, say, _ = planner_mod.build_plan_request_payload(cases['cmd-correction-004'], fixtures)
    assert say == 'No, add Kafka instead'
    assert payload.get('revision_of') == 'Add Redis'
    assert payload.get('previous_actions') == [{'type': 'ADD_NODE', 'label': 'Redis'}]

    class Fake401Client:
        def __init__(self):
            self.requests = 0

        async def post(self, url, **kwargs):
            self.requests += 1
            return httpx.Response(
                401,
                json={'error': {'code': 'expired_secret_key', 'type': 'invalid_request_error'}},
                request=httpx.Request('POST', url),
            )

    fake = Fake401Client()
    meter = planner_mod.MeteringHttpClient(fake)
    with pytest.raises(planner_mod.AuthenticationError, match='401'):
        asyncio.run(meter.post('https://api.openai.com/v1/chat/completions', json={'model': 'gpt-5.4-mini'}))
    assert fake.requests == 1
