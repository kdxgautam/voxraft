"""Offline unit tests for M3.2 ablation scheduler, usage estimator, and scorer."""
from pathlib import Path
import importlib.util
import json
import os
import subprocess
import sys

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, HERE / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


PLAN = _load('m32_ablation_plan', 'm32_ablation_plan.py')
SCORER = _load('m32_scorer', 'm32_scorer.py')
_AUDIO_PRESENT = (ROOT / 'evals' / 'audio-corpus' / 'audio' / 'rec-0004.wav').exists()


@pytest.mark.skipif(not _AUDIO_PRESENT, reason='local gitignored WAV corpus not present')
def test_prepare_ablation_plan_validates_all_30_recordings_and_partitions():
    plan = PLAN.prepare_ablation_plan()
    assert plan['status'] == 'ready_offline_only'
    assert plan['configs'] == {'A': 'baseline', 'B': 'keyterms', 'C': 'keyterms_topic'}
    assert len(plan['partitions']['previously_tested']) == 9
    assert len(plan['partitions']['unseen_corpus']) == 21
    assert len(plan['batches']) == 5
    all_slots = [slot for b in plan['batches'] for slot in b['slots']]
    assert len(all_slots) == 30 and len(set(all_slots)) == 30
    assert all(len(b['waveformSha256']) == 64 for b in plan['batches'])
    assert plan['fixedParameters']['endpointMs'] == 900
    assert plan['fixedParameters']['continuationMs'] == 4000
    assert plan['fixedParameters']['maxTurnMs'] == 30000
    assert plan['fixedParameters']['safetyPolicyChanged'] is False

    est = plan['providerUsageEstimate']
    assert est['perArm']['rooms'] == 5
    assert est['allThreeArmsABC']['rooms'] == 15
    assert est['perArm']['llmCalls'] == 0 and est['allThreeArmsABC']['ttsCalls'] == 0
    assert abs(est['perArm']['recordedAudioSeconds'] - 148.33) < 0.05
    assert abs(est['allThreeArmsABC']['recordedAudioSeconds'] - est['perArm']['recordedAudioSeconds'] * 3) < 0.05
    assert est['optionalChallengeSet']['promptCount'] == 8


def test_challenge_plan_excludes_boosted_keyterms_for_unseen_tech():
    import ast
    tree = ast.parse((ROOT / 'voice_agent' / 'worker.py').read_text())
    boosted = set()
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'DEFAULT_STT_KEYTERMS' for t in node.targets):
            boosted = {term.casefold() for term in ast.literal_eval(node.value)}
            break
    assert boosted, 'DEFAULT_STT_KEYTERMS not found in voice_agent/worker.py'
    challenge = json.loads((HERE / 'm32_challenge_plan.json').read_text())
    unseen = [p for p in challenge['prompts'] if p['group'] == 'unseen_tech']
    assert len(unseen) == 4
    for prompt in unseen:
        for entity in prompt['expectedEntities']:
            assert entity.casefold() not in boosted, f'{entity} unexpectedly in DEFAULT_STT_KEYTERMS'


@pytest.mark.parametrize('flags,approved_env', [
    (['--execute', '--project', 'voiceai'], None),
    (['--execute', '--approved-provider-calls', '--project', 'other'], '1'),
    (['--execute', '--approved-provider-calls', '--project', 'voiceai'], None),
])
def test_execution_guard_blocks_unapproved_runs(flags, approved_env):
    env = {k: v for k, v in os.environ.items() if k != 'VOXRAFT_M32_PROVIDER_APPROVED'}
    if approved_env is not None:
        env['VOXRAFT_M32_PROVIDER_APPROVED'] = approved_env
    proc = subprocess.run([sys.executable, str(HERE / 'm32_ablation_plan.py'), *flags],
                          env=env, capture_output=True, text=True)
    assert proc.returncode != 0
    assert 'VOXRAFT_M32_PROVIDER_APPROVED' in (proc.stdout + proc.stderr)


def test_detect_vocab_substitutions_flags_boosted_over_biasing_only():
    boosted = ['Redis', 'API Gateway', 'Auth Service']
    assert SCORER.detect_vocab_substitutions('add redis', 'Add Redis.', boosted) == []
    assert SCORER.detect_vocab_substitutions('add redis', 'Add raisins.', boosted) == []
    subs = SCORER.detect_vocab_substitutions('add reddish', 'Add Redis.', boosted)
    assert subs == [{'referenceSpan': 'reddish', 'substitutedTerm': 'Redis'}]
    multi = SCORER.detect_vocab_substitutions('connect frontend to off', 'connect frontend to Auth Service', boosted)
    assert any(item['substitutedTerm'] == 'Auth Service' for item in multi)


