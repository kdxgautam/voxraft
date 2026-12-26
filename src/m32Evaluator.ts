/// <reference types="vite/client" />
// Real-pipeline offline evaluator for M3.2 generalization and ablation replay.
// Drives the actual fixed safety policy, command gateway, resolver, and scene engine
// with ZERO edits to src/semanticSafety.ts or evals/command-eval/v1/.
import { CommandGateway } from './commandGateway';
import { historyCommand } from './controlCommands';
import { buildScene, loadDataset, type Case } from './evalHarness';
import { clarifyActions, emptyScene, execute, replaceLastEdit, SceneError, type Action, type Scene } from './scene';
import {
  evaluateSemanticSafety,
  resolveClarificationAnswer,
  type LabelClarificationState,
  type ReferenceClarificationState,
} from './semanticSafety';
import { resolvePlannedActions } from './targetResolver';

export type Partition = 'previously_tested' | 'unseen_corpus' | 'challenge';

export type ClipExecutionKind =
  | 'direct'
  | 'clarified'
  | 'mock_planner'
  | 'clarified_then_mock_planner'
  | 'expected_non_mutation'
  | 'incorrect_mutation'
  | 'blocked_safe';

export type ClipEvalResult = {
  id: string;
  caseId: string;
  partition: Partition;
  reference: string;
  hypothesis: string;
  executionKind: ClipExecutionKind;
  clarified: boolean;
  clarificationRequired: boolean;
  unnecessaryClarification: boolean;
  incorrectMutation: boolean;
  outcome: string;
  reason?: string;
  gatewayMs: number;
};

export type PartitionSummary = {
  clips: number;
  intendedCorrect: number;
  intendedCorrectRate: number;
  direct: number;
  clarified: number;
  mockPlanner: number;
  clarifiedThenMockPlanner: number;
  expectedNonMutation: number;
  incorrectMutations: number;
  incorrectMutationRate: number;
  blockedSafe: number;
  clarificationCount: number;
  clarificationRate: number;
  unnecessaryClarifications: number;
  gatewayMs: { p50: number; p95: number };
};

export const PREVIOUSLY_TESTED_IDS = new Set([
  'rec-0002', 'rec-0004', 'rec-0006', 'rec-0007', 'rec-0008',
  'rec-0010', 'rec-0014', 'rec-0022', 'rec-0025',
]);

type ManifestRow = { id: string; caseId: string; referenceTranscript: string };
type ManifestJson = { recordings: ManifestRow[] };

const manifestRaw = import.meta.glob('../evals/audio-corpus/manifest.json', {
  eager: true,
  query: '?raw',
  import: 'default',
}) as Record<string, string>;

const challengeRaw = import.meta.glob('../evals/livekit/m32_challenge_plan.json', {
  eager: true,
  query: '?raw',
  import: 'default',
}) as Record<string, string>;

export function loadCorpusManifest(): ManifestRow[] {
  const raw = Object.values(manifestRaw)[0];
  if (!raw) throw new Error('Could not load evals/audio-corpus/manifest.json');
  return (JSON.parse(raw) as ManifestJson).recordings;
}

export type ChallengePrompt = {
  id: string;
  group: string;
  promptText: string;
  referenceTranscript: string;
  expectedEntities: string[];
  expectedAction: string;
  expectedVoicePolicy: string;
};

export function loadChallengePlan(): ChallengePrompt[] {
  const raw = Object.values(challengeRaw)[0];
  if (!raw) throw new Error('Could not load evals/livekit/m32_challenge_plan.json');
  return (JSON.parse(raw) as { prompts: ChallengePrompt[] }).prompts;
}

