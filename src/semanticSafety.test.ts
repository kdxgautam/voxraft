import { describe, expect, it } from 'vitest';
import { emptyScene, execute, type Action, type Scene } from './scene';
import {
  evaluateSemanticSafety,
  findCanvasCandidates,
  findTechnicalCandidates,
  levenshtein,
  phoneticKey,
  resolveClarificationAnswer,
  type LabelClarificationState,
  type ReferenceClarificationState,
} from './semanticSafety';

const noSelection = { nodeId: null, nodeIds: [], edgeId: null };

function architectureScene(): Scene {
  return execute(emptyScene(), [
    { type: 'SET_DIAGRAM_CONTEXT', diagramType: 'architecture', source: 'explicit' },
    { type: 'ADD_NODE', label: 'Frontend' },
    { type: 'ADD_NODE', label: 'API Gateway' },
    { type: 'ADD_NODE', label: 'Database' },
    { type: 'ADD_NODE', label: 'Auth Service' },
  ]);
}

describe('phonetic and similarity helpers', () => {
  it('computes edit distances and phonetic skeletons deterministically', () => {
    expect(levenshtein('redis', 'radix')).toBe(2);
    expect(phoneticKey('redis')).toBe('rds');
    expect(phoneticKey('radix')).toBe('rdks');
    expect(phoneticKey('kafka')).toBe(phoneticKey('cafka'));
  });

  it('finds Redis candidates for observed Gnani confusions without modifying input', () => {
    const scene = architectureScene();
    for (const heard of ['raisins', 'radish', 'radix', 'reddish']) {
      expect(findTechnicalCandidates(heard, scene)).toContain('Redis');
    }
    expect(findTechnicalCandidates('Redis', scene)).toEqual([]);
  });

  it('finds close existing canvas node candidates for near-miss references', () => {
    const scene = architectureScene();
    expect(findCanvasCandidates('off service', scene).map((n) => n.label)).toContain('Auth Service');
    expect(findCanvasCandidates('happy gateway', scene).map((n) => n.label)).toContain('API Gateway');
    expect(findCanvasCandidates('Auth Service', scene)).toEqual([]);
  });
});

