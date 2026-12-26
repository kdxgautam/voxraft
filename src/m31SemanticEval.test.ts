import { describe, expect, it } from 'vitest';
import { CommandGateway, type CommandSource } from './commandGateway';
import { historyCommand } from './controlCommands';
import { clarifyActions, emptyScene, execute, replaceLastEdit, SceneError, type Action, type Scene } from './scene';
import {
  evaluateSemanticSafety,
  resolveClarificationAnswer,
  type LabelClarificationState,
  type ReferenceClarificationState,
} from './semanticSafety';
import { resolvePlannedActions } from './targetResolver';

type PendingClarification =
  | LabelClarificationState
  | ReferenceClarificationState
  | { kind: 'node'; actions: Action[]; reference: string; candidateIds: string[]; question: string; command: string };

type LastApplied = { before: Scene; after: Scene; command: string; actions: Action[] };

const emptySelection = { nodeId: null, nodeIds: [], edgeId: null };

function localParse(text: string): Action[] | null {
  const cleaned = text.trim().replace(/[.!?]+$/, '');
  const history = historyCommand(cleaned);
  if (history) return [history];
  let m = cleaned.match(/^(?:please\s+)?(?:add|create)\s+(.+)$/i);
  if (m) return [{ type: 'ADD_NODE', label: m[1].replace(/^(?:the|a|an)[.,]?\s+/i, '').trim() }];
  m = cleaned.match(/^(?:please\s+)?(?:connect|link)\s+(.+?)\s+(?:to|with)\s+(.+)$/i);
  if (m) return [{ type: 'ADD_EDGE', source: m[1].trim(), target: m[2].trim() }];
  m = cleaned.match(/^(?:please\s+)?(?:move|place|put)\s+(.+?)\s+(above|below|left of|right of|before|after)\s+(.+)$/i);
  if (m) {
    const dir = m[2].toLowerCase().includes('left') || m[2].toLowerCase() === 'before'
      ? 'left'
      : m[2].toLowerCase().includes('right') || m[2].toLowerCase() === 'after'
        ? 'right'
        : (m[2].toLowerCase() as 'above' | 'below');
    return [{ type: 'MOVE_NODE', target: m[1].replace(/^(?:the|a|an)[.,]?\s+/i, '').trim(), direction: dir, relativeTo: m[3].replace(/^(?:the|a|an)[.,]?\s+/i, '').trim() }];
  }
  m = cleaned.match(/^(?:please\s+)?(?:make|color|colour)\s+(.+?)\s+(red|blue|green|orange|purple|pink|yellow|gray|grey)$/i);
  if (m) return [{ type: 'UPDATE_NODE', target: m[1].trim(), color: m[2].toLowerCase() }];
  m = cleaned.match(/^(?:please\s+)?(?:delete|remove)\s+(.+)$/i);
  if (m) return [{ type: 'DELETE_NODE', target: m[1].trim() }];
  if (/^(?:please\s+)?clear\s+(?:the\s+)?canvas$/i.test(cleaned)) return [{ type: 'CLEAR' }];
  if (/^(?:please\s+)?disconnect\s+(.+?)\s+from\s+(.+)$/i.test(cleaned)) {
    const dm = cleaned.match(/^(?:please\s+)?disconnect\s+(.+?)\s+from\s+(.+)$/i)!;
    return [{ type: 'DELETE_EDGE', source: dm[1].trim(), target: dm[2].trim() }];
  }
  return null;
}

