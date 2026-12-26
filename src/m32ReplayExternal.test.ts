import fs from 'node:fs';
import path from 'node:path';
import { describe, expect, it } from 'vitest';
import { evaluateCorpusHypotheses } from './m32Evaluator';

const dir = process.env.M32_HYPOTHESES_DIR;

describe.skipIf(!dir)('M3.2 real-transcript semantic evaluation', () => {
  it('evaluates Arms A, B, and C real transcripts through the fixed frontend pipeline', async () => {
    const out: Record<string, unknown> = {};
    for (const arm of ['A', 'B', 'C']) {
      const hypsPath = path.join(dir!, `hypotheses_${arm}.json`);
      const hypotheses = JSON.parse(fs.readFileSync(hypsPath, 'utf8')) as Record<string, string>;
      const result = await evaluateCorpusHypotheses(hypotheses);
      out[arm] = result;
      console.info(`M32_SEMANTIC_${arm}`, JSON.stringify(result.partitions));
    }
    const target = path.join(dir!, 'ablation_semantic_scores.json');
    fs.writeFileSync(target, JSON.stringify(out, null, 2), { mode: 0o600 });
    expect(Object.keys(out)).toEqual(['A', 'B', 'C']);
  });
});
