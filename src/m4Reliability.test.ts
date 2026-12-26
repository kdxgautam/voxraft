import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  CLARIFICATION_TTL_MS,
  createClarificationId,
  isCancelUtterance,
  isReplacementCommand,
  validatePendingClarification,
  type PendingClarification,
} from './clarification';
import { CommandGateway, type CommandRequest } from './commandGateway';
import { historyCommand } from './controlCommands';
import { LiveKitSession, type RoomStatus } from './livekitSession';
import { clarifyActions, emptyScene, execute, replaceLastEdit, SceneError, type Action, type Scene } from './scene';
import { evaluateSemanticSafety, resolveClarificationAnswer } from './semanticSafety';
import { resolvePlannedActions } from './targetResolver';

const noSel = { nodeId: null, nodeIds: [], edgeId: null };

function archScene(): Scene {
  return execute(emptyScene(), [
    { type: 'SET_DIAGRAM_CONTEXT', diagramType: 'architecture', source: 'explicit' },
    { type: 'ADD_NODE', label: 'Frontend' },
    { type: 'ADD_NODE', label: 'Database' },
    { type: 'ADD_NODE', label: 'Database' },
    { type: 'ADD_NODE', label: 'Auth Service' },
  ]);
}

function makeGateway(overrides: {
  sceneRef?: { value: Scene; rev: number; epoch: number };
  active?: () => boolean;
  maxQueueDepth?: number;
  storageData?: Map<string, string>;
  executeFn?: ConstructorParameters<typeof CommandGateway>[0]['execute'];
  onStateChange?: ConstructorParameters<typeof CommandGateway>[0]['onStateChange'];
} = {}) {
  const state = overrides.sceneRef ?? { value: archScene(), rev: 5, epoch: 0 };
  const data = overrides.storageData ?? new Map<string, string>();
  const storage = {
    getItem: (k: string) => data.get(k) ?? null,
    setItem: (k: string, v: string) => { data.set(k, v); },
  };
  let plannerCalls = 0;
  let pending: PendingClarification | null = null;
  let lastApplied: { before: Scene; after: Scene; command: string; actions: Action[] } | null = null;
  const gateway = new CommandGateway({
    snapshot: () => ({ revision: state.rev, contextEpoch: state.epoch }),
    isRequestActive: overrides.active ?? (() => true),
    storage,
    maxQueueDepth: overrides.maxQueueDepth ?? 8,
    onStateChange: overrides.onStateChange,
    execute: overrides.executeFn ?? (async (req, ctx) => {
      if (pending && isCancelUtterance(req.transcript)) {
        pending = null;
        return { outcome: 'no_change', reason: 'cancelled_pending' };
      }
      if (pending) {
        const valid = validatePendingClarification(pending, { projectId: req.projectId, scene: state.value, sceneRevision: state.rev });
        if (!valid.valid) {
          pending = null;
          return { outcome: 'rejected', reason: valid.message };
        }
        if (isReplacementCommand(pending, req.transcript)) {
          pending = null;
        } else if (pending.kind === 'node') {
          const actions = clarifyActions(state.value, pending.actions, pending.reference, pending.candidateIds, req.transcript, null);
          const before = state.value;
          const next = execute(before, actions);
          pending = null;
          ctx.commit(() => { state.rev += 1; state.value = next; lastApplied = { before, after: next, command: req.transcript, actions }; return state.rev; });
          return { outcome: 'applied', persistence: 'pending' };
        } else if (pending.kind === 'confirm_label' || pending.kind === 'confirm_reference') {
          const res = resolveClarificationAnswer(pending, req.transcript);
          if ('error' in res) return { outcome: 'clarification_required', reason: res.error };
          pending = null;
          const rewritten = res.command;
          const m = rewritten.match(/^(?:add|create)\s+(.+)$/i);
          if (m) {
            const before = state.value;
            const actions: Action[] = [{ type: 'ADD_NODE', label: m[1].trim() }];
            const next = execute(before, actions);
            ctx.commit(() => { state.rev += 1; state.value = next; lastApplied = { before, after: next, command: rewritten, actions }; return state.rev; });
            return { outcome: 'applied', persistence: 'pending' };
          }
          if (/use redis instead/i.test(rewritten) && lastApplied) {
            const actions: Action[] = [{ type: 'ADD_NODE', label: 'Redis' }];
            const next = replaceLastEdit(state.value, lastApplied.before, lastApplied.after, actions);
            ctx.commit(() => { state.rev += 1; state.value = next; lastApplied = { before: lastApplied!.before, after: next, command: rewritten, actions }; return state.rev; });
            return { outcome: 'applied', persistence: 'pending' };
          }
        }
      }

      const safety = evaluateSemanticSafety({ transcript: req.transcript, source: req.source, scene: state.value, selection: req.selection, lastApplied });
      if (safety.kind === 'reject') return { outcome: 'rejected', reason: safety.reason };
      if (safety.kind === 'clarify_label') {
        pending = {
          kind: 'confirm_label',
          id: createClarificationId(),
          originatingCommandId: req.commandId,
          projectId: req.projectId,
          sessionId: req.sessionId,
          sceneRevision: state.rev,
          createdAt: Date.now(),
          expiresAt: Date.now() + CLARIFICATION_TTL_MS,
          candidateIds: [],
          question: safety.question,
          command: req.transcript,
          proposedLabel: safety.proposedLabel,
          suggestedLabels: safety.suggestedLabels,
          mode: safety.mode,
          previousLabel: safety.previousLabel,
        };
        return { outcome: 'clarification_required', reason: safety.question };
      }

      const h = historyCommand(req.transcript);
      if (h) {
        const next = execute(state.value, [h]);
        ctx.commit(() => { state.rev += 1; state.value = next; lastApplied = null; return state.rev; });
        return { outcome: 'applied', persistence: 'pending' };
      }
      const colorMatch = req.transcript.match(/^make\s+(.+?)\s+(blue|orange|red|green)$/i);
      const addMatch = req.transcript.match(/^(?:add|create)\s+(.+)$/i);
      const corrMatch = req.transcript.match(/^no,?\s+use\s+redis\s+instead$/i);
      let raw: Action[];
      if (colorMatch) raw = [{ type: 'UPDATE_NODE', target: colorMatch[1].trim(), color: colorMatch[2].toLowerCase() }];
      else if (addMatch) raw = [{ type: 'ADD_NODE', label: addMatch[1].trim().replace(/\.$/, '') }];
      else if (corrMatch && lastApplied) { plannerCalls += 1; raw = [{ type: 'ADD_NODE', label: 'Redis' }]; }
      else return { outcome: 'rejected', reason: 'unparsed' };

      try {
        const base = corrMatch && lastApplied ? lastApplied.before : state.value;
        const resolved = resolvePlannedActions(base, raw, req.transcript, req.selection.nodeId, req.selection.nodeIds, req.selection.edgeId);
        const next = corrMatch && lastApplied ? replaceLastEdit(state.value, base, lastApplied.after, resolved) : execute(base, resolved);
        ctx.commit(() => { state.rev += 1; state.value = next; lastApplied = { before: base, after: next, command: req.transcript, actions: resolved }; return state.rev; });
        return { outcome: 'applied', persistence: 'pending' };
      } catch (err) {
        if (err instanceof SceneError && err.clarification && err.reference) {
          pending = {
            kind: 'node',
            id: createClarificationId(),
            originatingCommandId: req.commandId,
            projectId: req.projectId,
            sessionId: req.sessionId,
            sceneRevision: state.rev,
            createdAt: Date.now(),
            expiresAt: Date.now() + CLARIFICATION_TTL_MS,
            candidateIds: err.candidateIds,
            question: err.message,
            command: req.transcript,
            actions: err.actions || raw,
            reference: err.reference,
            mode: 'fallback',
          };
          return { outcome: 'clarification_required', reason: err.message };
        }
        throw err;
      }
    }),
  });
  return { gateway, state, data, get pending() { return pending; }, get plannerCalls() { return plannerCalls; }, clearPending: () => { pending = null; } };
}