describe('evaluateSemanticSafety policy', () => {
  it('rejects destructive livekit voice commands but allows undo/redo and typed deletes', () => {
    const scene = architectureScene();
    expect(
      evaluateSemanticSafety({ transcript: 'Delete Frontend', source: 'livekit', scene, selection: noSelection, lastApplied: null })
    ).toMatchObject({ kind: 'reject', code: 'destructive_voice' });
    expect(
      evaluateSemanticSafety({ transcript: 'Clear the canvas', source: 'livekit', scene, selection: noSelection, lastApplied: null })
    ).toMatchObject({ kind: 'reject', code: 'destructive_voice' });
    expect(
      evaluateSemanticSafety({ transcript: 'Undo', source: 'livekit', scene, selection: noSelection, lastApplied: null })
    ).toEqual({ kind: 'allow' });
    expect(
      evaluateSemanticSafety({ transcript: 'Delete Frontend', source: 'typed', scene, selection: noSelection, lastApplied: null })
    ).toEqual({ kind: 'allow' });
  });

  it('rejects unsupported style edits clearly while allowing valid colors, shapes, and frozen cases', () => {
    const scene = architectureScene();
    const res = evaluateSemanticSafety({
      transcript: 'Make this believe.',
      source: 'livekit',
      scene,
      selection: noSelection,
      lastApplied: null,
    });
    expect(res).toMatchObject({ kind: 'reject', code: 'unsupported_style' });

    for (const valid of [
      'Make Frontend blue',
      'Make the API Gateway a diamond',
      'Make this blue',
      'Make these green',
      'Make that red',
      'Make the database orange',
      'Make this diagram easier to read',
      'Make the diagram look nicer',
      'Make me a sandwich',
    ]) {
      expect(
        evaluateSemanticSafety({ transcript: valid, source: 'livekit', scene, selection: noSelection, lastApplied: null }),
        valid
      ).toEqual({ kind: 'allow' });
    }
  });

  it('clarifies uncertain voice ADD_NODE labels and preserves custom nodes when typed or kept', () => {
    const scene = architectureScene();
    for (const heard of ['Add raisins.', 'Add radish.']) {
      const decision = evaluateSemanticSafety({
        transcript: heard,
        source: 'livekit',
        scene,
        selection: noSelection,
        lastApplied: null,
      });
      expect(decision.kind).toBe('clarify_label');
      if (decision.kind === 'clarify_label') {
        expect(decision.suggestedLabels[0]).toBe('Redis');
        expect(decision.mode).toBe('add');
      }
    }

    // Typed arbitrary custom nodes always go straight through.
    expect(
      evaluateSemanticSafety({ transcript: 'Add Zephyr', source: 'typed', scene, selection: noSelection, lastApplied: null })
    ).toEqual({ kind: 'allow' });
    expect(
      evaluateSemanticSafety({ transcript: 'Add raisins', source: 'typed', scene, selection: noSelection, lastApplied: null })
    ).toEqual({ kind: 'allow' });

    // Unfamiliar single word on Architecture via voice previews without guessing.
    const unfamiliar = evaluateSemanticSafety({
      transcript: 'Add Zephyr',
      source: 'livekit',
      scene,
      selection: noSelection,
      lastApplied: null,
    });
    expect(unfamiliar).toMatchObject({ kind: 'clarify_label', proposedLabel: 'Zephyr', suggestedLabels: [] });

    // Mind map / brainstorming skip unfamiliar single-word preview.
    const mindmap = execute(emptyScene(), [{ type: 'SET_DIAGRAM_CONTEXT', diagramType: 'mindmap', source: 'explicit' }]);
    expect(
      evaluateSemanticSafety({ transcript: 'Add Ideas', source: 'livekit', scene: mindmap, selection: noSelection, lastApplied: null })
    ).toEqual({ kind: 'allow' });
  });

  it('clarifies uncertain voice correction replacements and lets accurate Redis pass through', () => {
    const before = architectureScene();
    const actions: Action[] = [{ type: 'ADD_NODE', label: 'Kafka' }];
    const after = execute(before, actions);
    const lastApplied = { command: 'Add Kafka', actions, after };

    const bad = evaluateSemanticSafety({
      transcript: 'No. Use radix instead.',
      source: 'livekit',
      scene: after,
      selection: noSelection,
      lastApplied,
    });
    expect(bad).toMatchObject({
      kind: 'clarify_label',
      mode: 'replace',
      proposedLabel: 'radix',
      previousLabel: 'Kafka',
    });
    if (bad.kind === 'clarify_label') {
      expect(bad.suggestedLabels[0]).toBe('Redis');
    }

    expect(
      evaluateSemanticSafety({
        transcript: 'No, use Redis instead',
        source: 'livekit',
        scene: after,
        selection: noSelection,
        lastApplied,
      })
    ).toEqual({ kind: 'allow' });
  });

  it('clarifies near-miss existing canvas references and allows exact references', () => {
    const scene = architectureScene();
    const nearMiss = evaluateSemanticSafety({
      transcript: 'Connect frontend to off service',
      source: 'livekit',
      scene,
      selection: noSelection,
      lastApplied: null,
    });
    expect(nearMiss).toMatchObject({
      kind: 'clarify_reference',
      heardReference: 'off service',
      candidateLabels: ['Auth Service'],
    });
    expect(
      evaluateSemanticSafety({
        transcript: 'Move the. API gateway above the database.',
        source: 'livekit',
        scene,
        selection: noSelection,
        lastApplied: null,
      })
    ).toEqual({ kind: 'allow' });
  });

  it('resolves label and reference clarifications accurately including keep-as-heard', () => {
    const addPending: LabelClarificationState = {
      kind: 'confirm_label',
      proposedLabel: 'raisins',
      suggestedLabels: ['Redis'],
      question: 'Did you mean Redis?',
      command: 'Add raisins.',
      mode: 'add',
    };
    expect(resolveClarificationAnswer(addPending, 'yes')).toEqual({ command: 'Add Redis' });
    expect(resolveClarificationAnswer(addPending, 'Redis')).toEqual({ command: 'Add Redis' });
    expect(resolveClarificationAnswer(addPending, 'keep raisins')).toEqual({ command: 'Add raisins' });
    expect(resolveClarificationAnswer(addPending, 'keep it')).toEqual({ command: 'Add raisins' });

    const replacePending: LabelClarificationState = {
      ...addPending,
      proposedLabel: 'radix',
      command: 'No. Use radix instead.',
      mode: 'replace',
      previousLabel: 'Kafka',
    };
    expect(resolveClarificationAnswer(replacePending, 'Redis')).toEqual({ command: 'No, use Redis instead' });
    expect(resolveClarificationAnswer(replacePending, 'keep radix')).toEqual({ command: 'No, use radix instead' });

    const refPending: ReferenceClarificationState = {
      kind: 'confirm_reference',
      heardReference: 'off service',
      candidateIds: ['id-auth'],
      candidateLabels: ['Auth Service'],
      question: 'Did you mean Auth Service?',
      command: 'Connect frontend to off service',
    };
    expect(resolveClarificationAnswer(refPending, 'yes')).toEqual({
      command: 'Connect frontend to Auth Service',
    });
    expect(resolveClarificationAnswer(refPending, 'first')).toEqual({
      command: 'Connect frontend to Auth Service',
    });
    expect('error' in resolveClarificationAnswer(refPending, 'unknown node')).toBe(true);
  });
});
