import { describe, expect, it } from 'vitest';
import {
  CLARIFICATION_TTL_MS,
  createClarificationId,
  isCancelUtterance,
  isReplacementCommand,
  validatePendingClarification,
  type PendingClarification,
} from './clarification';
import { clarifyActions, emptyScene, execute } from './scene';

function baseScene() {
  return execute(emptyScene(), [
    { type: 'SET_DIAGRAM_CONTEXT', diagramType: 'architecture', source: 'explicit' },
    { type: 'ADD_NODE', label: 'Frontend' },
    { type: 'ADD_NODE', label: 'Database' },
    { type: 'ADD_NODE', label: 'Auth Service' },
  ]);
}

function makeNodeClarification(overrides: Partial<Extract<PendingClarification, { kind: 'node' }>> = {}): Extract<PendingClarification, { kind: 'node' }> {
  const scene = baseScene();
  return {
    kind: 'node',
    id: createClarificationId(),
    originatingCommandId: 'voice:00000000-0000-4000-8000-000000000001',
    projectId: 'proj-1',
    sessionId: 'sess-1',
    sceneRevision: 4,
    createdAt: 1000,
    expiresAt: 1000 + CLARIFICATION_TTL_MS,
    candidateIds: [scene.nodes[0].id],
    question: 'Which node do you mean?',
    command: 'Make this blue',
    actions: [{ type: 'UPDATE_NODE', target: 'this', color: 'blue' }],
    reference: 'this',
    mode: 'fallback',
    ...overrides,
  };
}

describe('clarification state machine', () => {
  it('validates project isolation, TTL expiration, revision binding, and candidate existence', () => {
    const scene = baseScene();
    const pending = makeNodeClarification({ candidateIds: [scene.nodes[0].id] });

    expect(
      validatePendingClarification(pending, { projectId: 'proj-1', scene, sceneRevision: 4, now: 2000 })
    ).toEqual({ valid: true });

    expect(
      validatePendingClarification(pending, { projectId: 'proj-2', scene, sceneRevision: 4, now: 2000 })
    ).toMatchObject({ valid: false, reason: 'project_mismatch' });

    expect(
      validatePendingClarification(pending, { projectId: 'proj-1', scene, sceneRevision: 4, now: pending.expiresAt + 1 })
    ).toMatchObject({ valid: false, reason: 'expired' });

    expect(
      validatePendingClarification(pending, { projectId: 'proj-1', scene, sceneRevision: 5, now: 2000 })
    ).toMatchObject({ valid: false, reason: 'scene_changed' });

    const deletedScene = { ...scene, nodes: scene.nodes.slice(1) };
    expect(
      validatePendingClarification(pending, { projectId: 'proj-1', scene: deletedScene, sceneRevision: 4, now: 2000 })
    ).toMatchObject({ valid: false, reason: 'candidates_stale' });
  });

  it('rejects confirm_reference when a candidate node was renamed', () => {
    const scene = baseScene();
    const refPending: PendingClarification = {
      kind: 'confirm_reference',
      id: createClarificationId(),
      originatingCommandId: 'voice:00000000-0000-4000-8000-000000000002',
      projectId: 'proj-1',
      sceneRevision: 4,
      createdAt: 1000,
      expiresAt: 1000 + CLARIFICATION_TTL_MS,
      candidateIds: [scene.nodes[2].id],
      candidateLabels: ['Auth Service'],
      heardReference: 'off service',
      question: 'Did you mean “Auth Service”?',
      command: 'Connect Frontend to off service',
    };
    const renamed = {
      ...scene,
      nodes: scene.nodes.map((n, i) => (i === 2 ? { ...n, label: 'Identity Service' } : n)),
    };
    expect(
      validatePendingClarification(refPending, { projectId: 'proj-1', scene: renamed, sceneRevision: 4, now: 2000 })
    ).toMatchObject({ valid: false, reason: 'candidates_stale' });
  });

  it('recognizes cancellation phrases cleanly', () => {
    for (const phrase of ['cancel', 'Cancel.', 'never mind', 'skip', 'forget it', 'stop']) {
      expect(isCancelUtterance(phrase), phrase).toBe(true);
    }
    expect(isCancelUtterance('Frontend')).toBe(false);
    expect(isCancelUtterance('Add Redis')).toBe(false);
  });

  it('distinguishes replacement commands from valid clarification answers', () => {
    const labelPending: PendingClarification = {
      kind: 'confirm_label',
      id: createClarificationId(),
      originatingCommandId: 'voice:00000000-0000-4000-8000-000000000003',
      projectId: 'proj-1',
      sceneRevision: 4,
      createdAt: 1000,
      expiresAt: 1000 + CLARIFICATION_TTL_MS,
      candidateIds: [],
      proposedLabel: 'raisins',
      suggestedLabels: ['Redis'],
      mode: 'add',
      question: 'Did you mean “Redis”?',
      command: 'Add raisins.',
    };

    for (const answer of ['Frontend', 'Redis', 'raisins', 'yes', 'confirm', 'keep raisins', 'second one', 'this one']) {
      expect(isReplacementCommand(labelPending, answer), answer).toBe(false);
    }
    for (const fresh of [
      'Add Kafka',
      'Connect Frontend to Auth Service',
      'Move API Gateway above Database',
      'Rename Frontend to Web App',
      'Make Frontend blue',
      'Undo',
      'Redo',
      'Review this diagram',
    ]) {
      expect(isReplacementCommand(labelPending, fresh), fresh).toBe(true);
    }
  });

  it('resolves STT-punctuated voice clarification answers cleanly', () => {
    const scene = execute(emptyScene(), [
      { type: 'ADD_NODE', label: 'Redis' },
      { type: 'ADD_NODE', label: 'Database' },
      { type: 'ADD_NODE', label: 'Database' },
    ]);
    const redisId = scene.nodes[0].id;
    const dbIds = [scene.nodes[1].id, scene.nodes[2].id];

    const byName = clarifyActions(
      scene,
      [{ type: 'UPDATE_NODE', target: 'this', color: 'blue' }],
      'this',
      [redisId, dbIds[0]],
      'Redis.',
      null
    );
    expect(byName).toEqual([{ type: 'UPDATE_NODE', target: redisId, color: 'blue' }]);

    const byOrdinal = clarifyActions(
      scene,
      [{ type: 'UPDATE_NODE', target: 'database', color: 'orange' }],
      'database',
      dbIds,
      'second one.',
      null
    );
    expect(byOrdinal).toEqual([{ type: 'UPDATE_NODE', target: dbIds[1], color: 'orange' }]);

    const bySelection = clarifyActions(
      scene,
      [{ type: 'UPDATE_NODE', target: 'database', color: 'green' }],
      'database',
      dbIds,
      'this one.',
      dbIds[0]
    );
    expect(bySelection).toEqual([{ type: 'UPDATE_NODE', target: dbIds[0], color: 'green' }]);
  });
});
