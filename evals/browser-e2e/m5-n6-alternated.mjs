#!/usr/bin/env node
// M5.6 alternated matched N6 browser benchmark (control: legacy vs candidate: livekit-enabled config).
// Zero external calls, zero provider credentials, identical hardware/Node/Chromium/dist/.
// Usage: PLAYWRIGHT_CORE_DIR=... node evals/browser-e2e/m5-n6-alternated.mjs --pairs 4
import { spawn, execFileSync } from 'node:child_process';
import { createRequire } from 'node:module';
import { mkdtempSync, mkdirSync, writeFileSync, existsSync } from 'node:fs';
import { createServer } from 'node:net';
import { tmpdir, cpus, platform, release } from 'node:os';
import { randomBytes } from 'node:crypto';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const args = process.argv.slice(2);
const option = (name, fallback) => {
  const index = args.indexOf(`--${name}`);
  return index >= 0 ? args[index + 1] : fallback;
};
const pairs = Math.max(1, Number(option('pairs', '4')));
const coreDir = process.env.PLAYWRIGHT_CORE_DIR || path.join(process.env.HOME || '', '.npm/_npx/31e32ef8478fbf80');
let chromium;
try {
  ({ chromium } = createRequire(path.join(coreDir, 'noop.js'))('playwright-core'));
} catch {
  console.error(`playwright-core not found in ${coreDir}`);
  process.exit(2);
}
if (!existsSync(path.join(root, 'dist', 'index.html'))) {
  console.error('dist/ is missing. Run `npm run build` first.');
  process.exit(2);
}

const N6_HISTORICAL_P50_MS = 48.3;
const N6_HISTORICAL_P95_MS = 67.1;

const freePort = () =>
  new Promise((resolve, reject) => {
    const server = createServer();
    server.listen(0, '127.0.0.1', () => {
      const { port } = server.address();
      server.close(() => resolve(port));
    });
    server.on('error', reject);
  });

const percentile = (values, fraction) => {
  if (!values.length) return null;
  const sorted = [...values].sort((a, b) => a - b);
  return Math.round(sorted[Math.max(0, Math.ceil(fraction * sorted.length) - 1)] * 10) / 10;
};

const summarize = (values, failures = 0) =>
  values.length
    ? {
        n: values.length,
        failures,
        p50: percentile(values, 0.5),
        p95: percentile(values, 0.95),
        min: Math.round(Math.min(...values) * 10) / 10,
        max: Math.round(Math.max(...values) * 10) / 10,
      }
    : { n: 0, failures, p50: null, p95: null, min: null, max: null };

const components = [
  'Frontend', 'API Gateway', 'Auth Service', 'Order Service', 'Payment Service',
  'Inventory Service', 'Notification Service', 'Search Service', 'Cache Layer',
  'Message Queue', 'Worker', 'Analytics Service', 'Billing Service', 'Email Service',
  'Report Service', 'Audit Service',
];
const connections = [
  ['Frontend', 'API Gateway'], ['API Gateway', 'Auth Service'], ['API Gateway', 'Order Service'],
  ['API Gateway', 'Payment Service'], ['Order Service', 'Inventory Service'],
  ['Order Service', 'Message Queue'], ['Message Queue', 'Worker'], ['Worker', 'Email Service'],
  ['Payment Service', 'Billing Service'], ['API Gateway', 'Search Service'],
];
const logPattern = /^(.*) · (local parser|AI planner) · plan (\d+) ms · scene (\d+) ms · view ~(\d+) ms$/;

