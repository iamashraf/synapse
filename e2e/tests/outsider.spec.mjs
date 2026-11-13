// What someone outside a call can do with a call page. They can open the page and get a token for their own call; they
// cannot get a token for another room. This call only hears the greeting. No speech, so no Claude request.
import { test, expect } from '@playwright/test';
import { rmSync, writeFileSync } from 'node:fs';
import { OUT, openCall, state, tryJoin } from '../lib/caller.mjs';
import { audit } from '../lib/stack.mjs';
import { callLimits, endUnended, serviceLogs } from '../lib/flow.mjs';

test('a token edited to name another call\'s room is refused; a leaked caller token is the caller (recorded as a known limit)', async ({}, testInfo) => {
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

    await test.step('a leaked caller token: a known limit, and what the system does to limit it', async () => {
      // KNOWN LIMIT: a LiveKit token is the caller's identity. Whoever holds a leaked one joins as caller-<id>, LiveKit removes the earlier
      // holder (DUPLICATE_IDENTITY) and the thief can speak to the agent as the caller and hear it. The thief does not get: data
      // publishing (so no typed text), the keypad token (so no verify, no end), or the worker token. What stops a thief doing damage is
      // the policy in call-state, which needs the keypad factors out of band, not the token. Recorded, not asserted as a success.
      const claims = JSON.parse(Buffer.from(a.call.token.split('.')[1], 'base64url').toString()).video;
      const out = await tryJoin(a.call.token, a.call.livekit.ws_url, 4000);
      const s = await state(a.page), connected = await a.page.evaluate(() => document.getElementById('s-connected').classList.contains('on'));
      const id = a.call.call_id, base = `http://127.0.0.1:8800/calls/${id}`;
      // with the LiveKit token in the keypad token's place, and with none: both refused, nothing recorded as allowed
      const post = (path, headers, body) => fetch(`${base}/${path}`, { method: 'POST', headers: { origin, 'content-type': 'application/json', ...headers }, body, signal: AbortSignal.timeout(10000) }).then((r) => r.status);
      const noData = JSON.stringify({ customer_id: 'C1001', pin: '0000', card_last4: '0000' });
      const statuses = { verifyWithLivekitToken: await post('verify', { 'X-Keypad-Token': a.call.token }, noData), verifyWithNoToken: await post('verify', {}, noData),
        endWithLivekitToken: await post('end', { 'X-Keypad-Token': a.call.token }), endWithNoToken: await post('end', {}) };
      // the first page's displacement is the server's own line
      const displaced = serviceLogs('livekit').split('\n').filter((l) => l.includes(a.call.room) && l.includes('DUPLICATE_IDENTITY'));
      writeFileSync(`${OUT}/outsider-displacement.log`, `${displaced.join('\n')}\n`);
      const what = `a leaked caller token joined as caller-<id> (joined ${out.joined}, saw ${JSON.stringify(out.others)}); the first page is still connected: ${connected}; `
        + `the token's grants: canPublishData ${claims.canPublishData}, sources ${JSON.stringify(claims.canPublishSources)}; keypad/end routes with it: ${JSON.stringify(statuses)}; `
        + `server lines saying the first holder was removed (outsider-displacement.log): ${displaced.length}`;
      console.log(`leaked token: ${what}; audit ${JSON.stringify(rowsA())}`);
      testInfo.annotations.push({ type: 'known-limit', description: `${what}. The thief can speak to the agent as the caller; it cannot publish data, verify or end the call.` });
      expect(claims.canPublishData, 'the caller token has no data publishing').toBe(false);
      expect(Object.values(statuses), 'the keypad routes refuse a LiveKit token and no token').toEqual([403, 403, 403, 403]);
      expect(audit(id).filter((x) => !['caller_joined', 'closed'].includes(x.action) && x.outcome === 'allowed'), 'nothing the thief did was allowed').toEqual([]);
      expect(displaced.length, 'LiveKit logged the removal of the first holder: displacement is evidence').toBeGreaterThan(0);
      expect(s.error).toBeNull();
    });
  } finally {
    await a.context.close();
    await endUnended(calls);
    rmSync(a.profile, { recursive: true, force: true });
  }
});
