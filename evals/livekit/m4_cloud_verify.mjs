// Approved bounded M4 Cloud verification browser harness (one arm per invocation).
// Phase A plays the byte-identical paired WAV once while capturing segment/turn/receipt timing.
// Phase B (strictly AFTER matchedWindowEndedAtMs) runs lease-renewal, Undo, and persistence probes.
// Phase C disconnects cleanly and emits sanitized JSON to stdout.
import { createRequire } from 'node:module';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import {
  buildProjectPersistenceUrl,
  extractProjectId,
  matchTurnReceipt,
  validatePersistedScene,
} from './m3_smoke_helpers.mjs';

const [base, pairedWavPath, armName, roomCapMsArg] = process.argv.slice(2);
if (!base || !pairedWavPath || !armName) {
  throw new Error('Usage: m4_cloud_verify.mjs <baseUrl> <pairedWavPath> <armName> [roomCapMs]');
}
const roomCapMs = Number(roomCapMsArg || 70000);
const require = createRequire(path.join(process.env.PLAYWRIGHT_CORE_DIR, 'noop.js'));
const { chromium } = require('playwright-core');
const pairedAudioB64 = readFileSync(pairedWavPath).toString('base64');

const browser = await chromium.launch({
  headless: true,
  args: ['--autoplay-policy=no-user-gesture-required'],
});
const context = await browser.newContext({
  permissions: ['microphone'],
  viewport: { width: 1440, height: 900 },
});
const page = await context.newPage();

const events = [];
const errors = [];
const sessionPolls = [];
const setupSteps = [];
let ticket = null;
let capFired = false;
let capTimer = null;
let plannerMockCalls = 0;
let projectId = null;
let matchedWindowEndedAtMs = null;

const emit = (event, extra = {}) =>
  process.stdout.write(JSON.stringify({ event, arm: armName, at: Date.now(), ...extra }) + '\n');

const sanitizeText = (text) =>
  String(text || '')
    .replace(/eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+/g, '[jwt-redacted]')
    .slice(0, 220);

page.on('console', async (message) => {
  if (message.type() === 'error') errors.push(sanitizeText(message.text()));
  if (message.type() !== 'info') return;
  for (const arg of message.args()) {
    try {
      const value = await arg.jsonValue();
      if (value?.component?.startsWith('voice.')) {
        events.push(value);
      }
    } catch {}
  }
});

page.on('pageerror', (error) => errors.push(`pageerror:${sanitizeText(error.message)}`));

page.on('response', async (response) => {
  const url = response.url();
  const method = response.request().method();
  if (url.endsWith('/api/voice/sessions') && method === 'POST' && response.ok()) {
    try {
      const body = await response.json();
      // Never retain token or api secret in browser event output.
      ticket = {
        sessionId: body.sessionId,
        room: body.room,
        identity: body.identity,
        agentIdentity: body.agentIdentity,
        mutationEnabled: body.mutationEnabled,
      };
      capTimer = setTimeout(() => {
        capFired = true;
        void page.getByRole('button', { name: 'Disconnect' }).last().click().catch(() => {});
      }, Math.max(10000, roomCapMs - 2000));
    } catch {}
    return;
  }
  if (
    ticket?.sessionId &&
    method === 'GET' &&
    url.includes(`/api/voice/sessions/${encodeURIComponent(ticket.sessionId)}`)
  ) {
    try {
      const payload = response.ok() ? await response.json() : null;
      const atMs = await page.evaluate(() => performance.now()).catch(() => null);
      sessionPolls.push({
        atMs,
        status: response.status(),
        sessionStatus: payload?.status ?? null,
        expiresAt: payload?.expiresAt ?? null,
      });
    } catch {}
  }
});

