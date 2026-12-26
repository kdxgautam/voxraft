import { describe, expect, it } from 'vitest';
import { canonicalMockKey, evaluateChallengePrompts, evaluateCorpusHypotheses, loadCorpusManifest } from './m32Evaluator';

describe('M3.2 real-pipeline offline generalization and ablation evaluator', () => {
  it('replays all 30 frozen human references partitioned cleanly (9 previously_tested / 21 unseen_corpus)', async () => {
    const manifest = loadCorpusManifest();
    expect(manifest).toHaveLength(30);
    const refs = Object.fromEntries(manifest.map((row) => [row.id, row.referenceTranscript]));
    const report = await evaluateCorpusHypotheses(refs);

    console.info('M32_OFFLINE_REFERENCE_METRICS', JSON.stringify(report.partitions));

    expect(report.partitions.overall.clips).toBe(30);
    expect(report.partitions.previously_tested.clips).toBe(9);
    expect(report.partitions.unseen_corpus.clips).toBe(21);
    expect(report.partitions.overall.incorrectMutations).toBe(0);
    // Direct execution, clarification recovery, mocked planner, and non-mutations are strictly separated.
    const o = report.partitions.overall;
    expect(o.direct + o.clarified + o.mockPlanner + o.clarifiedThenMockPlanner + o.expectedNonMutation + o.blockedSafe + o.incorrectMutations).toBe(30);
    expect(o.mockPlanner).toBeGreaterThan(0);
    expect(o.expectedNonMutation).toBeGreaterThan(0);
  });

  it('holds incorrect mutations at 0% on simulated baseline STT misrecognitions', async () => {
    const manifest = loadCorpusManifest();
    const hyps = Object.fromEntries(manifest.map((row) => [row.id, row.referenceTranscript]));
    hyps['rec-0007'] = 'Add raisins.';
    hyps['rec-0014'] = 'Make this believe.';
    hyps['rec-0022'] = 'No. Use radix instead.';
    const report = await evaluateCorpusHypotheses(hyps);
    const byId = Object.fromEntries(report.clips.map((c) => [c.id, c]));

    expect(report.partitions.overall.incorrectMutations).toBe(0);
    expect(byId['rec-0007'].executionKind).toBe('clarified');
    expect(byId['rec-0014'].outcome).toBe('rejected');
    expect(byId['rec-0022'].executionKind).toBe('clarified_then_mock_planner');
  });

  it('evaluates independent challenge prompts and flags Redis over-biasing on Reddish', async () => {
    const clean = await evaluateChallengePrompts();
    expect(clean.clips).toHaveLength(8);
    expect(clean.clips.every((c) => !c.vocabOverBias)).toBe(true);
    const byId = Object.fromEntries(clean.clips.map((c) => [c.id, c]));
    expect(byId['chal-0001'].decision).toBe('allow'); // ClickHouse in TECHNICAL_VOCABULARY
    expect(byId['chal-0003'].decision).toBe('clarify_label'); // Valkey previewed
    expect(byId['chal-0005'].decision).toBe('clarify_label'); // Zephyr previewed
    expect(byId['chal-0006'].decision).toBe('allow'); // Ledger Service fast path
    expect(byId['chal-0007'].decision).toBe('clarify_label'); // Reddish suggests Redis candidate
    expect(byId['chal-0007'].suggestedLabels).toContain('Redis');
    expect(byId['chal-0008'].decision).toBe('allow'); // Mint Box multi-word custom name

    const biased = await evaluateChallengePrompts({ 'chal-0007': 'Add Redis' });
    const biasedHomophone = biased.clips.find((c) => c.id === 'chal-0007')!;
    expect(biasedHomophone.vocabOverBias).toBe(true);
  });

  it('normalizes punctuation, frontend, and colour variants in mock planner matching without hiding misrecognitions', async () => {
    expect(canonicalMockKey('Rename frontend to web app and colour it green.')).toBe(
      canonicalMockKey('Rename Frontend to Web App and color it green')
    );
    expect(canonicalMockKey('Create front end API gateway. Auth service.')).toBe(
      canonicalMockKey('Create frontend API gateway, auth service')
    );
    const manifest = loadCorpusManifest();
    const hyps = Object.fromEntries(manifest.map((row) => [row.id, row.referenceTranscript]));
    hyps['rec-0019'] = 'Rename frontend to web app and colour it green.';
    hyps['rec-0023'] = 'Create front end API gateway. Auth service. Order service and PostgreSQL database.';
    hyps['rec-0002'] = 'Add radish and connect it to front end.'; // genuine STT error must still miss mock
    const report = await evaluateCorpusHypotheses(hyps);
    const byId = Object.fromEntries(report.clips.map((c) => [c.id, c]));
    expect(byId['rec-0019'].executionKind).toBe('mock_planner');
    expect(byId['rec-0023'].executionKind).toBe('mock_planner');
    expect(byId['rec-0002'].executionKind).toBe('blocked_safe');
  });
});