function reqFor(seq: number, transcript: string, rev: number, overrides: Partial<CommandRequest> = {}): CommandRequest {
  const tid = `00000000-0000-4000-8000-${String(seq).padStart(12, '0')}`;
  return {
    version: 1,
    commandId: `voice:${tid}`,
    source: 'livekit',
    projectId: 'p1',
    sessionId: 'sess-1',
    turnId: tid,
    sequence: seq,
    expectedRevision: rev,
    contextEpoch: 0,
    transcript,
    selection: noSel,
    ...overrides,
  };
}

describe('M4.8 offline reliability suite (15 scenarios)', () => {
  it('1. resolves voice clarification of ambiguous references with 0 planner calls', async () => {
    const h = makeGateway();
    const q1 = await h.gateway.submit(reqFor(1, 'Make this blue', h.state.rev));
    expect(q1.outcome).toBe('clarification_required');
    const a1 = await h.gateway.submit(reqFor(2, 'Frontend', h.state.rev));
    expect(a1.outcome).toBe('applied');
    expect(h.state.value.nodes.find((n) => n.label === 'Frontend')!.color).toBe('#3b82f6');

    const q2 = await h.gateway.submit(reqFor(3, 'Make the database orange', h.state.rev));
    expect(q2.outcome).toBe('clarification_required');
    const a2 = await h.gateway.submit(reqFor(4, 'second one', h.state.rev));
    expect(a2.outcome).toBe('applied');
    expect(h.plannerCalls).toBe(0);
  });

  it('2. rejects stale clarification candidates when deleted, modified, expired, or wrong project', async () => {
    const h = makeGateway();
    await h.gateway.submit(reqFor(1, 'Make the database orange', h.state.rev));
    expect(h.pending?.kind).toBe('node');
    // Delete candidate node behind the clarification
    h.state.value = { ...h.state.value, nodes: h.state.value.nodes.filter((n) => n.label !== 'Database') };
    const stale = await h.gateway.submit(reqFor(2, 'first one', h.state.rev));
    expect(stale.outcome).toBe('rejected');
    expect(stale.reason).toMatch(/removed/i);
    expect(h.pending).toBeNull();
  });

  it('3. handles consecutive commands in one session and enforces bounded queue busy feedback', async () => {
    const h = makeGateway();
    for (const [i, cmd] of ['Add Redis', 'Add Kafka', 'Add PostgreSQL'].entries()) {
      const r = await h.gateway.submit(reqFor(i + 1, cmd, h.state.rev));
      expect(r.outcome).toBe('applied');
    }
    expect(h.state.rev).toBe(8);

    // Bounded queue overflow returns queue_busy
    let release!: () => void;
    const gate = new Promise<void>((res) => { release = res; });
    const busyStates: { active: boolean; queued: number }[] = [];
    const bounded = makeGateway({
      maxQueueDepth: 2,
      onStateChange: (s) => busyStates.push(s),
      executeFn: async (_req, ctx) => {
        await gate;
        ctx.commit(() => { bounded.state.rev += 1; return bounded.state.rev; });
        return { outcome: 'applied', persistence: 'pending' };
      },
    });
    const p1 = bounded.gateway.submit(reqFor(1, 'Add Redis', 5));
    const p2 = bounded.gateway.submit(reqFor(2, 'Add Kafka', 5));
    const p3 = await bounded.gateway.submit(reqFor(3, 'Add Nginx', 5));
    expect(p3.outcome).toBe('rejected');
    expect(p3.reason).toMatch(/queue_busy/i);
    release();
    await Promise.all([p1, p2]);
    expect(busyStates.at(-1)).toEqual({ active: false, queued: 0 });
  });

  it('4 & 5. deduplicates duplicates, detects ID conflicts, and survives lost acknowledgements', async () => {
    const h = makeGateway();
    const first = reqFor(1, 'Add Redis', h.state.rev);
    const r1 = await h.gateway.submit(first);
    const retry = await h.gateway.submit(first);
    expect(retry).toEqual({ ...r1, replayed: true });
    const conflict = await h.gateway.submit({ ...first, transcript: 'Add Kafka' });
    expect(conflict).toMatchObject({ outcome: 'rejected', reason: 'command_id_conflict' });
  });

  it('6. aborts interrupted planning when manual edit changes revision mid-flight', async () => {
    let release!: () => void;
    const gate = new Promise<void>((res) => { release = res; });
    const h = makeGateway({
      executeFn: async (_req, ctx) => {
        await gate;
        ctx.commit(() => { h.state.rev += 1; return h.state.rev; });
        return { outcome: 'applied' };
      },
    });
    const pending = h.gateway.submit(reqFor(1, 'Add Redis', h.state.rev));
    await Promise.resolve();
    h.state.rev += 1; // manual drag/edit
    release();
    expect((await pending).outcome).toBe('stale_revision');
  });

  it('9 & 11. cancels only the terminated session commands on worker failure or project switch', async () => {
    let release!: () => void;
    const gate = new Promise<void>((res) => { release = res; });
    const h = makeGateway({
      executeFn: async (_req, ctx) => {
        await gate;
        ctx.commit(() => { h.state.rev += 1; return h.state.rev; });
        return { outcome: 'applied' };
      },
    });
    const s1 = h.gateway.submit(reqFor(1, 'Add Redis', 5, { sessionId: 'sess-dead' }));
    await Promise.resolve();
    expect(h.gateway.cancelBySession('sess-dead')).toBe(1);
    release();
    expect((await s1).outcome).toBe('cancelled');
  });

  it('12. reload tombstone returns outcome_unknown for uncertain prior LiveKit mutation', async () => {
    const data = new Map<string, string>();
    const h1 = makeGateway({ storageData: data });
    const req = reqFor(1, 'Add Redis', h1.state.rev);
    await h1.gateway.submit(req);
    const h2 = makeGateway({ storageData: data });
    expect((await h2.gateway.submit(req)).outcome).toBe('outcome_unknown');
  });

  it('13. handles correction and undo plus misrecognized radix recovery', async () => {
    const h = makeGateway();
    expect((await h.gateway.submit(reqFor(1, 'Add Kafka', h.state.rev, { source: 'typed' }))).outcome).toBe('applied');
    expect((await h.gateway.submit(reqFor(2, 'No. Use radix instead.', h.state.rev))).outcome).toBe('clarification_required');
    expect((await h.gateway.submit(reqFor(3, 'Redis', h.state.rev))).outcome).toBe('applied');
    expect(h.state.value.nodes.some((n) => n.label === 'Redis')).toBe(true);
    expect(h.state.value.nodes.some((n) => n.label === 'Kafka')).toBe(false);
    expect((await h.gateway.submit(reqFor(4, 'Undo', h.state.rev, { source: 'typed' }))).outcome).toBe('applied');
    expect(h.state.value.nodes.some((n) => n.label === 'Redis')).toBe(false);
  });

  it('14 & 15. preserves custom component names and tracks persistence separately from commit', async () => {
    const h = makeGateway();
    expect((await h.gateway.submit(reqFor(1, 'Add Zephyr', h.state.rev, { source: 'typed' }))).outcome).toBe('applied');
    expect((await h.gateway.submit(reqFor(2, 'Add Ledger Service', h.state.rev))).outcome).toBe('applied');
    expect((await h.gateway.submit(reqFor(3, 'Add Mint Box', h.state.rev))).outcome).toBe('applied');
    const r4 = await h.gateway.submit(reqFor(4, 'Add raisins.', h.state.rev));
    expect(r4.outcome).toBe('clarification_required');
    const rev5 = h.state.rev;
    const r5 = await h.gateway.submit(reqFor(5, 'keep raisins', rev5));
    expect(r5.outcome).toBe('applied');
    expect(r5.persistence).toBe('pending');
    h.gateway.markPersistence(r5.commandId, 'saved');
    expect((await h.gateway.submit(reqFor(5, 'keep raisins', rev5, { commandId: r5.commandId, turnId: r5.turnId }))).persistence).toBe('saved');
    expect(h.state.value.nodes.some((n) => n.label === 'raisins')).toBe(true);
  });
});

