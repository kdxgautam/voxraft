// Approved-only M3.2 batch browser arm (shadow mode, VOXRAFT_LIVEKIT_MUTATIONS=0).
// Publishes one stitched matched WAV once as a LiveKit microphone and collects transcript events.
import { createRequire } from 'node:module';
import fs from 'node:fs';
import path from 'node:path';

const require = createRequire(path.join(process.env.PLAYWRIGHT_CORE_DIR, 'noop.js'));
const { chromium } = require('playwright-core');

const [base, wavPath, sdkAsset, expectedTurnsArg, roomCapMsArg, userTag] = process.argv.slice(2);
const expectedTurns = Number(expectedTurnsArg || 5);
const roomCapMs = Number(roomCapMsArg || 110000);
const audio = fs.readFileSync(wavPath).toString('base64');

const browser = await chromium.launch({
  headless: true,
  args: ['--autoplay-policy=no-user-gesture-required'],
});
const context = await browser.newContext();
const page = await context.newPage();

try {
  await page.goto(base + '/sign-up');
  await page.fill('#auth-email', `m32-${userTag}-${Date.now()}@example.test`);
  await page.fill('#auth-password', 'm32-ablation-password-2026');
  await page.fill('#auth-confirm', 'm32-ablation-password-2026');
  await page.click('button.site-submit');
  await page.getByRole('button', { name: /Create your first canvas|New diagram|Create/i }).first().click();
  await page.waitForURL(/\/app\/[^/]+$/, { timeout: 15000 });
  const projectId = new URL(page.url()).pathname.split('/').filter(Boolean).at(-1);

  const result = await page.evaluate(
    async ({ audio, asset, projectId, expectedTurns, roomCapMs }) => {
      const { Room, RoomEvent, Track } = await import(`/assets/${asset}`);
      const response = await fetch('/api/voice/sessions', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ projectId, requestId: crypto.randomUUID() }),
      });
      if (!response.ok) throw new Error(`session_${response.status}`);
      const ticket = await response.json();
      const events = [];
      const room = new Room();
      let playbackStartMs = null;
      let audioContext;
      let cleanupRequestStatus = null;
      let hardStop;
      let heartbeatTimer;
      let hardStopFired = false;
      let heartbeatFailed = false;
      let disconnectedEarly = false;
      let workerLeft = false;
      let intentionalDisconnect = false;
      let roomConnectedAtMs = null;
      let roomDisconnectedAtMs = null;
      const heartbeatTimesMs = [];

      try {
        room.on(RoomEvent.Disconnected, () => {
          if (!intentionalDisconnect) disconnectedEarly = true;
        });
        room.on(RoomEvent.ParticipantDisconnected, (peer) => {
          if (peer.identity === ticket.agentIdentity) workerLeft = true;
        });
        room.on(RoomEvent.DataReceived, (payload, participant, _kind, topic) => {
          if (
            participant?.identity !== ticket.agentIdentity ||
            topic !== 'voxraft.transcript.v1' ||
            payload.byteLength > 8192
          ) {
            return;
          }
          try {
            const value = JSON.parse(new TextDecoder().decode(payload));
            if (value.version === 1 && value.sessionId === ticket.sessionId && value.projectId === projectId) {
              events.push({ atMs: performance.now(), ...value });
            }
          } catch {}
        });

        await room.connect(ticket.url, ticket.token, { autoSubscribe: false });
        roomConnectedAtMs = performance.now();
        hardStop = setTimeout(() => {
          hardStopFired = true;
          void room.disconnect();
        }, roomCapMs);
        if (room.name !== ticket.room || room.localParticipant.identity !== ticket.identity) {
          throw new Error('room_binding');
        }

        const heartbeat = async () => {
          try {
            const status = await fetch(`/api/voice/sessions/${ticket.sessionId}`);
            if (!status.ok || (await status.json()).status !== 'active') heartbeatFailed = true;
            else heartbeatTimesMs.push(performance.now());
          } catch {
            heartbeatFailed = true;
          }
        };
        await heartbeat();
        if (heartbeatFailed) throw new Error('session_heartbeat_failed');
        heartbeatTimer = setInterval(() => {
          void heartbeat();
        }, 10000);

        const readyDeadline = performance.now() + 25000;
        while (performance.now() < readyDeadline) {
          if (heartbeatFailed || disconnectedEarly) throw new Error('session_lost_before_worker_ready');
          const peer = room.remoteParticipants.get(ticket.agentIdentity);
          if (peer?.attributes['voxraft.ready'] === ticket.sessionId) break;
          await new Promise((resolve) => setTimeout(resolve, 100));
        }
        if (room.remoteParticipants.get(ticket.agentIdentity)?.attributes['voxraft.ready'] !== ticket.sessionId) {
          throw new Error('worker_readiness_timeout');
        }

        const bytes = Uint8Array.from(atob(audio), (c) => c.charCodeAt(0));
        audioContext = new AudioContext();
        const decoded = await audioContext.decodeAudioData(bytes.buffer);
        const source = audioContext.createBufferSource();
        source.buffer = decoded;
        const destination = audioContext.createMediaStreamDestination();
        source.connect(destination);
        await room.localParticipant.publishTrack(destination.stream.getAudioTracks()[0], {
          source: Track.Source.Microphone,
        });
        await audioContext.resume();

        playbackStartMs = performance.now();
        source.start();
        await new Promise((resolve, reject) => {
          const watchdog = setInterval(() => {
            if (heartbeatFailed || disconnectedEarly || workerLeft || hardStopFired) {
              clearInterval(watchdog);
              reject(new Error(hardStopFired ? 'room_cap_exceeded' : 'session_lost_during_playback'));
              try {
                source.stop();
              } catch {}
            }
          }, 100);
          source.onended = () => {
            clearInterval(watchdog);
            resolve();
          };
        });

        const tailStart = performance.now();
        const tailDeadline = tailStart + 5000;
        while (performance.now() < tailDeadline) {
          if (heartbeatFailed || disconnectedEarly || workerLeft) {
            throw new Error('session_lost_during_tail');
          }
          const elapsed = performance.now() - tailStart;
          const turnCount = events.filter((item) => item.kind === 'turn').length;
          if (turnCount >= expectedTurns && elapsed >= 1500) break;
          await new Promise((resolve) => setTimeout(resolve, 100));
        }

        if (hardStopFired) throw new Error('room_cap_exceeded');
        if (heartbeatFailed || disconnectedEarly || workerLeft) throw new Error('session_lost_during_playback');

        return {
          status: 'complete',
          sessionId: ticket.sessionId,
          projectId,
          playbackStartMs,
          roomConnectedAtMs,
          events,
          decodedAudioSeconds: decoded.duration,
          playbackCompleted: true,
          connectedThroughPlayback: true,
          heartbeatTimesMs,
        };
      } finally {
        clearTimeout(hardStop);
        clearInterval(heartbeatTimer);
        intentionalDisconnect = true;
        await room.disconnect().catch(() => {});
        roomDisconnectedAtMs = performance.now();
        if (audioContext) await audioContext.close().catch(() => {});
        try {
          const ended = await fetch(`/api/voice/sessions/${ticket.sessionId}`, { method: 'DELETE' });
          cleanupRequestStatus = ended.status;
        } catch {}
        window.__m32Cleanup = { roomDisconnectedAtMs, cleanupRequestStatus };
      }
    },
    { audio, asset: sdkAsset, projectId, expectedTurns, roomCapMs }
  );

  const cleanup = await page.evaluate(() => window.__m32Cleanup || {});
  process.stdout.write(JSON.stringify({ ...result, ...cleanup }) + '\n');
} catch (error) {
  process.stdout.write(
    JSON.stringify({ status: 'failed', error: String(error?.message || error).split('\n')[0] }) + '\n'
  );
  process.exitCode = 1;
} finally {
  await context.close().catch(() => {});
  await browser.close().catch(() => {});
}
