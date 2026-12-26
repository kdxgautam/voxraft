"""Format tests for the Command Activity parser in eval_baseline.py.

The lines below are SYNTHETIC and exist only to pin the log format that App.tsx writes
(commitPlanned and the voice onExecute callback). They are not measurements and must never be
reported as results.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import eval_baseline as baseline

VOICE = 'Voice stream · total ~3000 ms · speech 700 ms · recognition 800 ms · queue 1 ms · command + view ~1500 ms'
PLANNER = 'Add Redis · AI planner · plan 1471 ms · scene 3 ms · view ~16 ms'
LOCAL = 'Add Kafka · local parser · plan 99 ms · scene 2 ms · view ~17 ms'


def test_parses_voice_and_command_lines_and_derives_end_of_speech_to_canvas():
    summary = baseline.summarize_activity([VOICE, PLANNER, LOCAL, 'Accepted layout critique'])
    voice = summary['voice']['stream']
    assert voice['total']['n'] == 1 and voice['total']['p50'] == 3000
    assert voice['end_of_speech_to_canvas']['p50'] == 2300
    assert summary['voice']['rest']['total']['n'] == 0
    assert summary['commands']['AI planner']['plan']['p50'] == 1471
    assert summary['commands']['local parser']['view']['p50'] == 17
    assert summary['unparsedLines'] == 1


def test_accepts_an_exported_project_json_with_logs(tmp_path):
    export = tmp_path / 'project.json'
    export.write_text(json.dumps({'format': 'bolcanvas-project', 'logs': [{'text': VOICE}, {'text': LOCAL}]}))
    summary = baseline.summarize_activity(baseline.activity_lines(export))
    assert summary['voice']['stream']['speech']['n'] == 1
    assert summary['commands']['local parser']['plan']['n'] == 1


def test_percentiles_use_nearest_rank_and_empty_input_reports_nothing():
    lines = [f'Voice rest · total ~{value} ms · speech 100 ms · recognition 10 ms · queue 0 ms · command + view ~{value - 110} ms' for value in range(1000, 1020)]
    row = baseline.summarize_activity(lines)['voice']['rest']['total']
    assert (row['n'], row['p50'], row['p95']) == (20, 1009, 1018)
    assert baseline.summarize_activity([])['voice']['stream']['total']['p50'] is None