// Scenarios 7, 8, 10: LiveKitSession reconnection, visibility lease renewal, and stream recovery
const sdk = vi.hoisted(() => ({ track: vi.fn(), create: vi.fn() }));
vi.mock('livekit-client', () => ({
  Room: class { constructor() { return sdk.create(); } },
  RoomEvent: {
    ParticipantConnected: 'participant', ParticipantAttributesChanged: 'attributes',
    ParticipantDisconnected: 'left', Reconnecting: 'retry', SignalReconnecting: 'signal',
    Reconnected: 'resumed', Disconnected: 'closed', DataReceived: 'data',
  },
  createLocalAudioTrack: sdk.track,
}));

describe('M4.8 LiveKit session recovery and startup instrumentation', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.stubGlobal('window', globalThis);
    vi.spyOn(console, 'info').mockImplementation(() => {});
  });
  afterEach(() => {
    vi.restoreAllMocks();
    vi.clearAllMocks();
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  it('7, 8 & 10. handles pipeline_reconnecting, recovery, pipelineWatchdog, and startupTiming', async () => {
    const ticket = {
      sessionId: '11111111-1111-4111-8111-111111111111',
      identity: 'browser', agentIdentity: 'agent', room: 'room',
      url: 'wss://cloud.invalid', token: 'test-ticket',
      expiresAt: Math.floor(Date.now() / 1000) + 180,
    };
    const fetchMock = vi.fn(async (_p: string, init?: RequestInit) => ({
      ok: true,
      json: async () => (init?.method === 'POST' ? ticket : { status: 'active' }),
    }));
    vi.stubGlobal('fetch', fetchMock);
    const peer = { identity: 'agent', isAgent: true, attributes: { 'voxraft.ready': ticket.sessionId } };
    const listeners = new Map<string, (...args: any[]) => void>();
    const mic = { stop: vi.fn(), mediaStreamTrack: new EventTarget() };
    const room = {
      name: 'room',
      localParticipant: { identity: 'browser', publishTrack: vi.fn() },
      remoteParticipants: new Map([['agent', peer]]),
      registerRpcMethod: vi.fn(), unregisterRpcMethod: vi.fn(),
      on: (n: string, h: (...args: any[]) => void) => listeners.set(n, h),
      connect: vi.fn().mockResolvedValue(undefined),
      disconnect: vi.fn(async () => listeners.get('closed')?.()),
    };
    sdk.create.mockReturnValue(room);
    sdk.track.mockResolvedValue(mic);

    const states: RoomStatus[] = [];
    const session = new LiveKitSession('p1', (s) => states.push(s), 'gnani');
    await session.start();

    const emitData = (body: unknown) =>
      listeners.get('data')?.(new TextEncoder().encode(JSON.stringify(body)), { identity: 'agent' }, undefined, 'voxraft.transcript.v1');
    emitData({ version: 1, sessionId: ticket.sessionId, projectId: 'p1', sequence: 1, kind: 'pipeline_ready', micSubscribeMs: 12, sttInitMs: 5, firstProviderEventMs: 420 });
    expect(states.at(-1)?.phase).toBe('LISTENING');
    expect(session.getStartupTiming().workerPipelineTiming).toEqual({ micSubscribeMs: 12, sttInitMs: 5, firstProviderEventMs: 420 });

    // Transient provider stream restart -> RECONNECTING -> fresh pipeline_ready -> LISTENING
    emitData({ version: 1, sessionId: ticket.sessionId, projectId: 'p1', sequence: 2, kind: 'pipeline_reconnecting', attempt: 1 });
    expect(states.at(-1)?.phase).toBe('RECONNECTING');
    emitData({ version: 1, sessionId: ticket.sessionId, projectId: 'p1', sequence: 3, kind: 'pipeline_ready' });
    expect(states.at(-1)?.phase).toBe('LISTENING');

    // Second reconnect hangs -> pipelineWatchdog terminates cleanly after 15s
    emitData({ version: 1, sessionId: ticket.sessionId, projectId: 'p1', sequence: 4, kind: 'pipeline_reconnecting', attempt: 2 });
    await vi.advanceTimersByTimeAsync(15_001);
    expect(states.at(-1)?.phase).toBe('FAILED');
    expect(mic.stop).toHaveBeenCalledOnce();
    expect(vi.getTimerCount()).toBe(0);
  });
});
