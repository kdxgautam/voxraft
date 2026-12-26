import type { Action, Scene } from './scene';

export const CLARIFICATION_TTL_MS = 60_000;

export type ClarificationMeta = {
  id: string;
  originatingCommandId: string;
  projectId: string;
  sessionId?: string;
  sceneRevision: number;
  createdAt: number;
  expiresAt: number;
  candidateIds: string[];
  question: string;
  command: string;
  revision?: boolean;
};

export type PendingClarification =
  | (ClarificationMeta & {
      kind: 'node';
      actions: Action[];
      reference: string;
      mode: 'llm' | 'fallback';
    })
  | (ClarificationMeta & {
      kind: 'question';
      turns: number;
    })
  | (ClarificationMeta & {
      kind: 'confirm_label';
      proposedLabel: string;
      suggestedLabels: string[];
      mode: 'add' | 'replace';
      previousLabel?: string;
    })
  | (ClarificationMeta & {
      kind: 'confirm_reference';
      heardReference: string;
      candidateLabels: string[];
    });

export type ClarificationValidation =
  | { valid: true }
  | {
      valid: false;
      reason: 'expired' | 'project_mismatch' | 'scene_changed' | 'candidates_stale';
      message: string;
    };

export function createClarificationId(): string {
  if (typeof globalThis.crypto?.randomUUID === 'function') {
    return `clarify:${globalThis.crypto.randomUUID()}`;
  }
  return `clarify:${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

export function isCancelUtterance(text: string): boolean {
  const cleaned = text.trim().replace(/[.!?]+$/g, '').toLowerCase();
  return /^(?:please\s+)?(?:cancel|never\s*mind|skip|forget\s+it|stop)(?:\s+(?:that|it|this))?$/i.test(cleaned);
}

const norm = (value: string) =>
  value.toLowerCase().replace(/\bfront[\s-]?end\b/g, 'frontend').replace(/\s+/g, ' ').trim();

export function validatePendingClarification(
  pending: PendingClarification,
  context: { projectId: string; scene: Scene; sceneRevision: number; now?: number }
): ClarificationValidation {
  const now = context.now ?? Date.now();
  if (pending.projectId !== context.projectId) {
    return {
      valid: false,
      reason: 'project_mismatch',
      message: 'Pending clarification belonged to a different project and was cleared.',
    };
  }
  if (now > pending.expiresAt) {
    return {
      valid: false,
      reason: 'expired',
      message: 'Pending clarification expired. Please repeat the command.',
    };
  }
  if (context.sceneRevision !== pending.sceneRevision) {
    return {
      valid: false,
      reason: 'scene_changed',
      message: 'The diagram changed before your answer. Please repeat the command.',
    };
  }
  if (pending.candidateIds.length > 0) {
    for (let i = 0; i < pending.candidateIds.length; i++) {
      const id = pending.candidateIds[i];
      const node = context.scene.nodes.find((item) => item.id === id);
      if (!node) {
        return {
          valid: false,
          reason: 'candidates_stale',
          message: 'One of the candidate nodes was removed. Please repeat the command.',
        };
      }
      if (
        pending.kind === 'confirm_reference' &&
        pending.candidateLabels[i] &&
        norm(node.label) !== norm(pending.candidateLabels[i])
      ) {
        return {
          valid: false,
          reason: 'candidates_stale',
          message: 'A candidate node was renamed before your answer. Please repeat the command.',
        };
      }
    }
  }
  return { valid: true };
}

const COMPLETE_NEW_COMMAND = new RegExp(
  [
    /^(?:please\s+)?(?:add|create)\s+\S+(?:\s+\S+)*$/i.source,
    /^(?:please\s+)?(?:connect|link)\s+.+\s+(?:to|with)\s+.+$/i.source,
    /^(?:please\s+)?(?:disconnect|unlink)\s+.+\s+from\s+.+$/i.source,
    /^(?:please\s+)?(?:move|place|put)\s+.+\s+(?:above|below|left(?:\s+of)?|right(?:\s+of)?|before|after)\s*.+$/i.source,
    /^(?:please\s+)?(?:rename|call)\s+.+\s+(?:to|as)\s+.+$/i.source,
    /^(?:please\s+)?(?:make|color|colour)\s+.+\s+(?:red|blue|green|orange|purple|pink|yellow|gray|grey|rectangle|ellipse|oval|diamond|cylinder)$/i.source,
    /^(?:please\s+)?(?:delete|remove)\s+.+$/i.source,
    /^(?:please\s+)?(?:undo|redo)(?:\s+(?:that|it|undo|redo))?$/i.source,
    /^(?:please\s+)?(?:clear|arrange|organize|organise|tidy(?:\s+up)?|review|analyze|analyse)\s+(?:this|the|my)\s+(?:diagram|canvas|architecture|layout)$/i.source,
    /^(?:please\s+)?(?:start|create|open)\s+(?:a\s+)?new\s+diagram$/i.source,
  ].join('|'),
  'i'
);

/**
 * Return true when the user issues a fresh complete instruction instead of answering
 * the pending clarification. Short answers, ordinals, pronouns, and "keep ..." always
 * return false so they resolve the active clarification without calling a planner.
 */
export function isReplacementCommand(pending: PendingClarification, text: string): boolean {
  const cleaned = text.trim().replace(/[.!?]+$/g, '');
  if (!cleaned) return false;
  if (isCancelUtterance(cleaned)) return false;

  // Never treat confirmations, keep-as-heard phrases, ordinals, or pronouns as replacements.
  if (
    /^(?:yes|yeah|yep|confirm|ok|okay|correct|sure|use\s+it|do\s+it|as\s+heard)$/i.test(cleaned) ||
    /^keep(?:\s+.+)?$/i.test(cleaned) ||
    /^(?:the\s+)?(?:first|second|third|\d)(?:\s+(?:one|node|block|box))?$/i.test(cleaned) ||
    /^(?:this|that|it|selected)(?:\s+(?:one|node|block|box))?$/i.test(cleaned)
  ) {
    return false;
  }

  // Exact match to any offered candidate label or suggested label is always an answer.
  if (pending.kind === 'confirm_label') {
    if (
      norm(cleaned) === norm(pending.proposedLabel) ||
      pending.suggestedLabels.some((label) => norm(label) === norm(cleaned))
    ) {
      return false;
    }
  }
  if (pending.kind === 'confirm_reference') {
    if (pending.candidateLabels.some((label) => norm(label) === norm(cleaned))) {
      return false;
    }
  }

  return COMPLETE_NEW_COMMAND.test(cleaned);
}