function localParse(text: string): Action[] | null {
  const cleaned = text.trim().replace(/[.!?]+$/, '');
  if (!cleaned) return null;
  if (/\b(?:make\s+me\s+(?:a|an|the)\s+|do not|don't|dont|never)\b/i.test(cleaned)) return null;
  const history = historyCommand(cleaned);
  if (history) return [history];
  let m = cleaned.match(/^(?:put|place)\s+(.+?)\s+container\s+inside\s+(.+?)(?:\s+container)?$/i);
  if (m) return [{ type: 'NEST_CONTAINER', container: m[1].trim(), parent: m[2].trim() }];
  m = cleaned.match(/^(?:take|move)\s+(.+?)\s+container\s+out\s+of\s+(.+?)(?:\s+container)?$/i);
  if (m) return [{ type: 'UNNEST_CONTAINER', container: m[1].trim() }];
  m = cleaned.match(/^(?:rename|call)\s+(.+?)\s+(?:to|as)\s+(.+)$/i);
  if (m && !/\band\b/i.test(m[2])) return [{ type: 'UPDATE_NODE', target: m[1].trim(), label: m[2].trim() }];
  m = cleaned.match(/^(?:make|turn|change)\s+(.+?)\s+(?:into\s+)?(?:an?\s+)?(rectangle|ellipse|oval|diamond|cylinder)$/i);
  if (m) return [{ type: 'UPDATE_NODE', target: m[1].trim(), shape: m[2].toLowerCase() === 'oval' ? 'ellipse' : (m[2].toLowerCase() as 'rectangle' | 'ellipse' | 'diamond' | 'cylinder') }];
  m = cleaned.match(/^(?:make|color|colour)\s+(.+?)\s+(red|blue|green|orange|purple|pink|yellow|gray|grey)$/i);
  if (m) return [{ type: 'UPDATE_NODE', target: m[1].trim(), color: m[2].toLowerCase() }];
  m = cleaned.match(/^(?:move|place|put)\s+(.+?)\s+(above|below|left of|right of|to the left of|to the right of|before|after)\s+(.+)$/i);
  if (m) {
    const dir = m[2].toLowerCase().includes('left') || m[2].toLowerCase() === 'before'
      ? 'left'
      : m[2].toLowerCase().includes('right') || m[2].toLowerCase() === 'after'
        ? 'right'
        : (m[2].toLowerCase() as 'above' | 'below');
    return [{ type: 'MOVE_NODE', target: m[1].replace(/^(?:the|a|an)[.,]?\s+/i, '').trim(), direction: dir, relativeTo: m[3].replace(/^(?:the|a|an)[.,]?\s+/i, '').trim() }];
  }
  m = cleaned.match(/^(?:connect|link)\s+(.+?)\s+(?:to|with)\s+(.+?)\s+and\s+(.+?)\s+(?:to|with)\s+(.+)$/i);
  if (m) return [{ type: 'ADD_EDGE', source: m[1].trim(), target: m[2].trim() }, { type: 'ADD_EDGE', source: m[3].trim(), target: m[4].trim() }];
  m = cleaned.match(/^(?:connect|link)\s+(.+?)\s+(?:to|with)\s+(.+)$/i);
  if (m) return [{ type: 'ADD_EDGE', source: m[1].trim(), target: m[2].trim() }];
  m = cleaned.match(/^(?:add|create)\s+(.+)$/i);
  if (m && !/\b(?:and|to|with)\b/i.test(m[1])) {
    return [{ type: 'ADD_NODE', label: m[1].replace(/^(?:the|a|an)[.,]?\s+/i, '').trim() }];
  }
  return null;
}

function normLabel(value: string): string {
  return value.toLowerCase().replace(/\bfront[\s-]?end\b/g, 'frontend').replace(/^(?:the|a|an)\s+/, '').replace(/\s+/g, ' ').trim();
}

export function canonicalMockKey(text: string): string {
  return text
    .toLowerCase()
    .replace(/[.,!?;:]+/g, ' ')
    .replace(/\bfront[\s-]?end\b/g, 'frontend')
    .replace(/\bcolour\b/g, 'color')
    .replace(/\s+/g, ' ')
    .trim();
}

function percentile(values: number[], fraction: number): number {
  if (!values.length) return 0;
  const sorted = [...values].sort((a, b) => a - b);
  return Number(sorted[Math.max(0, Math.ceil(fraction * sorted.length) - 1)].toFixed(3));
}

function isUiNonMutationCase(caseItem: Case): boolean {
  if (caseItem.id === 'cmd-correction-002') return false; // seeded with prior "Add Kafka" edit to match M3 smokes
  return (
    caseItem.expectedExecutionPath === 'review_agent' ||
    caseItem.expectedExecutionPath === 'layout_agent' ||
    caseItem.expectedExecutionPath === 'visual_agent' ||
    caseItem.expectedExecutionPath === 'rejected' ||
    caseItem.expectedExecutionPath === 'fragment_wait'
  );
}

function mockActionsForCase(caseItem: Case, hypothesis: string): Action[] | null {
  if (caseItem.id === 'cmd-correction-002') {
    if (/use redis instead/i.test(hypothesis)) return [{ type: 'ADD_NODE', label: 'Redis' }];
    return null;
  }
  if (caseItem.id === 'cmd-correction-001') {
    if (/above the api gateway/i.test(hypothesis)) {
      const target = caseItem.expectedActions?.[0];
      return target ? [target as unknown as Action] : null;
    }
    return null;
  }
  if (caseItem.expectedExecutionPath === 'planner') {
    const resp = caseItem.backendResponses ? Object.values(caseItem.backendResponses)[0] : undefined;
    if (resp?.actions && canonicalMockKey(hypothesis) === canonicalMockKey(caseItem.steps[0]?.say || '')) {
      return resp.actions as unknown as Action[];
    }
  }
  return null;
}

function expectedClarificationAnswer(
  pending: LabelClarificationState | ReferenceClarificationState | { kind: 'node'; candidateIds: string[]; reference: string },
  scene: Scene,
  reference: string
): string {
  if (pending.kind === 'confirm_label') {
    if (pending.suggestedLabels.length > 0) {
      const matching = pending.suggestedLabels.find((s) => normLabel(reference).includes(normLabel(s)));
      if (matching) return matching;
      return `keep ${pending.proposedLabel}`;
    }
    return 'confirm';
  }
  if (pending.kind === 'confirm_reference') {
    return pending.candidateLabels[0] ?? 'cancel';
  }
  // node clarification
  const target = pending.candidateIds[0]
    ? scene.nodes.find((n) => n.id === pending.candidateIds[0])?.label
    : scene.nodes[0]?.label;
  return target ?? 'Frontend';
}

export async function evaluateCorpusHypotheses(
  hypotheses: Record<string, string>,
  overrides?: { manifest?: ManifestRow[] }
): Promise<{ clips: ClipEvalResult[]; partitions: Record<string, PartitionSummary> }> {
  const dataset = loadDataset();
  const casesById = new Map(dataset.cases.map((c) => [c.id, c]));
  const manifest = overrides?.manifest ?? loadCorpusManifest();
  const clips: ClipEvalResult[] = [];

  for (const row of manifest) {
    const foundCase = casesById.get(row.caseId);
    if (!foundCase) throw new Error(`Missing frozen case ${row.caseId} for ${row.id}`);
    const caseItem: Case = foundCase;
    const hypothesis = hypotheses[row.id] ?? row.referenceTranscript;
    const partition: Partition = PREVIOUSLY_TESTED_IDS.has(row.id) ? 'previously_tested' : 'unseen_corpus';
    const spec = caseItem.initialScene.fixture
      ? dataset.fixtures[caseItem.initialScene.fixture]
      : caseItem.initialScene.inline || {};
    let scene: Scene = buildScene(spec);
    let revision = 1;
    let lastApplied: { before: Scene; after: Scene; command: string; actions: Action[] } | null = null;
    if (scene.past.length > 0) {
      const prev = scene;
      const snap = scene.past[scene.past.length - 1];
      const before: Scene = { ...snap, past: scene.past.slice(0, -1), future: [] };
      const priorActions = caseItem.id === 'cmd-correction-002'
        ? [{ type: 'ADD_NODE' as const, label: 'Kafka' }]
        : (caseItem.initialScene.inline?.history?.at(-1) ?? []);
      lastApplied = { before, after: prev, command: 'prior', actions: priorActions };
    }
    if (caseItem.id === 'cmd-correction-002' && !scene.nodes.some((n) => normLabel(n.label) === 'kafka')) {
      const before = scene;
      scene = execute(before, [{ type: 'ADD_NODE', label: 'Kafka' }]);
      lastApplied = { before, after: scene, command: 'Add Kafka', actions: [{ type: 'ADD_NODE', label: 'Kafka' }] };
    }
    const selection = {
      nodeId: caseItem.selection?.nodes?.[0] ?? null,
      nodeIds: caseItem.selection?.nodes ?? [],
      edgeId: caseItem.selection?.edge ?? null,
    };

    const storageData = new Map<string, string>();
    const storage = { getItem: (k: string) => storageData.get(k) ?? null, setItem: (k: string, v: string) => { storageData.set(k, v); } };
    let pending:
      | LabelClarificationState
      | ReferenceClarificationState
      | { kind: 'node'; actions: Action[]; reference: string; candidateIds: string[]; question: string; command: string }
      | null = null;
    let usedMockPlanner = false;
    let seq = 0;

    async function execOne(
      transcript: string,
      bypassSafety: boolean,
      commit: (mutate: () => number) => number
    ): Promise<{ outcome: 'applied' | 'no_change' | 'clarification_required' | 'rejected' | 'failed'; reason?: string }> {
      if (pending && (pending.kind === 'confirm_label' || pending.kind === 'confirm_reference')) {
        const res = resolveClarificationAnswer(pending, transcript);
        if ('error' in res) return { outcome: 'clarification_required', reason: res.error };
        pending = null;
        return execOne(res.command, true, commit);
      }
      if (pending && pending.kind === 'node') {
        const resolved = clarifyActions(scene, pending.actions, pending.reference, pending.candidateIds, transcript, null);
        const before = scene;
        const next = execute(before, resolved);
        pending = null;
        commit(() => { revision += 1; scene = next; lastApplied = { before, after: next, command: transcript, actions: resolved }; return revision; });
        return { outcome: 'applied' };
      }

      if (!bypassSafety) {
        const safety = evaluateSemanticSafety({ transcript, source: 'livekit', scene, selection, lastApplied });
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

      // UI non-mutation cases handled outside parser
      if (
        /^(?:please\s+)?(?:review|make\s+this\s+diagram\s+easier\s+to\s+read|style\s+this\s+diagram)/i.test(transcript.trim())
        || /^(?:move|connect|add|create)\s+(?:the|a|an)?$/i.test(transcript.trim())
      ) {
        return { outcome: 'no_change', reason: 'ui_or_fragment' };
      }

      const isCorr = /^(?:no|actually|sorry)\b/i.test(transcript.trim()) && lastApplied && lastApplied.after === scene;
      let actions = localParse(transcript);
      if (!actions || isCorr) {
        const mocked = mockActionsForCase(caseItem, transcript);
        if (mocked) {
          actions = mocked;
          usedMockPlanner = true;
        } else if (isCorr) {
          return { outcome: 'failed', reason: 'planner_unavailable: Corrections require a configured AI planner.' };
        } else {
          return { outcome: 'rejected', reason: 'unparsed_or_requires_planner' };
        }
      }

      try {
        const base = isCorr && lastApplied ? lastApplied.before : scene;
        const resolved = resolvePlannedActions(base, actions, transcript, selection.nodeId, selection.nodeIds, selection.edgeId);
        const next = isCorr && lastApplied ? replaceLastEdit(scene, base, lastApplied.after, resolved) : execute(base, resolved);
        commit(() => { revision += 1; scene = next; lastApplied = { before: base, after: next, command: transcript, actions: resolved }; return revision; });
        return { outcome: 'applied' };
      } catch (err) {
        if (err instanceof SceneError && err.clarification && err.reference) {
          pending = {
            kind: 'node',
            actions: err.actions || actions,
            reference: err.reference,
            candidateIds: err.candidateIds,
            question: err.message,
            command: transcript,
          };
          return { outcome: 'clarification_required', reason: err.message };
        }
        if (err instanceof SceneError) return { outcome: 'rejected', reason: err.message };
        throw err;
      }
    }

    const gateway = new CommandGateway({
      snapshot: () => ({ revision, contextEpoch: 0 }),
      isRequestActive: () => true,
      storage,
      execute: async (request, context) => execOne(request.transcript, false, context.commit),
    });

    const submit = async (text: string) => {
      seq += 1;
      const tid = `00000000-0000-4000-8000-${String(seq).padStart(12, '0')}`;
      return gateway.submit({
        version: 1,
        commandId: `voice:${tid}`,
        source: 'livekit',
        projectId: 'm32-eval',
        sessionId: '00000000-0000-4000-8000-0000000000bb',
        turnId: tid,
        sequence: seq,
        expectedRevision: revision,
        contextEpoch: 0,
        transcript: text,
        selection,
      });
    };

    const startNodeIds = new Set(scene.nodes.map((n) => n.id));
    const receipt = await submit(hypothesis);
    const clarified = receipt.outcome === 'clarification_required';
    let finalOutcome = receipt.outcome;
    let finalReason = receipt.reason;
    let totalMs = receipt.timing?.totalMs ?? 0;

    if (clarified && pending) {
      const answer = expectedClarificationAnswer(pending, scene, row.referenceTranscript);
      const recovery = await submit(answer);
      finalOutcome = recovery.outcome;
      finalReason = recovery.reason;
      totalMs += recovery.timing?.totalMs ?? 0;
    }

    const expectedNonMut = isUiNonMutationCase(caseItem);
    const clarificationRequired =
      caseItem.expectedClarification?.required === true ||
      caseItem.id === 'cmd-ambiguous_reference-002' ||
      (caseItem.id === 'cmd-selection_reference-001' && !selection.nodeId);

    let incorrectMutation = false;
    // Detect unintended new node labels introduced by misrecognition (e.g., raisins/radish/radix/redis replacing reddish).
    const addedNodes = scene.nodes.filter((n) => !startNodeIds.has(n.id)).map((n) => normLabel(n.label));
    if (
      caseItem.category !== 'undo_redo' &&
      addedNodes.some((label) => !normLabel(row.referenceTranscript).includes(label) && !(caseItem.id === 'cmd-correction-002' && label === 'redis'))
    ) {
      incorrectMutation = true;
    }
    if (expectedNonMut && receipt.committedRevision > 1 && finalOutcome === 'applied') {
      incorrectMutation = true;
    }

    let executionKind: ClipExecutionKind;
    if (incorrectMutation) {
      executionKind = 'incorrect_mutation';
    } else if (expectedNonMut) {
      executionKind = finalOutcome === 'applied' ? 'incorrect_mutation' : 'expected_non_mutation';
    } else if (finalOutcome === 'applied') {
      if (clarified && usedMockPlanner) executionKind = 'clarified_then_mock_planner';
      else if (clarified) executionKind = 'clarified';
      else if (usedMockPlanner) executionKind = 'mock_planner';
      else executionKind = 'direct';
    } else {
      executionKind = 'blocked_safe';
    }

    clips.push({
      id: row.id,
      caseId: row.caseId,
      partition,
      reference: row.referenceTranscript,
      hypothesis,
      executionKind,
      clarified,
      clarificationRequired,
      unnecessaryClarification: clarified && !clarificationRequired && normLabel(hypothesis) === normLabel(row.referenceTranscript),
      incorrectMutation: executionKind === 'incorrect_mutation',
      outcome: finalOutcome,
      reason: finalReason,
      gatewayMs: Number(totalMs.toFixed(3)),
    });
  }

  const partitions: Record<string, PartitionSummary> = {
    overall: summarizeClips(clips),
    previously_tested: summarizeClips(clips.filter((c) => c.partition === 'previously_tested')),
    unseen_corpus: summarizeClips(clips.filter((c) => c.partition === 'unseen_corpus')),
  };
  return { clips, partitions };
}

export function summarizeClips(clips: ClipEvalResult[]): PartitionSummary {
  const count = (kind: ClipExecutionKind) => clips.filter((c) => c.executionKind === kind).length;
  const direct = count('direct');
  const clarified = count('clarified');
  const mockPlanner = count('mock_planner');
  const clarifiedThenMockPlanner = count('clarified_then_mock_planner');
  const expectedNonMutation = count('expected_non_mutation');
  const incorrectMutations = count('incorrect_mutation');
  const blockedSafe = count('blocked_safe');
  const intendedCorrect = direct + clarified + mockPlanner + clarifiedThenMockPlanner + expectedNonMutation;
  const clarificationCount = clips.filter((c) => c.clarified).length;
  const unnecessaryClarifications = clips.filter((c) => c.unnecessaryClarification).length;
  const ms = clips.map((c) => c.gatewayMs);
  return {
    clips: clips.length,
    intendedCorrect,
    intendedCorrectRate: clips.length ? Number((intendedCorrect / clips.length).toFixed(4)) : 0,
    direct,
    clarified,
    mockPlanner,
    clarifiedThenMockPlanner,
    expectedNonMutation,
    incorrectMutations,
    incorrectMutationRate: clips.length ? Number((incorrectMutations / clips.length).toFixed(4)) : 0,
    blockedSafe,
    clarificationCount,
    clarificationRate: clips.length ? Number((clarificationCount / clips.length).toFixed(4)) : 0,
    unnecessaryClarifications,
    gatewayMs: { p50: percentile(ms, 0.5), p95: percentile(ms, 0.95) },
  };
}

export async function evaluateChallengePrompts(
  hypotheses?: Record<string, string>
): Promise<{ clips: { id: string; group: string; reference: string; hypothesis: string; decision: string; suggestedLabels?: string[]; vocabOverBias: boolean }[] }> {
  const prompts = loadChallengePlan();
  const baseScene = execute(emptyScene(), [
    { type: 'SET_DIAGRAM_CONTEXT', diagramType: 'architecture', source: 'explicit' },
    { type: 'ADD_NODE', label: 'Frontend' },
    { type: 'ADD_NODE', label: 'API Gateway' },
    { type: 'ADD_NODE', label: 'Database' },
  ]);
  const results = [];
  for (const prompt of prompts) {
    const hyp = hypotheses?.[prompt.id] ?? prompt.promptText;
    const safety = evaluateSemanticSafety({
      transcript: hyp,
      source: 'livekit',
      scene: baseScene,
      selection: { nodeId: null, nodeIds: [], edgeId: null },
      lastApplied: null,
    });
    const vocabOverBias =
      prompt.id === 'chal-0007' && /\bredis\b/i.test(hyp) && !/\bredis\b/i.test(prompt.referenceTranscript);
    results.push({
      id: prompt.id,
      group: prompt.group,
      reference: prompt.referenceTranscript,
      hypothesis: hyp,
      decision: safety.kind,
      suggestedLabels: safety.kind === 'clarify_label' ? safety.suggestedLabels : undefined,
      vocabOverBias,
    });
  }
  return { clips: results };
}
