// A caller who says nothing after the greeting is not dropped and not scored lost. The page is the real one (no ?test=1), so its
// microphone path is the person's: getUserMedia into the page's graph. The microphone in the first two tests is a stream that delivers
// no frames at all (a MediaStreamDestination with nothing connected, 0 packets/s on its own), the worst case of a quiet room.
// Then the same real page with Chrome's own fake capture device (a test tone), which proves the microphone is really connected into the
// graph, and a negative control without the page's silent source (on the test page, which has no microphone), which proves the
// packets/s measurement can fail.
import { test, expect } from '@playwright/test';
import { rmSync, writeFileSync } from 'node:fs';
import { setTimeout as sleep } from 'node:timers/promises';
import { OUT, openCall, state } from '../lib/caller.mjs';
import { audit, memoryRows, redact } from '../lib/stack.mjs';
import { creds, endUnended, keypadVerify, realAudioShortfalls } from '../lib/flow.mjs';

const SILENT_MIC = `navigator.mediaDevices.getUserMedia = async () => new AudioContext().createMediaStreamDestination().stream;`;
// the control: the page's own silent source (a zero-offset ConstantSource) does nothing. On the test page (no microphone at all) nothing then
// feeds the published track, the known-zero setup of the earlier 0 packets/s measurement
const NO_SILENT_SOURCE = `AudioContext.prototype.createConstantSource = function () { return { offset: {}, connect() {}, start() {}, stop() {} }; };`;
const GREETING = "Hello, you're through to Synapse Bank. How can I help today?";
const WINDOW_MS = 25000;
const rowsOf = (callId, action) => audit(callId).filter((r) => r.action === action);

// outbound audio of the caller's page: RTP packets and bytes sent, and the energy of the source track (Chrome's media-source stats)
const sent = (page) => page.evaluate(async () => {
  let packets = 0, bytes = 0, energy = 0;
  for (const pc of window.__pcs) (await pc.getStats()).forEach((r) => {
    if (r.type === 'outbound-rtp' && r.kind === 'audio') { packets += r.packetsSent; bytes += r.bytesSent; }
    if (r.type === 'media-source' && r.kind === 'audio') energy += r.totalAudioEnergy ?? 0;
  });
  return { packets, bytes, energy, at: Date.now() };
});
const rates = (a, b) => { const sec = (b.at - a.at) / 1000; return { packetsPerS: (b.packets - a.packets) / sec, bytesPerS: (b.bytes - a.bytes) / sec, energy: b.energy - a.energy, seconds: sec }; };

// Opens a real-page call, runs fn(call), and always closes the browser, saves the console, ends the call and removes the profile.
async function withRealCall(opts, fn) {
  const call = await openCall({ real: true, ...opts });
  try {
    try {
      await fn(call);
    } finally {
      await call.context.close().catch(() => {});
      writeFileSync(`${OUT}/console-silent-mic.log`, redact(call.consoleLines.join('\n'), 'no-pin', [call.call.keypad_token, call.call.token]) + '\n'); // no PIN is typed here
    }
  } finally {
    await endUnended([call.call]); // a failed test must not leave the call holding a line
    rmSync(call.profile, { recursive: true, force: true });
  }
}

test.describe.configure({ mode: 'serial' });

