import {z} from 'zod';

const id=z.string().min(1).max(128);
const uuid=z.string().uuid();
const sequence=z.number().int().nonnegative().safe();
export const voiceSelectionSchema=z.object({
  nodeId:id.nullable(),nodeIds:z.array(id).max(16),edgeId:id.nullable()
}).strict();

const base=z.object({
  version:z.literal(1),commandId:z.string().regex(/^voice:[0-9a-f-]{36}$/).max(64),
  source:z.literal('livekit'),turnId:uuid,sessionId:uuid,projectId:id,
  sequence,transcript:z.string().min(1).max(500)
}).strict();

export const voiceSnapshotRequestSchema=base;
export const voiceSnapshotResponseSchema=z.object({
  version:z.literal(1),commandId:base.shape.commandId,turnId:uuid,sessionId:uuid,projectId:id,sequence,
  sceneRevision:sequence,contextEpoch:sequence,selection:voiceSelectionSchema,
  keyterms:z.array(z.string().min(2).max(64)).max(64).optional()
}).strict();

export const voiceCommandRequestSchema=base.extend({
  expectedRevision:sequence,contextEpoch:sequence,selection:voiceSelectionSchema
}).strict();

export const voiceCommandReceiptSchema=z.object({
  version:z.literal(1),commandId:base.shape.commandId,turnId:uuid,sessionId:uuid,projectId:id,sequence,
  outcome:z.enum(['applied','no_change','clarification_required','stale_revision',
    'rejected','failed','cancelled','outcome_unknown']),
  committedRevision:sequence,
  persistence:z.enum(['pending','saved','failed','not_required']),
  replayed:z.boolean(),
  timing:z.object({queueMs:z.number().nonnegative(),executionMs:z.number().nonnegative(),totalMs:z.number().nonnegative()}).strict().optional(),
  reason:z.string().max(300).optional()
}).strict();

export type VoiceSelection=z.infer<typeof voiceSelectionSchema>;
export type VoiceSnapshotRequest=z.infer<typeof voiceSnapshotRequestSchema>;
export type VoiceSnapshotResponse=z.infer<typeof voiceSnapshotResponseSchema>;
export type VoiceCommandRequest=z.infer<typeof voiceCommandRequestSchema>;
export type VoiceCommandReceipt=z.infer<typeof voiceCommandReceiptSchema>;
export type VoiceRpcHandlers={
  snapshot:(request:VoiceSnapshotRequest)=>Promise<VoiceSnapshotResponse>;
  execute:(request:VoiceCommandRequest)=>Promise<VoiceCommandReceipt>;
  isCurrentProject:()=>boolean;
};

export function stableVoiceCommandId(turnId:string){return `voice:${turnId}`;}
