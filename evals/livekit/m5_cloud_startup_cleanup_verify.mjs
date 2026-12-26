// Approved M5.1/M5.2 bounded Cloud startup & cleanup browser probe (connection-only, 0 s Gnani audio).
import { createRequire } from 'node:module';
import path from 'node:path';
import readline from 'node:readline';

const coreDir = process.env.PLAYWRIGHT_CORE_DIR;
const { chromium } = createRequire(path.join(coreDir, 'noop.js'))('playwright-core');
const [base, roomLabel = 'room', roomCapMsArg = '30000'] = process.argv.slice(2);
const roomCapMs = Number(roomCapMsArg);
const sanitize = (text) =>
  String(text || '')
    .replace(/eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+/g, '[jwt-redacted]')
    .slice(0, 220);

const browser = await chromium.launch({
  headless: true,
  args: ['--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream'],
});
const context = await browser.newContext({
  permissions: ['microphone'],
  viewport: { width: 1440, height: 900 },
});
const page = await context.newPage();

const events = [];
const errors = [];
let sessionId = null;
let capFired = false;
let capTimer = null;

page.on('console', async (message) => {
  if (message.type() === 'error') errors.push(sanitize(message.text()));
  if (message.text().includes('voice.livekit')) {
    for (const arg of message.args()) {
      try {
        const value = await arg.jsonValue();
        if (value?.component === 'voice.livekit') {
          events.push(value);
        }
      } catch {}
    }
  }
});
page.on('pageerror', (error) => errors.push(sanitize(error.message)));
page.on('response', async (response) => {
  if (response.url().endsWith('/api/voice/sessions') && response.request().method() === 'POST' && response.ok()) {
    try {
      const body = await response.json();
      sessionId = body.sessionId ?? null;
      capTimer = setTimeout(() => {
        capFired = true;
        void page.getByRole('button', { name: 'Disconnect' }).last().click().catch(() => {});
      }, Math.max(5000, roomCapMs - 1500));
    } catch {}
  }
});

const emit = (event, extra = {}) =>
  process.stdout.write(JSON.stringify({ event, roomLabel, at: Date.now(), ...extra }) + '\n');

try {
  await page.goto(base + '/sign-up');
  const tag = `${roomLabel}-${Date.now()}-${Math.floor(Math.random() * 10000)}`;
  await page.fill('#auth-email', `m5-startup-${tag}@example.test`);
  await page.fill('#auth-password', 'm5-startup-password-2026');
  await page.fill('#auth-confirm', 'm5-startup-password-2026');
  await page.click('button.site-submit');
  await page.getByRole('button', { name: /Create your first canvas|New diagram|Create/i }).first().click();
  await page.waitForSelector('#command:not([disabled])', { timeout: 15000 });

  await page.getByRole('button', { name: 'Connect mic' }).first().click();
  await page.getByText('Worker ready', { exact: true }).waitFor({ timeout: Math.max(10000, roomCapMs - 2000) });
  emit('ready', { sessionId, events });

  await new Promise((resolve) => readline.createInterface({ input: process.stdin }).once('line', resolve));
  const disconnectStart = Date.now();
  await page.getByRole('button', { name: 'Disconnect' }).last().click();
  await page.getByRole('button', { name: 'Connect mic' }).first().waitFor({ timeout: 20000 });
  const disconnectUiMs = Date.now() - disconnectStart;
  emit('disconnected', { sessionId, disconnectUiMs, capFired, events, errors });
} catch (error) {
  try {
    await page.getByRole('button', { name: 'Disconnect' }).last().click({ timeout: 2000 });
  } catch {}
  emit('failed', { sessionId, capFired, error: sanitize(error?.message || error), events, errors });
  process.exitCode = 1;
} finally {
  clearTimeout(capTimer);
  await context.close();
  await browser.close();
}
