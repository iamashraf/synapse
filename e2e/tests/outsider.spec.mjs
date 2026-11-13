// What someone outside a call can do with a call page. They can open the page and get a token for their own call; they
// cannot get a token for another room. This call only hears the greeting. No speech, so no Claude request.
import { test, expect } from '@playwright/test';
import { rmSync } from 'node:fs';
import { openCall, state, tryJoin } from '../lib/caller.mjs';
import { audit } from '../lib/stack.mjs';
import { callLimits, endUnended } from '../lib/flow.mjs';

test('a token edited to name another call\'s room is refused; a leaked caller token is the caller (recorded)', async () => {
  const { origin } = callLimits();
  const a = await openCall(), calls = [a.call];
  try {
    await a.page.waitForFunction(() => document.getElementById('s-agent').classList.contains('on'), null, { timeout: 30000 });
    const rowsA = () => audit(a.call.call_id).map((r) => `${r.action} ${r.outcome}`);
    await expect.poll(rowsA, { timeout: 15000 }).toContain('caller_joined allowed'); // the worker reports it once the caller is in
    const before = rowsA();
    const r = await fetch('http://127.0.0.1:8800/calls', { method: 'POST', headers: { origin }, signal: AbortSignal.timeout(10000) });
    expect(r.status).toBe(200);
    const b = await r.json();
    calls.push(b);

    await test.step('a token for the outsider\'s own call, edited to name this call\'s room, is refused', async () => {
      const [h, p, sig] = b.token.split('.');
      const payload = JSON.parse(Buffer.from(p, 'base64url').toString());
      payload.video.room = a.call.room;
      const forged = [h, Buffer.from(JSON.stringify(payload)).toString('base64url'), sig].join('.');
      const out = await tryJoin(forged, a.call.livekit.ws_url);
      console.log(`forged token: ${JSON.stringify(out)}`);
      expect(out.joined, 'LiveKit let a token with a broken signature into the room').toBe(false);
      expect(rowsA()).toEqual(before);
    });

    await test.step('a leaked caller token is the caller: recorded, and nothing is asked of the bank', async () => {
      // a token is the caller's identity: whoever holds it joins as caller-<id>, and LiveKit removes the earlier holder
      const out = await tryJoin(a.call.token, a.call.livekit.ws_url, 4000);
      const s = await state(a.page), connected = await a.page.evaluate(() => document.getElementById('s-connected').classList.contains('on'));
      console.log(`leaked token: ${JSON.stringify(out)}; first page still connected: ${connected}; audit ${JSON.stringify(rowsA())}`);
      expect(out.joined).toBe(true);
      expect(audit(a.call.call_id).filter((x) => !['caller_joined', 'end', 'closed'].includes(x.action))).toEqual([]);
      expect(s.error).toBeNull();
    });
  } finally {
    await a.context.close();
    await endUnended(calls);
    rmSync(a.profile, { recursive: true, force: true });
  }
});