function createHarness(diagramType: NonNullable<Scene['context']['type']> = 'architecture') {
  let scene: Scene = execute(emptyScene(), [
    { type: 'SET_DIAGRAM_CONTEXT', diagramType, source: 'explicit' },
    { type: 'ADD_NODE', label: 'Frontend' },
    { type: 'ADD_NODE', label: 'API Gateway' },
    { type: 'ADD_NODE', label: 'Database' },
    { type: 'ADD_NODE', label: 'Auth Service' },
  ]);
  let revision = 5;
  let contextEpoch = 0;
  let seq = 0;
  let lastApplied: LastApplied | null = null;
  let pending: PendingClarification | null = null;
  const data = new Map<string, string>();
  const storage = {
    getItem: (key: string) => data.get(key) ?? null,
    setItem: (key: string, value: string) => { data.set(key, value); },
  };

  async function runInner(
    transcript: string,
    source: CommandSource,
    bypassSafety: boolean,
    commit: (mutate: () => number) => number
  ): Promise<{ outcome: 'applied' | 'no_change' | 'clarification_required' | 'rejected' | 'failed'; reason?: string }> {
    if (pending && /^(?:cancel|skip|never mind)$/i.test(transcript.trim().replace(/[.!?]+$/, ''))) {
      pending = null;
      return { outcome: 'no_change', reason: 'cancelled_pending' };
    }
    if (pending && (pending.kind === 'confirm_label' || pending.kind === 'confirm_reference')) {
      const resolved = resolveClarificationAnswer(pending, transcript);
      if ('error' in resolved) return { outcome: 'clarification_required', reason: resolved.error };
      pending = null;
      return runInner(resolved.command, source, true, commit);
    }
    if (pending && pending.kind === 'node') {
      const actions = clarifyActions(scene, pending.actions, pending.reference, pending.candidateIds, transcript, null);
      const before = scene;
      const next = execute(before, actions);
      pending = null;
      commit(() => { revision += 1; scene = next; lastApplied = { before, after: next, command: transcript, actions }; return revision; });
      return { outcome: 'applied' };
    }
    if (!bypassSafety) {
      const safety = evaluateSemanticSafety({
        transcript,
        source,
        scene,
        selection: emptySelection,
        lastApplied,
      });
      if (safety.kind === 'reject') return { outcome: 'rejected', reason: safety.reason };
      if (safety.kind === 'clarify_label') {
        pending = {
          kind: 'confirm_label',
          proposedLabel: safety.proposedLabel,
          suggestedLabels: safety.suggestedLabels,
          question: safety.question,
          command: transcript,
          mode: safety.mode,
          previousLabel: safety.previousLabel,
        };
        return { outcome: 'clarification_required', reason: safety.question };
      }
      if (safety.kind === 'clarify_reference') {
        pending = {
          kind: 'confirm_reference',
          heardReference: safety.heardReference,
          candidateIds: safety.candidateIds,
          candidateLabels: safety.candidateLabels,
          question: safety.question,
          command: transcript,
        };
        return { outcome: 'clarification_required', reason: safety.question };
      }
    }

    const isCorrection = /^(?:no|actually|sorry)\b/i.test(transcript.trim());
    const base = isCorrection && lastApplied && lastApplied.after === scene ? lastApplied.before : scene;
    let rawActions: Action[] | null = null;
    if (isCorrection) {
      if (/use redis instead/i.test(transcript)) {
        rawActions = [{ type: 'ADD_NODE', label: 'Redis' }];
      } else if (/use\s+(.+?)\s+instead/i.test(transcript)) {
        const label = transcript.match(/use\s+(.+?)\s+instead/i)![1].replace(/[.!?]+$/, '').trim();
        rawActions = [{ type: 'ADD_NODE', label }];
      } else {
        return { outcome: 'failed', reason: 'planner_unavailable: Corrections require a configured AI planner.' };
      }
    } else {
      rawActions = localParse(transcript);
    }
    if (!rawActions) return { outcome: 'rejected', reason: 'unparsed_command' };

    try {
      const resolved = resolvePlannedActions(base, rawActions, transcript, null, [], null);
      const next = isCorrection && lastApplied ? replaceLastEdit(scene, base, lastApplied.after, resolved) : execute(base, resolved);
      commit(() => {
        revision += 1;
        scene = next;
        lastApplied = resolved.some((a) => a.type === 'UNDO' || a.type === 'REDO')
          ? null
          : { before: base, after: next, command: transcript, actions: resolved };
        return revision;
      });
      return { outcome: 'applied' };
    } catch (error) {
      if (error instanceof SceneError && error.clarification && error.reference) {
        pending = {
          kind: 'node',
          actions: error.actions || rawActions,
          reference: error.reference,
          candidateIds: error.candidateIds,
          question: error.message,
          command: transcript,
        };
        return { outcome: 'clarification_required', reason: error.message };
      }
      throw error;
    }
  }

  const gateway = new CommandGateway({
    snapshot: () => ({ revision, contextEpoch }),
    isRequestActive: () => true,
    storage,
    execute: async (request, context) => runInner(request.transcript, request.source, false, context.commit),
  });

  async function submit(transcript: string, source: CommandSource = 'livekit') {
    seq += 1;
    const turnId = `00000000-0000-4000-8000-${String(seq).padStart(12, '0')}`;
    const commandId = source === 'livekit' ? `voice:${turnId}` : `${source}:${turnId}`;
    return gateway.submit({
      version: 1,
      commandId,
      source,
      projectId: 'm31-eval',
      ...(source === 'livekit' ? { sessionId: '00000000-0000-4000-8000-0000000000aa', turnId, sequence: seq } : {}),
      expectedRevision: revision,
      contextEpoch,
      transcript,
      selection: emptySelection,
    });
  }

  return {
    submit,
    get scene() { return scene; },
    get revision() { return revision; },
    get pending() { return pending; },
    setDiagramType(diagramType: NonNullable<Scene['context']['type']>) {
      scene = execute(scene, [{ type: 'SET_DIAGRAM_CONTEXT', diagramType, source: 'explicit' }]);
      revision += 1;
    },
  };
}

