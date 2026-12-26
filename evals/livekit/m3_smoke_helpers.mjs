// Pure offline-testable helpers for the bounded M3 LiveKit mutation smoke harness.

/**
 * Construct an absolute project persistence URL using an explicit base origin/URL.
 * Never calls `new URL(pathname)` without a base.
 */
export function buildProjectPersistenceUrl(originOrHref, projectIdOrPathname) {
  if (typeof originOrHref !== 'string' || !originOrHref.trim()) {
    throw new Error('base origin is required to build project persistence URL');
  }
  const base = new URL(originOrHref);
  if (typeof projectIdOrPathname !== 'string' || !projectIdOrPathname.trim()) {
    throw new Error('projectId is required to build project persistence URL');
  }
  const raw = projectIdOrPathname.trim();
  const id = raw.includes('/') ? raw.split('/').filter(Boolean).at(-1) : raw;
  if (!id || id === '.' || id === '..') {
    throw new Error('invalid projectId for persistence URL');
  }
  return new URL(`/api/projects/${encodeURIComponent(id)}`, base.origin).toString();
}

/**
 * Extract the project ID from a full URL or pathname using an explicit base when needed.
 */
export function extractProjectId(urlOrPathname, baseOrigin) {
  if (typeof urlOrPathname !== 'string' || !urlOrPathname.trim()) {
    throw new Error('URL or pathname is required');
  }
  const parsed = baseOrigin ? new URL(urlOrPathname, baseOrigin) : new URL(urlOrPathname);
  const id = parsed.pathname.split('/').filter(Boolean).at(-1);
  if (!id) {
    throw new Error('could not extract projectId from URL');
  }
  return decodeURIComponent(id);
}

/**
 * Match a completed voice turn to its real (non-replayed, non-conflict) command receipt.
 */
export function matchTurnReceipt(events, turn) {
  if (!Array.isArray(events) || !turn || typeof turn.turnId !== 'string' || !turn.turnId) {
    return undefined;
  }
  const commandId = `voice:${turn.turnId}`;
  return events.find(
    (item) =>
      item &&
      item.component === 'voice.command' &&
      item.commandId === commandId &&
      (item.turnId === undefined || item.turnId === turn.turnId) &&
      !item.replayed &&
      item.reason !== 'command_id_conflict'
  );
}

/**
 * Verify exact ordered turn-to-receipt attribution for the expected clip list.
 */
export function validateFiveTurnAttribution(clips, steps) {
  if (!Array.isArray(clips) || !Array.isArray(steps)) {
    return { ok: false, reason: 'invalid_inputs' };
  }
  const speech = steps.filter((step) => step && step.kind === 'speech');
  if (speech.length !== clips.length) {
    return { ok: false, reason: `expected ${clips.length} speech steps, got ${speech.length}` };
  }
  const turnIds = speech.map((step) => step.turn?.turnId);
  if (turnIds.some((id) => typeof id !== 'string' || !id)) {
    return { ok: false, reason: 'missing_turn_id' };
  }
  if (new Set(turnIds).size !== clips.length) {
    return { ok: false, reason: 'duplicate_turn_id' };
  }
  for (let index = 0; index < clips.length; index++) {
    const step = speech[index];
    if (step.slot !== clips[index]) {
      return { ok: false, reason: `slot_mismatch_at_${index}` };
    }
    const receipt = step.receipt;
    if (!receipt || receipt.commandId !== `voice:${step.turn.turnId}`) {
      return { ok: false, reason: `receipt_command_id_mismatch_at_${index}` };
    }
    if (receipt.turnId !== undefined && receipt.turnId !== step.turn.turnId) {
      return { ok: false, reason: `receipt_turn_id_mismatch_at_${index}` };
    }
    if (receipt.replayed) {
      return { ok: false, reason: `replayed_receipt_at_${index}` };
    }
    if (receipt.reason === 'command_id_conflict') {
      return { ok: false, reason: `conflict_receipt_at_${index}` };
    }
  }
  return { ok: true };
}

/**
 * Verify the persisted backend project matches the final browser canonical scene.
 */
export function validatePersistedScene(stored, finalScene) {
  if (!stored || stored.status !== 200) {
    return { ok: false, reason: `http_status_${stored?.status ?? 'missing'}` };
  }
  if (!finalScene || typeof finalScene.revision !== 'number') {
    return { ok: false, reason: 'missing_final_scene' };
  }
  if (stored.revision !== finalScene.revision) {
    return { ok: false, reason: `revision_mismatch:${stored.revision}!=${finalScene.revision}` };
  }
  const expectedNodes = Array.isArray(finalScene.nodes) ? finalScene.nodes.length : finalScene.nodes;
  const expectedEdges = Array.isArray(finalScene.edges) ? finalScene.edges.length : finalScene.edges;
  if (stored.nodes !== expectedNodes) {
    return { ok: false, reason: `node_count_mismatch:${stored.nodes}!=${expectedNodes}` };
  }
  if (stored.edges !== expectedEdges) {
    return { ok: false, reason: `edge_count_mismatch:${stored.edges}!=${expectedEdges}` };
  }
  return { ok: true };
}

/**
 * Poll a persistence endpoint until it reports at least `expectedRevision` or times out.
 */
export async function pollProjectPersistence({
  url,
  expectedRevision,
  fetchImpl = globalThis.fetch,
  timeoutMs = 6000,
  intervalMs = 200,
  now = () => Date.now(),
  sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
}) {
  const deadline = now() + timeoutMs;
  let last = { status: 0 };
  while (true) {
    const response = await fetchImpl(url);
    if (response.ok) {
      const value = (await response.json()).project;
      last = {
        status: response.status,
        revision: value?.sceneRevision,
        nodes: value?.scene?.nodes?.length,
        edges: value?.scene?.edges?.length,
      };
      if (typeof last.revision === 'number' && last.revision >= expectedRevision) {
        return last;
      }
    } else {
      last = { status: response.status };
    }
    if (now() >= deadline) {
      return last;
    }
    await sleep(intervalMs);
  }
}
