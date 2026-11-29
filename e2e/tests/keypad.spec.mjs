// One call that only hears the greeting: the keypad refuses a wrong PIN, accepts the right one, hang-up ends the call,
// and no PIN or token leaks. Lockout after three wrong PINs is not tested here: it would lock C1001 for later specs.
import { test, expect } from '@playwright/test';
import { rmSync, writeFileSync } from 'node:fs';
import { OUT, openCall } from '../lib/caller.mjs';
import { audit, redact } from '../lib/stack.mjs';
import { creds, endUnended, hangUp, keypadVerify, secretHits } from '../lib/flow.mjs';

const c = creds('C1001');
const WRONG = c.pin === '0000' ? '1111' : '0000';
const rowsOf = (callId, action) => audit(callId).filter((r) => r.action === action);

test('keypad: wrong PIN refused, right PIN verified, hang-up ends the call, no secret leaks', async () => {
  const { context, page, call, consoleLines, profile } = await openCall();
  try {
    try {
      await test.step('1 call connected and the front-door agent joined (audit caller_joined)', async () => {
        await page.waitForFunction(() => document.getElementById('s-agent').classList.contains('on'), null, { timeout: 30000 });
        await expect.poll(() => rowsOf(call.call_id, 'caller_joined').map((r) => r.outcome), { timeout: 15000 }).toEqual(['allowed']);
      });

      await test.step('2 wrong PIN refused, inputs cleared', async () => {
        const r = await keypadVerify(page, { ...c, pin: WRONG });
        expect(r).toEqual({ verified: false, refused: true, cleared: true });
        const v = rowsOf(call.call_id, 'verify');
        expect(v.map((x) => `${x.outcome} ${x.reason}`)).toEqual(['refused bad credentials']);
        // nothing is allowed yet but the call being joined
        expect(audit(call.call_id).filter((x) => x.outcome === 'allowed').map((x) => x.action)).toEqual(['caller_joined']);
      });

      await test.step('3 right PIN verified', async () => {
        const r = await keypadVerify(page, c);
        expect(r).toEqual({ verified: true, refused: false, cleared: true });
        const v = rowsOf(call.call_id, 'verify');
        expect(v.at(-1)).toMatchObject({ outcome: 'allowed' });
        expect(v.at(-1).customer_id).toMatch(/^cus_[a-z]{30}$/); // the opaque ref, never the bank id
        expect(v.some((x) => x.reason === 'account locked')).toBe(false);
      });

      await test.step('4 a wrong PIN after verification is refused and reported as refused', async () => {
        const r = await keypadVerify(page, { ...c, pin: WRONG });
        expect(r).toEqual({ verified: false, refused: true, cleared: true });
        const v = rowsOf(call.call_id, 'verify');
        expect(v.map((x) => `${x.outcome} ${x.reason}`)).toEqual(['refused bad credentials', 'allowed ', 'refused bad credentials']);
        // the service keeps the call verified (a refusal never changes the call's state: the row still names the customer)
        // and counts the failure; the next right PIN resets the count, so this test leaves 1 failure behind
        expect(v.at(-1).customer_id).toBe(v.at(-2).customer_id); // the same customer's ref
        expect(v.some((x) => x.reason === 'account locked')).toBe(false);
      });

      await test.step('5 hang-up ends the call and later keypad attempts are refused', async () => {
        await hangUp(page);
        expect(rowsOf(call.call_id, 'end').map((x) => x.outcome)).toEqual(['allowed']);
        const before = rowsOf(call.call_id, 'verify').length;
        // hang-up disabled the keypad; enable it again so the service, not the page, is what refuses
        await page.evaluate(() => { document.getElementById('keypad').disabled = false; });
        const r = await keypadVerify(page, c);
        expect(r).toEqual({ verified: false, refused: true, cleared: true });
        expect(rowsOf(call.call_id, 'verify')).toHaveLength(before); // 409 "call ended", before any audit or failure count
      });
    } finally {
      await context.close();
      writeFileSync(`${OUT}/console.log`, redact(consoleLines.join('\n'), c.pin, [call.keypad_token, call.token]) + '\n');
    }

    await test.step('6 no PIN or token leaks (and no worker_token value)', async () => {
      const hits = secretHits({ pin: c.pin, tokens: [call.keypad_token, call.token], profile, consoleLines });
      expect(hits).toEqual([]);
    });
  } finally {
    await endUnended([call]); // a failed test must not leave the call holding a line
    rmSync(profile, { recursive: true, force: true });
  }
});