await page.addInitScript(() => {
  window.__m4AudioContext = null;
  window.__m4Destination = null;
  window.__m4TrackSupplied = false;
  window.__m5PaintByCommandId = {};
  const originalInfo = console.info.bind(console);
  console.info = (...args) => {
    const first = args[0];
    if (first && first.component === 'voice.command' && typeof first.commandId === 'string') {
      const cid = first.commandId;
      requestAnimationFrame(() =>
        requestAnimationFrame(() => {
          window.__m5PaintByCommandId[cid] = performance.now();
        })
      );
    }
    return originalInfo(...args);
  };
  const original = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
  navigator.mediaDevices.getUserMedia = async (constraints) => {
    if (!constraints?.audio) return original(constraints);
    const audioContext = window.__m4AudioContext ?? new AudioContext();
    const destination = window.__m4Destination ?? audioContext.createMediaStreamDestination();
    window.__m4AudioContext = audioContext;
    window.__m4Destination = destination;
    window.__m4TrackSupplied = true;
    return destination.stream;
  };
});

const scene = () =>
  page.evaluate(() => {
    const key = Object.keys(localStorage).find((item) => item.startsWith('bolcanvas.scene.v1.'));
    const revisionKey = Object.keys(localStorage).find((item) => item.startsWith('bolcanvas.revision.v1.'));
    if (!key) return null;
    const value = JSON.parse(localStorage.getItem(key));
    return {
      revision: Number(localStorage.getItem(revisionKey) || 0),
      nodes: value.nodes.map((n) => ({ id: n.id, label: n.label, x: n.x, y: n.y, color: n.color })),
      edges: value.edges.map((e) => ({ id: e.id, sourceId: e.sourceId, targetId: e.targetId })),
      past: value.past.length,
    };
  });

const sendTyped = async (text) => {
  await page.waitForSelector('#command:not([disabled])', { timeout: 10000 });
  const before = (await scene())?.revision ?? 0;
  await page.fill('#command', text);
  await page.press('#command', 'Enter');
  await page.waitForFunction(
    (revision) => {
      const key = Object.keys(localStorage).find((item) => item.startsWith('bolcanvas.revision.v1.'));
      return Number(localStorage.getItem(key) || 0) > revision;
    },
    before,
    { timeout: 10000 }
  );
  const current = await scene();
  setupSteps.push({ text, revision: current?.revision });
  return current;
};