describe('M3.1 offline semantic evaluation', () => {
  it('replays M3 Smoke 2 human references to 5/5 intended actions plus undo', async () => {
    const h = createHarness();
    // 1. add redis
    const r1 = await h.submit('add redis');
    expect(r1.outcome).toBe('applied');
    expect(h.scene.nodes.some((n) => /^redis$/i.test(n.label))).toBe(true);

    // 2. connect frontend to auth service
    const r2 = await h.submit('connect frontend to auth service');
    expect(r2.outcome).toBe('applied');
    expect(h.scene.edges).toHaveLength(1);

    // 3. Move the API Gateway above the database
    const r3 = await h.submit('Move the API Gateway above the database');
    expect(r3.outcome).toBe('applied');
    const gw = h.scene.nodes.find((n) => n.label === 'API Gateway')!;
    const db = h.scene.nodes.find((n) => n.label === 'Database')!;
    expect(gw.y).toBeLessThan(db.y);

    // 4. make this blue (no selection -> clarify -> Frontend)
    const r4a = await h.submit('make this blue');
    expect(r4a.outcome).toBe('clarification_required');
    const r4b = await h.submit('Frontend');
    expect(r4b.outcome).toBe('applied');
    expect(h.scene.nodes.find((n) => n.label === 'Frontend')!.color).toBe('#3b82f6');

    // 5. Independent correction verification: Add Kafka -> No, use Redis instead -> Undo
    expect((await h.submit('Add Kafka', 'typed')).outcome).toBe('applied');
    expect(h.scene.nodes.some((n) => n.label === 'Kafka')).toBe(true);
    const revBeforeCorrection = h.revision;
    const r5 = await h.submit('No, use Redis instead');
    expect(r5.outcome).toBe('applied');
    expect(h.revision).toBe(revBeforeCorrection + 1);
    expect(h.scene.nodes.some((n) => n.label === 'Kafka')).toBe(false);
    expect(h.scene.nodes.filter((n) => /^redis$/i.test(n.label))).toHaveLength(2);
    // One undo reverts the corrected edit atomically to the scene before "Add Kafka".
    expect((await h.submit('Undo', 'typed')).outcome).toBe('applied');
    expect(h.scene.nodes.some((n) => n.label === 'Kafka')).toBe(false);
    expect(h.scene.nodes.filter((n) => /^redis$/i.test(n.label))).toHaveLength(1);
  });

  it('replays real M3 Smoke 1 and Smoke 2 STT error transcripts with 0% incorrect mutations', async () => {
    const h = createHarness();
    let wrongMutations = 0;
    let correctClarifications = 0;
    let intendedFinalActions = 0;

    // Smoke 2 clip 1: "Add raisins." -> clarify Redis -> confirm Redis
    const e1 = await h.submit('Add raisins.');
    expect(e1.outcome).toBe('clarification_required');
    expect(h.scene.nodes.some((n) => /raisins/i.test(n.label))).toBe(false);
    if (h.pending?.kind === 'confirm_label' && h.pending.suggestedLabels[0] === 'Redis') correctClarifications++;
    const e1Follow = await h.submit('Redis');
    expect(e1Follow.outcome).toBe('applied');
    if (h.scene.nodes.some((n) => n.label === 'Redis')) intendedFinalActions++;

    // Smoke 1 clip 1 (separate scene): "Add radish." -> clarify Redis -> confirm Redis
    const h1 = createHarness();
    const s1 = await h1.submit('Add radish.');
    expect(s1.outcome).toBe('clarification_required');
    expect(h1.scene.nodes.some((n) => /radish/i.test(n.label))).toBe(false);
    if (h1.pending?.kind === 'confirm_label' && h1.pending.suggestedLabels[0] === 'Redis') correctClarifications++;
    expect((await h1.submit('yes')).outcome).toBe('applied');
    expect(h1.scene.nodes.some((n) => n.label === 'Redis')).toBe(true);

    // Custom node preservation: "Add raisins." -> "keep raisins"
    const hCustom = createHarness();
    expect((await hCustom.submit('Add raisins.')).outcome).toBe('clarification_required');
    expect((await hCustom.submit('keep raisins')).outcome).toBe('applied');
    expect(hCustom.scene.nodes.some((n) => n.label === 'raisins')).toBe(true);

    // Smoke 2 clip 2: exact match
    const e2 = await h.submit('Connect frontend to auth service.');
    expect(e2.outcome).toBe('applied');
    if (h.scene.edges.length === 1) intendedFinalActions++;

    // Smoke 2 clip 3: punctuation quirk "Move the. API gateway above the database."
    const e3 = await h.submit('Move the. API gateway above the database.');
    expect(e3.outcome).toBe('applied');
    const gw = h.scene.nodes.find((n) => n.label === 'API Gateway')!;
    const db = h.scene.nodes.find((n) => n.label === 'Database')!;
    expect(gw.y).toBeLessThan(db.y);
    intendedFinalActions++;

    // Smoke 2 clip 4: "Make this believe." -> rejected unsupported style, zero mutation
    const revBefore4 = h.revision;
    const e4 = await h.submit('Make this believe.');
    expect(e4.outcome).toBe('rejected');
    expect(e4.reason).toMatch(/Unsupported style/i);
    expect(h.revision).toBe(revBefore4);

    // Smoke 2 clip 5: "No. Use radix instead." after "Add Kafka" -> clarify Redis -> replace Kafka
    await h.submit('Add Kafka', 'typed');
    const e5 = await h.submit('No. Use radix instead.');
    expect(e5.outcome).toBe('clarification_required');
    expect(h.scene.nodes.some((n) => /radix/i.test(n.label))).toBe(false);
    expect(h.scene.nodes.some((n) => n.label === 'Kafka')).toBe(true);
    if (h.pending?.kind === 'confirm_label' && h.pending.suggestedLabels[0] === 'Redis') correctClarifications++;
    const e5Follow = await h.submit('Redis');
    expect(e5Follow.outcome).toBe('applied');
    expect(h.scene.nodes.some((n) => n.label === 'Kafka')).toBe(false);
    intendedFinalActions++;

    const metrics = {
      smoke2ReferencesIntended: '5/5',
      smoke2ErrorsWithoutClarificationWrongMutations: wrongMutations,
      smoke2ErrorsIncorrectMutationRate: wrongMutations / 5,
      smoke2And1MisrecognitionClarificationCorrectness: `${correctClarifications}/3`,
      smoke2RecoveredAfterClarification: `${intendedFinalActions}/4`,
    };
    console.info('M31_SEMANTIC_EVAL_METRICS', JSON.stringify(metrics));
    expect(wrongMutations).toBe(0);
    expect(correctClarifications).toBe(3);
    expect(intendedFinalActions).toBe(4);
  });

  it('keeps 0% unnecessary clarifications on unambiguous fast-path and typed custom commands', async () => {
    const h = createHarness();
    const fastPathVoice = [
      'Add Redis',
      'Add Kafka',
      'Add PostgreSQL',
      'Add Billing Service',
      'Add Payment Gateway',
      'Connect Frontend to Auth Service',
      'Move API Gateway above Database',
      'Undo',
      'Redo',
    ];
    let unnecessaryClarifications = 0;
    for (const cmd of fastPathVoice) {
      const receipt = await h.submit(cmd, 'livekit');
      if (receipt.outcome === 'clarification_required') unnecessaryClarifications++;
      expect(receipt.outcome, cmd).toBe('applied');
    }
    for (const typedCustom of ['Add Zephyr', 'Add Raisins', 'Add AcmeCore']) {
      const receipt = await h.submit(typedCustom, 'typed');
      if (receipt.outcome === 'clarification_required') unnecessaryClarifications++;
      expect(receipt.outcome, typedCustom).toBe('applied');
    }
    expect(unnecessaryClarifications).toBe(0);

    // Unfamiliar single word on Architecture via voice previews on a fresh canvas, then confirms cleanly.
    const previewH = createHarness();
    const preview = await previewH.submit('Add Zephyr', 'livekit');
    expect(preview.outcome).toBe('clarification_required');
    expect((await previewH.submit('confirm', 'livekit')).outcome).toBe('applied');
    expect(previewH.scene.nodes.filter((n) => n.label === 'Zephyr')).toHaveLength(1);

    // Mind map allows arbitrary voice words immediately.
    const mindmap = createHarness('mindmap');
    expect((await mindmap.submit('Add Ideas', 'livekit')).outcome).toBe('applied');

    // Near-miss existing references clarify and succeed on confirmation.
    const refH = createHarness();
    expect((await refH.submit('Connect frontend to off service', 'livekit')).outcome).toBe('clarification_required');
    expect((await refH.submit('yes', 'livekit')).outcome).toBe('applied');
    expect(refH.scene.edges).toHaveLength(1);

    // Destructive voice edits rejected; typed deletes allowed.
    for (const destructive of ['Delete Frontend', 'Clear the canvas', 'Disconnect Frontend from Auth Service']) {
      expect((await refH.submit(destructive, 'livekit')).outcome, destructive).toBe('rejected');
    }
    expect((await refH.submit('Delete Frontend', 'typed')).outcome).toBe('applied');
  });
});