async function runOneSession(arm, sessionIndex) {
  const dataDir = mkdtempSync(path.join(tmpdir(), `voxraft-n6-${arm}-`));
  const port = await freePort();
  const base = `http://127.0.0.1:${port}`;
  const env = {
    VOXRAFT_ENV: 'development',
    PATH: process.env.PATH,
    HOME: dataDir,
    STATIC_DIR: path.join(root, 'dist'),
    AUTH_SECRET_KEY: randomBytes(32).toString('hex'),
    BOLCANVAS_DB_PATH: path.join(dataDir, 'n6.sqlite3'),
    VOXRAFT_VOICE_TRANSPORT: arm === 'candidate' ? 'livekit' : 'legacy',
  };
  if (arm === 'candidate') {
    // Non-routable offline LiveKit config: zero network or Cloud calls occur during typed edits.
    env.VOXRAFT_SPEECH_MODE = 'connection';
    env.VOXRAFT_LIVEKIT_MUTATIONS = '0';
    env.LIVEKIT_URL = 'wss://offline-n6-unused.livekit.cloud';
    env.LIVEKIT_API_KEY = 'offline-n6-key';
    env.LIVEKIT_API_SECRET = randomBytes(24).toString('hex');
  }
  const server = spawn(
    path.join(root, 'backend', '.venv', 'bin', 'uvicorn'),
    ['main:app', '--host', '127.0.0.1', '--port', String(port), '--no-server-header'],
    { cwd: path.join(root, 'backend'), env, stdio: ['ignore', 'ignore', 'ignore'] }
  );
  let browser;
  try {
    for (let attempt = 0; ; attempt++) {
      try {
        if ((await fetch(`${base}/api/health`)).ok) break;
      } catch {}
      if (attempt > 60) throw new Error(`${arm} backend did not start`);
      await new Promise((r) => setTimeout(r, 150));
    }
    browser = await chromium.launch({ headless: true });
    const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    const page = await context.newPage();
    let pageErrors = 0;
    page.on('pageerror', () => {
      pageErrors += 1;
    });
    await page.addInitScript(() => {
      window.__submits = [];
      window.__logs = [];
      let last = '';
      let sample;
      document.addEventListener('submit', () => {
        sample = { at: performance.now() };
        window.__submits.push(sample);
      }, true);
      const origFetch = window.fetch;
      window.fetch = function (url, ...rest) {
        if (sample && url === '/api/plan') sample.route ??= performance.now() - sample.at;
        return origFetch.call(this, url, ...rest);
      };
      const origSave = Storage.prototype.setItem;
      Storage.prototype.setItem = function (key, ...rest) {
        origSave.call(this, key, ...rest);
        if (sample && key.startsWith('bolcanvas.scene.v1.')) sample.saved = true;
      };
      const origDraw = CanvasRenderingContext2D.prototype.drawImage;
      CanvasRenderingContext2D.prototype.drawImage = function (...rest) {
        origDraw.apply(this, rest);
        if (sample?.saved && sample.submitToDraw === undefined && this.canvas.isConnected && this.canvas.clientWidth) {
          sample.submitToDraw = performance.now() - sample.at;
        }
      };
      new MutationObserver(() => {
        const first = document.querySelector('.log-list .log.command span:nth-child(2)');
        const text = first?.textContent || '';
        if (text && text !== last) {
          last = text;
          window.__logs.push({ text, at: performance.now() });
        }
      }).observe(document, { subtree: true, childList: true, characterData: true });
    });

    await page.goto(`${base}/sign-up`);
    await page.fill('#auth-email', `n6-${arm}-${sessionIndex}-${Date.now()}@example.com`);
    await page.fill('#auth-password', 'correct-horse-battery');
    await page.fill('#auth-confirm', 'correct-horse-battery');
    await page.click('button.site-submit');
    await page.getByRole('button', { name: /Create your first canvas|New diagram|Create/i }).first().click();
    await page.waitForSelector('#command:not([disabled])', { timeout: 10000 });

    const commands = [];
    const send = async (command, kind) => {
      const submitsBefore = await page.evaluate(() => window.__submits.length);
      const logsBefore = await page.evaluate(() => window.__logs.length);
      await page.waitForSelector('#command:not([disabled])', { timeout: 8000 });
      await page.fill('#command', command);
      await page.press('#command', 'Enter');
      try {
        await page.waitForFunction((c) => window.__logs.length > c, logsBefore, { timeout: 8000, polling: 10 });
        const { entry, submit } = await page.evaluate(
          ([lc, sc]) => ({ entry: window.__logs[lc], submit: window.__submits[sc] }),
          [logsBefore, submitsBefore]
        );
        const match = logPattern.exec(entry.text);
        if (!match || match[1] !== command) {
          commands.push({ command, kind, ok: false });
          return;
        }
        commands.push({
          command,
          kind,
          ok: true,
          plan: +match[3],
          scene: +match[4],
          view: +match[5],
          submitToDraw: Number.isFinite(submit.submitToDraw) ? Math.round(submit.submitToDraw * 10) / 10 : null,
          submitToLog: Math.round((entry.at - submit.at) * 10) / 10,
        });
      } catch {
        commands.push({ command, kind, ok: false });
      }
    };
    await send('Use architecture', 'setup');
    for (const name of components) await send(`Add ${name}`, 'add');
    for (const [from, to] of connections) await send(`Connect ${from} to ${to}`, 'connect');

    const ok = commands.filter((c) => c.ok);
    const submitToLog = summarize(ok.map((c) => c.submitToLog), commands.length - ok.length);
    const submitToDraw = summarize(ok.map((c) => c.submitToDraw).filter(Number.isFinite), commands.length - ok.filter((c) => Number.isFinite(c.submitToDraw)).length);
    const browserVersion = browser.version();
    await context.close();
    return {
      arm,
      sessionIndex,
      browserVersion,
      commandsTotal: commands.length,
      commandsOk: ok.length,
      failures: commands.length - ok.length,
      pageErrors,
      submitToLog,
      submitToDraw,
      plan: summarize(ok.map((c) => c.plan)),
      scene: summarize(ok.map((c) => c.scene)),
      view: summarize(ok.map((c) => c.view)),
      values: ok.map((c) => c.submitToLog),
      drawValues: ok.map((c) => c.submitToDraw).filter(Number.isFinite),
    };
  } finally {
    await browser?.close().catch(() => {});
    if (!server.killed) server.kill('SIGTERM');
  }
}