// hangUp: click Hang up; else close the tab (the caller just goes away), after a keypad verify, so the transcript is saved
for (const hangUp of [true, false]) {
  test(`silent real microphone for 25 s: the call stays up; ${hangUp ? 'Hang up ends it' : 'closing the tab closes it and a verified caller\'s transcript is saved once'}`, async () => {
    const c = creds('C1001'), started = Math.floor(Date.now() / 1000) * 1000;
    await withRealCall({ init: SILENT_MIC }, async ({ page, call, consoleLines }) => {
      await sleep(3000); // the track is published and the agent has joined
      const a = await sent(page);
      await sleep(WINDOW_MS - 3000);
      const r = rates(a, await sent(page));
      const s = await state(page);
      const firstJoin = s.seen.findIndex(([, x]) => x.length > 0);
      console.log(`silent mic: ${r.bytesPerS.toFixed(0)} bytes/s, source energy ${r.energy.toFixed(4)}, ${r.packetsPerS.toFixed(1)} packets/s over ${Math.round(r.seconds)} s; agent seen ${JSON.stringify(s.seen.map(([, x]) => x.length))}; `
        + `lines ${JSON.stringify(s.lines.map(([, , x]) => x))}`);
      expect(r.packetsPerS, 'the caller\'s outbound audio packets/s while silent').toBeGreaterThan(0);
      expect(consoleLines.filter((l) => /full reconnect/i.test(l)), 'the SDK did a full reconnect').toEqual([]);
      expect(firstJoin, 'the agent joined').toBeGreaterThanOrEqual(0);
      expect(s.seen.slice(firstJoin).every(([, x]) => x.length > 0), 'the agent was present for the whole window').toBe(true);
      expect(s.lines.some(([, w, x]) => w !== 'caller' && x === GREETING), 'the greeting appears').toBe(true);
      expect(s.error).toBeNull();
      if (hangUp) {
        await page.click('#hangup');
        await page.waitForFunction(() => !!window.__synapse.ended, null, { timeout: 10000 });
        // a /closed after /end writes nothing, so the slot is freed once
        await expect.poll(() => rowsOf(call.call_id, 'end').map((x) => x.outcome), { timeout: 15000 }).toEqual(['allowed']);
        await sleep(8000); // the worker's own closed report comes after it sees the caller leave
        expect(rowsOf(call.call_id, 'closed')).toEqual([]);
      } else {
        expect((await keypadVerify(page, c)).verified).toBe(true);
        await page.close({ runBeforeUnload: true }); // the tab goes; nothing hangs up
        await expect.poll(() => rowsOf(call.call_id, 'closed').map((x) => x.outcome), { timeout: 30000 }).toEqual(['allowed']);
        expect(rowsOf(call.call_id, 'end')).toEqual([]);
        // the worker saves once when the caller has gone: one transcript row for this customer since this call began, and still one later
        const transcripts = () => memoryRows().filter((x) => x.customer_id === c.id && x.kind === 'transcript' && Date.parse(x.ts) >= started);
        await expect.poll(() => transcripts().length, { timeout: 30000 }).toBeGreaterThanOrEqual(1);
        await sleep(10000);
        console.log(`tab closed by a verified caller: transcript rows saved for ${c.id} since the call began: ${transcripts().length}`);
        expect(transcripts().length, 'the transcript is saved exactly once').toBe(1);
        expect(transcripts()[0].text).toContain(GREETING);
      }
    });
  });
}

test('the real page with Chrome\'s fake capture device (a test tone): the caller\'s sent audio is real, not only the silent source', async () => {
  await withRealCall({}, async ({ page, consoleLines }) => {
    await sleep(3000);
    const a = await sent(page);
    await sleep(9000);
    const r = rates(a, await sent(page));
    const s = await state(page);
    console.log(`fake capture device: ${r.packetsPerS.toFixed(1)} packets/s, ${r.bytesPerS.toFixed(0)} bytes/s, source energy ${r.energy.toFixed(4)} over ${r.seconds.toFixed(1)} s; `
      + `the server named the caller an active speaker ${s.heard.length} times`);
    // Real audio is told from the silent keep-alive source by direct measurements of the sent track (thresholds and the measured values
    // are with REAL_AUDIO in lib/flow.mjs): packets/s in the speech range, bytes/s, and the media source's total audio energy, which the
    // page's silent source (offset 0) cannot add to. The active-speaker count above is information, not an assertion: LiveKit's detector
    // is a level-and-smoothing heuristic (1 to 3 hits in passing runs, 0 in one run that sent 49.5 packets/s). known-limit.
    test.info().annotations.push({ type: 'known-limit', description: `LiveKit active-speaker detection is a server heuristic that a short test tone does not reliably trip; seen ${s.heard.length} times, recorded not asserted` });
    expect(realAudioShortfalls(r), 'the published track carries real microphone audio, not only the silent source').toEqual([]);
    expect(consoleLines.filter((l) => /full reconnect/i.test(l))).toEqual([]);
    expect(s.error).toBeNull();
  });
});

test('negative control: without the page\'s silent source nothing feeds the track and 0 packets/s are sent, so the measurement can fail', async () => {
  await withRealCall({ real: false, init: NO_SILENT_SOURCE }, async ({ page }) => {
    await sleep(3000);
    const a = await sent(page);
    await sleep(6000);
    const r = rates(a, await sent(page));
    console.log(`control (no silent source, no microphone, the same sent() and rates() as the silent-microphone tests): ${r.packetsPerS.toFixed(1)} packets/s over ${r.seconds.toFixed(1)} s`);
    expect(r.packetsPerS, 'with nothing feeding the track, no audio packets are sent').toBe(0);
  });
});