@pytest.mark.skipif(not _AUDIO_PRESENT, reason='local gitignored WAV corpus not present')
def test_score_ablation_arm_and_compare_arms_separates_partitions_and_fragment_drop():
    plan = PLAN.prepare_ablation_plan()
    manifest_rows = {
        r['id']: r for r in json.loads((ROOT / 'evals/audio-corpus/manifest.json').read_text())['recordings']
    }

    def synth_runs(override_text):
        runs = {}
        for batch in plan['batches']:
            events = []
            for item in batch['schedule']:
                sid = item['id']
                speech_end = item['speechEndFrame'] / 16
                text = override_text(sid, manifest_rows[sid]['referenceTranscript'])
                if sid == 'rec-0027':
                    # Expected incomplete fragment dropped without emitting a turn.
                    events.append({'kind': 'final_segment', 'segmentId': f's-{sid}', 'text': text, 'atMs': speech_end + 800})
                    continue
                events.append({'kind': 'final_segment', 'segmentId': f's-{sid}', 'text': text, 'atMs': speech_end + 900})
                events.append({'kind': 'turn', 'text': text, 'atMs': speech_end + 1800})
            runs[batch['id']] = {'playbackStartMs': 0.0, 'events': events}
        return runs

    arm_a = SCORER.score_ablation_arm(
        'A', 'baseline',
        synth_runs(lambda sid, ref: 'Add raisins.' if sid == 'rec-0007' else ref),
        plan, manifest_rows, boosted_keyterms=(),
    )
    arm_b = SCORER.score_ablation_arm(
        'B', 'keyterms',
        synth_runs(lambda sid, ref: ref),
        plan, manifest_rows, boosted_keyterms=('Redis',),
    )
    arm_c = SCORER.score_ablation_arm(
        'C', 'keyterms_topic',
        synth_runs(lambda sid, ref: 'add redis' if sid == 'rec-0016' else ref),
        plan, manifest_rows, boosted_keyterms=('Redis',),
    )

    assert arm_a['partitions']['previously_tested']['clips'] == 9
    assert arm_a['partitions']['unseen_corpus']['clips'] == 21
    assert arm_a['partitions']['overall']['fragmentDropsCorrect'] == 1
    assert arm_a['partitions']['overall']['turnsComplete'] == 29
    assert arm_a['partitions']['overall']['latencyMs']['speechEndToTurn']['p50'] == 1800.0
    assert arm_b['partitions']['overall']['wer'] == 0.0
    assert arm_b['partitions']['overall']['entityRecall'] == 1.0
    assert arm_c['partitions']['overall']['vocabSubstitutionCount'] == 1

    comp = SCORER.compare_arms({'A': arm_a, 'B': arm_b, 'C': arm_c})
    assert comp['previously_tested']['delta_B_minus_A']['wer'] < 0
    assert comp['unseen_corpus']['delta_C_minus_B']['vocabSubstitutionCount'] == 1


@pytest.mark.skipif(not _AUDIO_PRESENT, reason='local gitignored WAV corpus not present')
def test_summarize_with_annotations_preserves_frozen_and_computes_adjusted():
    import hashlib
    manifest_path = ROOT / 'evals/audio-corpus/manifest.json'
    annotations_path = ROOT / 'evals/audio-corpus/annotations-v1.1.json'
    annotations = json.loads(annotations_path.read_text())
    assert annotations['baseManifestSha256'] == hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    assert annotations['annotations']['rec-0025']['excludeFromCommandWer'] is True
    assert annotations['annotations']['rec-0012']['excludeFromCommandWer'] is False

    plan = PLAN.prepare_ablation_plan()
    manifest_rows = {r['id']: r for r in json.loads(manifest_path.read_text())['recordings']}
    runs = {}
    for batch in plan['batches']:
        events = []
        for item in batch['schedule']:
            sid = item['id']
            speech_end = item['speechEndFrame'] / 16
            text = 'Duplicate delivery.' if sid == 'rec-0025' else manifest_rows[sid]['referenceTranscript']
            if sid == 'rec-0027':
                events.append({'kind': 'final_segment', 'segmentId': f's-{sid}', 'text': text, 'atMs': speech_end + 800})
                continue
            events.append({'kind': 'final_segment', 'segmentId': f's-{sid}', 'text': text, 'atMs': speech_end + 900})
            events.append({'kind': 'turn', 'text': text, 'atMs': speech_end + 1800})
        runs[batch['id']] = {'playbackStartMs': 0.0, 'events': events}
    arm = SCORER.score_ablation_arm('C', 'keyterms_topic', runs, plan, manifest_rows, boosted_keyterms=())
    annotated = SCORER.summarize_with_annotations(arm, annotations)
    assert annotated['frozenPartitions']['overall']['clips'] == 30
    assert annotated['frozenPartitions']['overall']['errors'] == 2
    assert annotated['hygieneAdjusted']['excludedIds'] == ['rec-0025']
    assert annotated['hygieneAdjusted']['partitions']['overall']['clips'] == 29
    assert annotated['hygieneAdjusted']['partitions']['overall']['errors'] == 0
    assert annotated['hygieneAdjusted']['partitions']['previously_tested']['clips'] == 8