async function main() {
  const schedule = [];
  for (let i = 0; i < pairs; i++) {
    if (i % 2 === 0) schedule.push(['control', i + 1], ['candidate', i + 1]);
    else schedule.push(['candidate', i + 1], ['control', i + 1]);
  }
  const sessions = [];
  for (const [arm, idx] of schedule) {
    const s = await runOneSession(arm, idx);
    sessions.push(s);
    console.log(`[pair ${idx}] ${arm.padEnd(9)} ok=${s.commandsOk}/${s.commandsTotal} submitToLog p50=${s.submitToLog.p50} p95=${s.submitToLog.p95} draw p50=${s.submitToDraw.p50}`);
  }

  const agg = (arm) => {
    const list = sessions.filter((s) => s.arm === arm);
    const allLog = list.flatMap((s) => s.values);
    const allDraw = list.flatMap((s) => s.drawValues);
    const failures = list.reduce((sum, s) => sum + s.failures, 0);
    const total = list.reduce((sum, s) => sum + s.commandsTotal, 0);
    const p50s = list.map((s) => s.submitToLog.p50);
    const p95s = list.map((s) => s.submitToLog.p95);
    const submitToLog = summarize(allLog, failures);
    return {
      sessions: list.length,
      commandsTotal: total,
      failures,
      pageErrors: list.reduce((sum, s) => sum + s.pageErrors, 0),
      submitToLog,
      submitToDraw: summarize(allDraw, total - allDraw.length),
      perSessionP50SpreadMs: Math.round((Math.max(...p50s) - Math.min(...p50s)) * 10) / 10,
      perSessionP95SpreadMs: Math.round((Math.max(...p95s) - Math.min(...p95s)) * 10) / 10,
      passesHistoricalN6P50: submitToLog.p50 <= N6_HISTORICAL_P50_MS,
      passesHistoricalN6P95: submitToLog.p95 <= N6_HISTORICAL_P95_MS,
    };
  };

  const control = agg('control');
  const candidate = agg('candidate');
  const git = (...g) => {
    try {
      return execFileSync('git', g, { cwd: root }).toString().trim();
    } catch {
      return null;
    }
  };

  const report = {
    category: 'BROWSER_E2E_MATCHED_ALTERNATED',
    generatedAt: new Date().toISOString(),
    commit: git('rev-parse', 'HEAD'),
    workingTreeDirty: !!git('status', '--porcelain'),
    environment: {
      node: process.version,
      platform: `${platform()} ${release()}`,
      cpu: cpus()[0]?.model,
      cores: cpus().length,
      browser: `chromium ${sessions[0]?.browserVersion}`,
    },
    pairs,
    schedule: schedule.map(([arm, pair]) => ({ pair, arm })),
    historicalThresholds: {
      p50MaxMs: N6_HISTORICAL_P50_MS,
      p95MaxMs: N6_HISTORICAL_P95_MS,
      baselineP50Ms: 43.9,
      baselineP95Ms: 53.7,
    },
    control,
    candidate,
    deltaCandidateMinusControl: {
      submitToLogP50Ms: Math.round((candidate.submitToLog.p50 - control.submitToLog.p50) * 10) / 10,
      submitToLogP95Ms: Math.round((candidate.submitToLog.p95 - control.submitToLog.p95) * 10) / 10,
      submitToDrawP50Ms: Math.round((candidate.submitToDraw.p50 - control.submitToDraw.p50) * 10) / 10,
      submitToDrawP95Ms: Math.round((candidate.submitToDraw.p95 - control.submitToDraw.p95) * 10) / 10,
    },
    sessions: sessions.map(({ values, drawValues, ...rest }) => rest),
  };

  const outDir = path.join(root, 'evals', 'results', 'm5-benchmarks');
  mkdirSync(outDir, { recursive: true, mode: 0o700 });
  const outPath = path.join(outDir, 'n6-alternated.json');
  writeFileSync(outPath, JSON.stringify(report, null, 2) + '\n', { mode: 0o600 });
  console.log(JSON.stringify({
    savedTo: path.relative(root, outPath),
    control: { submitToLog: control.submitToLog, submitToDraw: control.submitToDraw, p50Spread: control.perSessionP50SpreadMs, p95Spread: control.perSessionP95SpreadMs },
    candidate: { submitToLog: candidate.submitToLog, submitToDraw: candidate.submitToDraw, p50Spread: candidate.perSessionP50SpreadMs, p95Spread: candidate.perSessionP95SpreadMs },
    deltaCandidateMinusControl: report.deltaCandidateMinusControl,
  }, null, 2));
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
