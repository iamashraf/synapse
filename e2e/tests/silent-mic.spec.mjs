// A caller who says nothing after the greeting is not dropped and not scored lost. The page is the real one (no ?test=1), so its
// microphone path is the person's: getUserMedia into the page's graph. The microphone here is a stream that delivers no frames at
// all (a MediaStreamDestination with nothing connected, 0 packets/s on its own), the worst case of a quiet room.
import { test, expect } from '@playwright/test';
import { rmSync, writeFileSync } from 'node:fs';
import { setTimeout as sleep } from 'node:timers/promises';
import { OUT, openCall, state } from '../lib/caller.mjs';
import { audit, redact } from '../lib/stack.mjs';
import { endUnended } from '../lib/flow.mjs';

const SILENT_MIC = `navigator.mediaDevices.getUserMedia = async () => new AudioContext().createMediaStreamDestination().stream;`;
const GREETING = "Hello, you're through to Synapse Bank. How can I help today?";
const WINDOW_MS = 25000;
const rowsOf = (callId, action) => audit(callId).filter((r) => r.action === action);

test.describe.configure({ mode: 'serial' });

// hangUp: click Hang up; else close the tab (the caller just goes away)
for (const hangUp of [true, false]) {
  test(`silent real microphone for 25 s: the call stays up; ${hangUp ? 'Hang up ends it' : 'closing the tab closes it'}`, async () => {
    const { context, page, call, consoleLines, profile } = await openCall({ real: true, init: SILENT_MIC });
    try {
      try {
        const sent = () => page.evaluate(async () => {
          let n = 0;
          for (const pc of window.__pcs) (await pc.getStats()).forEach((r) => { if (r.type === 'outbound-rtp' && r.kind === 'audio') n += r.packetsSent; });
          return n;
        });
        await sleep(3000); // the track is published and the agent has joined
        const p0 = await sent(), t0 = Date.now();
        await sleep(WINDOW_MS - 3000);
        const rate = ((await sent()) - p0) / ((Date.now() - t0) / 1000);
        const s = await state(page);
        const firstJoin = s.seen.findIndex(([, a]) => a.length > 0);
        console.log(`silent mic: ${rate.toFixed(1)} packets/s over ${Math.round((Date.now() - t0) / 1000)} s; agent seen ${JSON.stringify(s.seen.map(([, a]) => a.length))}; `
          + `lines ${JSON.stringify(s.lines.map(([, , x]) => x))}`);
        expect(rate, 'the caller\'s outbound audio packets/s while silent').toBeGreaterThan(0);
        expect(consoleLines.filter((l) => /full reconnect/i.test(l)), 'the SDK did a full reconnect').toEqual([]);
        expect(firstJoin, 'the agent joined').toBeGreaterThanOrEqual(0);
        expect(s.seen.slice(firstJoin).every(([, a]) => a.length > 0), 'the agent was present for the whole window').toBe(true);
        expect(s.lines.some(([, w, x]) => w !== 'caller' && x === GREETING), 'the greeting appears').toBe(true);
        expect(s.error).toBeNull();
        if (hangUp) {
          await page.click('#hangup');
          await page.waitForFunction(() => !!window.__synapse.ended, null, { timeout: 10000 });
          // a /closed after /end writes nothing, so the slot is freed once
          await expect.poll(() => rowsOf(call.call_id, 'end').map((r) => r.outcome), { timeout: 15000 }).toEqual(['allowed']);
          await sleep(8000); // the worker's own closed report comes after it sees the caller leave
          expect(rowsOf(call.call_id, 'closed')).toEqual([]);
        } else {
          await page.close({ runBeforeUnload: true }); // the tab goes; nothing hangs up
          await expect.poll(() => rowsOf(call.call_id, 'closed').map((r) => r.outcome), { timeout: 30000 }).toEqual(['allowed']);
          expect(rowsOf(call.call_id, 'end')).toEqual([]);
        }
      } finally {
        await context.close().catch(() => {});
        writeFileSync(`${OUT}/console-silent-mic.log`, redact(consoleLines.join('\n'), 'no-pin', [call.keypad_token, call.token]) + '\n'); // no PIN is typed here
      }
    } finally {
      await endUnended([call]); // a failed test must not leave the call holding a line
      rmSync(profile, { recursive: true, force: true });
    }
  });
}
