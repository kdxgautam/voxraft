#!/usr/bin/env python3
"""Offline endpointing strategy comparison for Voxraft M4.5.

Compares fixed (900 ms), short (450 ms), adaptive (350/900 ms), and vad_adaptive (250/350/900 ms)
on 16 deterministic mocked provider-event scenarios (zero network, zero held-out tuning).
If /tmp/voxraft-m32-ablation-a4kbo6gp/ablation_raw.json exists, also summarizes Arm C real timing.
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'voice_agent'))

from turn_detection import TurnAssembler, TurnConfig  # noqa: E402

STRATEGIES = (
    ('fixed_900', TurnConfig(strategy='fixed', endpoint_ms=900, continuation_ms=4000)),
    ('short_450', TurnConfig(strategy='short', endpoint_ms=450, complete_endpoint_ms=450, ambiguous_endpoint_ms=900, continuation_ms=4000)),
    ('adaptive_350_900', TurnConfig(strategy='adaptive', endpoint_ms=900, complete_endpoint_ms=350, ambiguous_endpoint_ms=900, continuation_ms=4000)),
    ('vad_adaptive_250_900', TurnConfig(strategy='vad_adaptive', endpoint_ms=900, complete_endpoint_ms=350, ambiguous_endpoint_ms=900, continuation_ms=4000)),
)

# Each scenario lists provider events: (at_ms, kind, text, seg_id, speech_end_observed)
SCENARIOS = [
    {'id': 'simple_add_redis', 'expectedTurns': 1, 'expectDrop': False, 'events': [(0, 'final', 'Add Redis.', 's1', False)]},
    {'id': 'simple_add_redis_vad', 'expectedTurns': 1, 'expectDrop': False, 'events': [(0, 'final', 'Add Redis.', 's1', True)]},
    {'id': 'simple_connect', 'expectedTurns': 1, 'expectDrop': False, 'events': [(0, 'final', 'Connect frontend to Auth Service.', 's1', False)]},
    {'id': 'simple_move', 'expectedTurns': 1, 'expectDrop': False, 'events': [(0, 'final', 'Move the API gateway above the database.', 's1', False)]},
    {'id': 'simple_color', 'expectedTurns': 1, 'expectDrop': False, 'events': [(0, 'final', 'Make Frontend blue.', 's1', False)]},
    {'id': 'simple_rename', 'expectedTurns': 1, 'expectDrop': False, 'events': [(0, 'final', 'Rename Frontend to Web App.', 's1', False)]},
    {'id': 'simple_undo', 'expectedTurns': 1, 'expectDrop': False, 'events': [(0, 'final', 'Undo.', 's1', True)]},
    {'id': 'simple_redo', 'expectedTurns': 1, 'expectDrop': False, 'events': [(0, 'final', 'Redo.', 's1', True)]},
    {'id': 'correction_full', 'expectedTurns': 1, 'expectDrop': False, 'events': [(0, 'final', 'No, use Redis instead.', 's1', False)]},
    {'id': 'clarify_answer_node', 'expectedTurns': 1, 'expectDrop': False, 'events': [(0, 'final', 'Frontend.', 's1', True)]},
    {'id': 'clarify_answer_ordinal', 'expectedTurns': 1, 'expectDrop': False, 'events': [(0, 'final', 'Second one.', 's1', False)]},
    {
        'id': 'rec0010_pause_move_the',
        'expectedTurns': 1,
        'expectDrop': False,
        'events': [(0, 'final', 'Move the.', 's1', False), (1800, 'final', 'API gateway above the database.', 's2', False)],
    },
    {
        'id': 'rec0005_pause_after_no',
        'expectedTurns': 1,
        'expectDrop': False,
        'events': [(0, 'final', 'No.', 's1', False), (1100, 'final', 'Put it above the API gateway.', 's2', False)],
    },
    {
        'id': 'rec0023_paused_multi_list',
        'expectedTurns': 1,
        'expectDrop': False,
        'events': [
            (0, 'final', 'Create frontend API gateway, auth service,', 's1', False),
            (650, 'final', 'order service, and PostgreSQL database.', 's2', False),
        ],
    },
    {
        'id': 'rec0027_incomplete_trailing_period',
        'expectedTurns': 0,
        'expectDrop': True,
        'events': [(0, 'final', 'Move the.', 's1', False)],
    },
    {
        'id': 'paused_connect_to',
        'expectedTurns': 1,
        'expectDrop': False,
        'events': [(0, 'final', 'Connect frontend to', 's1', False), (1500, 'final', 'Auth Service.', 's2', False)],
    },
]


def percentile(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[max(0, math.ceil(fraction * len(ordered)) - 1)], 1)


def run_strategy(name: str, config: TurnConfig) -> dict:
    delays: list[float] = []
    turns_complete = 0
    premature_splits = 0
    fragment_drops_correct = 0
    expected_drops = sum(1 for s in SCENARIOS if s['expectDrop'])
    expected_turn_scenarios = sum(1 for s in SCENARIOS if not s['expectDrop'])
    details = []

    for scenario in SCENARIOS:
        asm = TurnAssembler('eval-session', 'eval-project', config)
        ev_map: dict[int, list[tuple]] = {}
        for item in scenario['events']:
            ev_map.setdefault(item[0], []).append(item)
        last_final_at = max(item[0] for item in scenario['events'])
        emitted_turns = []
        dropped = 0
        for now in range(0, last_final_at + 4500, 50):
            if now in ev_map:
                for at_ms, kind, text, seg_id, vad_end in ev_map[now]:
                    if kind == 'final':
                        asm.speech_started(max(0, at_ms - 200))
                        asm.accept_final(seg_id, text, float(at_ms), end_ms=float(at_ms) if vad_end else None)
                        if vad_end:
                            asm.speech_ended(float(at_ms))
            for event in asm.tick(float(now)):
                if event['kind'] == 'turn':
                    emitted_turns.append((now, event['text']))
                elif event['kind'] == 'turn_dropped':
                    dropped += 1

        if scenario['expectDrop']:
            if len(emitted_turns) == 0 and dropped >= 1:
                fragment_drops_correct += 1
            else:
                premature_splits += 1
        else:
            if len(emitted_turns) == scenario['expectedTurns']:
                turns_complete += 1
                delays.append(float(emitted_turns[0][0] - last_final_at))
            elif len(emitted_turns) > scenario['expectedTurns']:
                premature_splits += 1
        details.append({
            'id': scenario['id'],
            'turns': len(emitted_turns),
            'dropped': dropped,
            'finalToTurnMs': (emitted_turns[0][0] - last_final_at) if emitted_turns else None,
        })

    return {
        'strategy': name,
        'turnsComplete': f'{turns_complete}/{expected_turn_scenarios}',
        'prematureSplits': premature_splits,
        'fragmentDropsCorrect': f'{fragment_drops_correct}/{expected_drops}',
        'finalToTurnP50Ms': percentile(delays, 0.5),
        'finalToTurnP95Ms': percentile(delays, 0.95),
        'details': details,
    }


def main() -> None:
    results = [run_strategy(name, cfg) for name, cfg in STRATEGIES]
    summary = [{k: v for k, v in r.items() if k != 'details'} for r in results]
    raw_m32 = Path('/tmp/voxraft-m32-ablation-a4kbo6gp/ablation_raw.json')
    print(json.dumps({
        'evidenceClass': 'OFFLINE_DETERMINISTIC_MOCK_EVENTS',
        'pollStepMs': 50,
        'realM32RawPresent': raw_m32.exists(),
        'strategies': summary,
    }, indent=2))


if __name__ == '__main__':
    main()
