import assert from 'node:assert/strict';
import http from 'node:http';
import { test } from 'node:test';
import {
  buildProjectPersistenceUrl,
  extractProjectId,
  matchTurnReceipt,
  pollProjectPersistence,
  validateFiveTurnAttribution,
  validatePersistedScene,
} from './m3_smoke_helpers.mjs';

const CLIPS = ['rec-0007', 'rec-0004', 'rec-0010', 'rec-0014', 'rec-0022'];

function makeSteps() {
  return CLIPS.map((slot, index) => {
    const turnId = `00000000-0000-4000-8000-00000000000${index + 1}`;
    return {
      kind: 'speech',
      slot,
      turn: { turnId, sequence: index },
      receipt: {
        component: 'voice.command',
        commandId: `voice:${turnId}`,
        turnId,
        outcome: 'applied',
        replayed: false,
      },
    };
  });
}

test('buildProjectPersistenceUrl constructs valid absolute URLs without bare pathname crash', () => {
  assert.equal(
    buildProjectPersistenceUrl('http://127.0.0.1:4321', '/app/proj-123'),
    'http://127.0.0.1:4321/api/projects/proj-123'
  );
  assert.equal(
    buildProjectPersistenceUrl('http://127.0.0.1:4321/app/proj-123', 'proj 123/extra'),
    'http://127.0.0.1:4321/api/projects/extra'
  );
  assert.equal(extractProjectId('http://127.0.0.1:4321/app/proj%201'), 'proj 1');
  assert.equal(extractProjectId('/app/proj-2', 'http://127.0.0.1:4321'), 'proj-2');
  assert.throws(() => buildProjectPersistenceUrl('', 'proj-123'));
  assert.throws(() => buildProjectPersistenceUrl('http://127.0.0.1:4321', ''));
  assert.throws(() => buildProjectPersistenceUrl('http://127.0.0.1:4321', '///'));
});

test('matchTurnReceipt ignores replay and conflict probes and checks turnId binding', () => {
  const turn = { turnId: '11111111-1111-4111-8111-111111111111' };
  const events = [
    { component: 'voice.command', commandId: `voice:${turn.turnId}`, turnId: turn.turnId, replayed: true },
    { component: 'voice.command', commandId: `voice:${turn.turnId}`, turnId: turn.turnId, reason: 'command_id_conflict' },
    { component: 'voice.command', commandId: `voice:${turn.turnId}`, turnId: 'wrong-turn', replayed: false },
    { component: 'voice.command', commandId: `voice:${turn.turnId}`, turnId: turn.turnId, outcome: 'applied', replayed: false },
  ];
  const matched = matchTurnReceipt(events, turn);
  assert.equal(matched?.outcome, 'applied');
  assert.equal(matched?.turnId, turn.turnId);
  assert.equal(matchTurnReceipt(events.slice(0, 3), turn), undefined);
});

test('validateFiveTurnAttribution accepts valid 5-turn run and rejects anomalies', () => {
  assert.deepEqual(validateFiveTurnAttribution(CLIPS, makeSteps()), { ok: true });

  const duplicate = makeSteps();
  duplicate[4].turn.turnId = duplicate[3].turn.turnId;
  duplicate[4].receipt.commandId = `voice:${duplicate[4].turn.turnId}`;
  duplicate[4].receipt.turnId = duplicate[4].turn.turnId;
  assert.equal(validateFiveTurnAttribution(CLIPS, duplicate).ok, false);

  const missing = makeSteps().slice(0, 4);
  assert.equal(validateFiveTurnAttribution(CLIPS, missing).ok, false);

  const mismatchedCommand = makeSteps();
  mismatchedCommand[2].receipt.commandId = 'voice:other';
  assert.equal(validateFiveTurnAttribution(CLIPS, mismatchedCommand).ok, false);

  const conflict = makeSteps();
  conflict[1].receipt.reason = 'command_id_conflict';
  assert.equal(validateFiveTurnAttribution(CLIPS, conflict).ok, false);

  const replayed = makeSteps();
  replayed[0].receipt.replayed = true;
  assert.equal(validateFiveTurnAttribution(CLIPS, replayed).ok, false);

  const wrongSlot = makeSteps();
  wrongSlot[0].slot = 'rec-9999';
  assert.equal(validateFiveTurnAttribution(CLIPS, wrongSlot).ok, false);
});

test('validatePersistedScene enforces status, revision, node count, and edge count', () => {
  const finalScene = { revision: 10, nodes: [1, 2, 3, 4, 5], edges: [1] };
  assert.deepEqual(
    validatePersistedScene({ status: 200, revision: 10, nodes: 5, edges: 1 }, finalScene),
    { ok: true }
  );
  assert.equal(validatePersistedScene({ status: 200, revision: 9, nodes: 5, edges: 1 }, finalScene).ok, false);
  assert.equal(validatePersistedScene({ status: 200, revision: 10, nodes: 4, edges: 1 }, finalScene).ok, false);
  assert.equal(validatePersistedScene({ status: 200, revision: 10, nodes: 5, edges: 2 }, finalScene).ok, false);
  assert.equal(validatePersistedScene({ status: 500, revision: 10, nodes: 5, edges: 1 }, finalScene).ok, false);
});

test('pollProjectPersistence waits on local HTTP server until expected revision is stored', async () => {
  let calls = 0;
  const server = http.createServer((req, res) => {
    if (req.url === '/api/projects/proj-local') {
      calls += 1;
      const revision = calls === 1 ? 9 : 10;
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(
        JSON.stringify({
          project: {
            sceneRevision: revision,
            scene: { nodes: new Array(5).fill({}), edges: new Array(1).fill({}) },
          },
        })
      );
      return;
    }
    res.writeHead(404);
    res.end();
  });
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  try {
    const address = server.address();
    const base = `http://127.0.0.1:${address.port}`;
    const url = buildProjectPersistenceUrl(base, '/app/proj-local');
    const stored = await pollProjectPersistence({
      url,
      expectedRevision: 10,
      timeoutMs: 2000,
      intervalMs: 10,
    });
    assert.equal(calls, 2);
    assert.deepEqual(validatePersistedScene(stored, { revision: 10, nodes: new Array(5), edges: new Array(1) }), {
      ok: true,
    });
  } finally {
    await new Promise((resolve) => server.close(resolve));
  }
});