try {
  // Single authored mock ONLY for the correction clip ("No, use Redis instead"). Zero external LLM keys exist.
  await page.route('**/api/plan', async (route) => {
    if (route.request().method() === 'POST') {
      let body;
      try {
        body = JSON.parse(route.request().postData() || '{}');
      } catch {}
      if (body?.revision_of && /use redis instead/i.test(body.text || '')) {
        if (plannerMockCalls >= 1) {
          return route.fulfill({
            status: 429,
            contentType: 'application/json',
            body: JSON.stringify({ detail: 'M4 verification planner mock cap reached' }),
          });
        }
        plannerMockCalls += 1;
        return route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({ actions: [{ type: 'ADD_NODE', label: 'Redis' }], mode: 'llm' }),
        });
      }
    }
    await route.continue();
  });

  await page.goto(base + '/sign-up');
  const tag = `${armName}-${Date.now()}`;
  await page.fill('#auth-email', `m4-${tag}@example.test`);
  await page.fill('#auth-password', 'm4-verify-password-2026');
  await page.fill('#auth-confirm', 'm4-verify-password-2026');
  await page.click('button.site-submit');
  await page.getByRole('button', { name: /Create your first canvas|New diagram|Create/i }).first().click();
  await page.waitForSelector('#command:not([disabled])', { timeout: 15000 });
  projectId = extractProjectId(page.url());
  const persistenceUrl = buildProjectPersistenceUrl(base, projectId);

  // Pre-seed deterministic canvas before starting the room clock.
  for (const text of [
    'Use architecture',
    'Add Frontend',
    'Add API Gateway',
    'Add Database',
    'Add Auth Service',
    'Add Kafka',
  ]) {
    await sendTyped(text);
  }
  const initialScene = await scene();

  await page.getByRole('button', { name: 'Connect mic' }).first().click();
  await page.getByText('Worker ready', { exact: true }).waitFor({ timeout: 45000 });
  // Gnani 1.9.5 emits no provider event on silence, so do not wait for LISTENING here.
  // Worker logs confirm mic_subscribe_ms < 1 ms and stt_init_ms < 1 ms once Worker ready fires.
  await page.waitForTimeout(300);
  const workerReadyAtMs = await page.evaluate(() => performance.now());
  emit('ready', { projectId, sessionId: ticket?.sessionId, initialScene });

  // ── PHASE A: Matched audio window (identical for adaptive and fixed arms) ──
  const playback = await page.evaluate(async (data) => {
    const ctx = window.__m4AudioContext;
    const dest = window.__m4Destination;
    if (!ctx || !dest || !window.__m4TrackSupplied || dest.stream.getAudioTracks()[0].readyState !== 'live') {
      throw new Error('microphone injection missing');
    }
    await ctx.resume();
    const bytes = Uint8Array.from(atob(data), (c) => c.charCodeAt(0));
    const buffer = await ctx.decodeAudioData(bytes.buffer);
    const source = ctx.createBufferSource();
    source.buffer = buffer;
    source.connect(dest);
    const playbackStartMs = performance.now();
    await new Promise((resolve, reject) => {
      source.onended = resolve;
      try {
        source.start();
      } catch (err) {
        reject(err);
      }
    });
    return {
      playbackStartMs,
      playbackEndMs: performance.now(),
      decodedAudioSeconds: buffer.duration,
    };
  }, pairedAudioB64);

  // Wait up to 3500 ms after audio end for final turn/receipt delivery inside matched window.
  const graceDeadline = Date.now() + 3500;
  while (Date.now() < graceDeadline && !capFired) {
    const turns = events.filter((e) => e.component === 'voice.turn');
    if (turns.length >= 4 && turns.every((t) => !!matchTurnReceipt(events, t))) break;
    await page.waitForTimeout(50);
  }

  matchedWindowEndedAtMs = await page.evaluate(() => performance.now());
  await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  const paintByCommandId = await page.evaluate(() => ({ ...(window.__m5PaintByCommandId || {}) }));
  const matchedSegments = events.filter((e) => e.component === 'voice.segment');
  const matchedTurns = events.filter((e) => e.component === 'voice.turn');
  const matchedCommands = events.filter((e) => e.component === 'voice.command');
  const matchedPairs = matchedTurns.map((turn) => {
    const receipt = matchTurnReceipt(events, turn);
    const paintAtMs = receipt?.commandId ? (paintByCommandId[receipt.commandId] ?? null) : null;
    return {
      turn,
      receipt: receipt ? { ...receipt, paintAtMs } : receipt,
    };
  });
  const sceneAfterMatchedVoice = await scene();
  const plannerMockCallsAfterMatchedVoice = plannerMockCalls;
  emit('phase_a_done', {
    turnCount: matchedTurns.length,
    segmentCount: matchedSegments.length,
    commandCount: matchedCommands.length,
    plannerMockCalls: plannerMockCallsAfterMatchedVoice,
  });

  // ── PHASE B: Post-matched lifecycle probes (excluded from matched audio timing) ──
  const pollsBefore = sessionPolls.length;
  const leaseProbeStartedAtMs = await page.evaluate(() => performance.now());
  await page.evaluate(() => {
    Object.defineProperty(document, 'visibilityState', {
      configurable: true,
      get: () => 'visible',
    });
    document.dispatchEvent(new Event('visibilitychange'));
  });
  const leaseDeadline = Date.now() + 3000;
  while (Date.now() < leaseDeadline && sessionPolls.length <= pollsBefore && !capFired) {
    await page.waitForTimeout(50);
  }
  const newLeasePoll = sessionPolls.length > pollsBefore ? sessionPolls.at(-1) : null;
  const leaseProbe = {
    ok: !!(newLeasePoll && newLeasePoll.status === 200 && newLeasePoll.sessionStatus === 'active'),
    status: newLeasePoll?.status ?? null,
    sessionStatus: newLeasePoll?.sessionStatus ?? null,
    expiresAt: newLeasePoll?.expiresAt ?? null,
    latencyMs:
      newLeasePoll?.atMs != null && leaseProbeStartedAtMs != null
        ? Math.round((newLeasePoll.atMs - leaseProbeStartedAtMs) * 10) / 10
        : null,
  };
  emit('lease_probe_done', leaseProbe);

  let undoProbe = { ok: false, error: 'skipped_due_to_cap' };
  let finalScene = sceneAfterMatchedVoice;
  if (!capFired) {
    try {
      finalScene = await sendTyped('Undo');
      const redisNode = finalScene?.nodes?.find((n) => /^redis$/i.test(n.label));
      const kafkaNode = finalScene?.nodes?.find((n) => /^kafka$/i.test(n.label));
      undoProbe = {
        ok:
          finalScene.revision > sceneAfterMatchedVoice.revision &&
          finalScene.edges.length === 0 &&
          !!redisNode &&
          redisNode.color === '#3b82f6' &&
          !kafkaNode,
        revisionBefore: sceneAfterMatchedVoice.revision,
        revisionAfter: finalScene.revision,
        edgesAfter: finalScene.edges.length,
        redisColorAfter: redisNode?.color ?? null,
        kafkaPresentAfter: !!kafkaNode,
      };
    } catch (err) {
      undoProbe = { ok: false, error: sanitizeText(err?.message || err) };
    }
  }
  emit('undo_probe_done', undoProbe);

  let stored = null;
  try {
    await page.waitForFunction(
      async ({ revision, url }) => {
        const res = await fetch(url);
        return res.ok && (await res.json()).project?.sceneRevision >= revision;
      },
      { revision: finalScene.revision, url: persistenceUrl },
      { timeout: 6000, polling: 200 }
    );
    stored = await page.evaluate(async (url) => {
      const res = await fetch(url);
      if (!res.ok) return { status: res.status };
      const proj = (await res.json()).project;
      return {
        status: res.status,
        revision: proj.sceneRevision,
        nodes: proj.scene?.nodes?.length ?? 0,
        edges: proj.scene?.edges?.length ?? 0,
      };
    }, persistenceUrl);
  } catch (err) {
    stored = { status: 0, error: sanitizeText(err?.message || err) };
  }
  const persistenceCheck = validatePersistedScene(stored, finalScene);
  emit('persistence_done', { ok: persistenceCheck.ok, stored });

  // ── PHASE C: Clean disconnect ──
  await page.getByRole('button', { name: 'Disconnect' }).last().click();
  await page.getByRole('button', { name: 'Connect mic' }).first().waitFor({ timeout: 12000 });

  emit('complete', {
    projectId,
    sessionId: ticket?.sessionId,
    workerReadyAtMs,
    playback,
    matchedWindowEndedAtMs,
    initialScene,
    sceneAfterMatchedVoice,
    finalScene,
    setupSteps,
    matchedSegments,
    matchedTurns,
    matchedCommands,
    matchedPairs,
    paintByCommandId,
    plannerMockCallsAfterMatchedVoice,
    plannerMockCallsTotal: plannerMockCalls,
    leaseProbe,
    sessionPolls,
    undoProbe,
    stored,
    persistenceOk: persistenceCheck.ok,
    persistenceReason: persistenceCheck.ok ? null : persistenceCheck.reason,
    events,
    errors,
    capFired,
  });
} catch (error) {
  try {
    await page.getByRole('button', { name: 'Disconnect' }).last().click({ timeout: 2000 });
  } catch {}
  emit('failed', {
    projectId,
    sessionId: ticket?.sessionId,
    error: sanitizeText(error?.message || error),
    events,
    errors,
    sessionPolls,
    plannerMockCalls,
    capFired,
  });
  process.exitCode = 1;
} finally {
  clearTimeout(capTimer);
  try {
    await page.getByRole('button', { name: 'Disconnect' }).last().click({ timeout: 2000 });
  } catch {}
  await context.close();
  await browser.close();
}
