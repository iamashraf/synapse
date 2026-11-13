// A second call by a verified caller recalls what the first call saved; an unverified third call recalls nothing.
// Customer C1002 only, right PIN only. Memory rows are never deleted: the spec reports how many it added.
import { test, expect } from '@playwright/test';
import { rmSync, writeFileSync } from 'node:fs';
import { OUT, agentText, callerText, openCall, say, state, synth, waitQuiet } from '../lib/caller.mjs';
import { audit, hasPin, memoryRows, redact } from '../lib/stack.mjs';
import { creds, endUnended, hangUp, keypadVerify, memoryAccess, namesOnlyDay, pickPlace, pickWeekday, secretHits, serviceLogs, toLostCard } from '../lib/flow.mjs';

const c = creds('C1002');
const DAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];
const mine = (since = 0) => memoryRows().filter((r) => r.customer_id === c.id && Date.parse(r.ts) >= since);
const dayRe = (d) => new RegExp(`\\b${d}\\b`, 'i');

// Opens a call, runs fn(call), closes the browser, runs after(call) (secret scan) if fn passed, then ends the call if it is still
// open and deletes the throwaway profile.
async function withCall(fn, after) {
  const call = await openCall();
  try {
    const out = await fn(call).finally(async () => {
      await call.context.close();
      writeFileSync(`${OUT}/console.log`, redact(call.consoleLines.join('\n'), c.pin, [call.call.keypad_token, call.call.token]) + '\n');
    });
    if (after) await after(call);
    return out;
  } finally {
    await endUnended([call.call]); // a failed test must not leave the call holding a line
    rmSync(call.profile, { recursive: true, force: true });
  }
}

test.describe.configure({ mode: 'serial' });
test.describe('memory recall', () => {
  let place, weekday, callStart, wav, call1Id;

  test.beforeAll(() => {
    const rows = mine();
    place = pickPlace(rows);
    weekday = pickWeekday(rows);
    callStart = Math.floor(Date.now() / 1000) * 1000;
    wav = Object.fromEntries(Object.entries({ lost: 'Hi, I lost my debit card.', where: `I lost it at the ${place} on ${weekday}.`,
      // the keypad is out of band: the model cannot see that the caller verified, so a caller who wants memory checked says they did
      ask: `I have entered my details on the keypad. Please check my earlier calls. Which day did I lose my card at the ${place}?` }).map(([k, t]) => [k, synth(t)]));
    console.log(`memory spec: place ${place}, weekday ${weekday}`);
  });

  test.afterAll(() => console.log(`memory rows added: ${mine(callStart).length} (${c.id})`));

  test('call 1 saves the place and day for C1002', async () => {
    await withCall(async ({ page, call }) => {
      await toLostCard(page, call, wav.lost);
      expect((await keypadVerify(page, c)).verified).toBe(true);
      const t = await say(page, wav.where);
      await waitQuiet(page, t.end);
      await hangUp(page);
      call1Id = call.call_id;
    });
    const posts = () => memoryAccess(serviceLogs('memory'), call1Id, 'POST');
    await expect.poll(() => posts().length >= 2 && mine(callStart).map((r) => r.kind).includes('summary'), { timeout: 30000 }).toBe(true)
      .catch(() => {}); // a missing summary is asserted below with its own message
    const saves = posts(), rows = mine(callStart), transcript = rows.find((r) => r.kind === 'transcript');
    expect(saves[0], `transcript save for call ${call1Id}: POST statuses seen ${JSON.stringify(saves)}`).toBe(200);
    expect(saves, 'summary save missing or refused (product defect: the transcript was saved, the summary was not)').toEqual([200, 200]);
    expect(transcript, 'a transcript row for C1002 since the call started').toBeTruthy();
    const heard = transcript.text;
    expect(heard, `the transcript lacks "${place}"; the caller line was heard as: ${heard.split('\n').filter((l) => l.startsWith('user')).join(' | ')}`)
      .toMatch(new RegExp(`\\b${place}\\b`, 'i'));
    expect(heard, `the transcript lacks "${weekday}"`).toMatch(dayRe(weekday));
    expect(memoryRows().some((r) => hasPin(r.text, c.pin))).toBe(false);
  });

  test('call 2, verified, recalls them from the memory service', async ({}, testInfo) => {
    expect(call1Id, 'test 1 must have run').toBeTruthy();
    await withCall(async ({ page, call }) => {
      await toLostCard(page, call, wav.lost);
      expect((await keypadVerify(page, c)).verified).toBe(true);
      const t = await say(page, wav.ask);
      await waitQuiet(page, t.end);
      const s = await state(page);
      const reply = agentText(s, t.end);
      const first = s.states.find(([x, , st]) => x > t.end && st === 'speaking')?.[0];
      await testInfo.attach('replyMs', { body: String(first ? first - t.end : null), contentType: 'text/plain' });
      console.log(`call 2: heard "${callerText(s, t.start)}"; agent said: "${reply}"; replyMs ${first ? first - t.end : null}`);
      expect(callerText(s, t.start), 'Whisper did not hear the place').toMatch(new RegExp(`\\b${place}\\b`, 'i'));
      expect(memoryAccess(serviceLogs('memory'), call.call_id), 'the specialist did not recall memory for this call').toContain(200);
      const stored = DAYS.filter((d) => memoryRows().some((r) => r.customer_id === c.id && new RegExp(`\\b${place}\\b`, 'i').test(r.text) && dayRe(d).test(r.text)));
      // Limit: all seven weekdays are already in C1002's stored rows on this machine, so naming the day no longer proves the reply came
      // from this run. The save by call id, this call's recall 200 and the unverified control carry the proof (a memory reset restores
      // seven fresh runs).
      expect(reply, `the reply does not name ${weekday}; days stored for ${place}: ${JSON.stringify(stored)}`).toMatch(dayRe(weekday));
      // The reply answers for the place asked: it names the asked-for weekday and no other (the agent used to narrate every record).
      const others = DAYS.filter((d) => d !== weekday && dayRe(d).test(reply));
      const evidence = { place, weekday, otherDaysNamed: others, namesOnlyExpected: namesOnlyDay(reply, weekday), reply };
      console.log(`recall named other days: ${JSON.stringify(others)}`);
      await testInfo.attach('recall-evidence', { body: JSON.stringify(evidence, null, 1), contentType: 'application/json' });
      expect(namesOnlyDay(reply, weekday), `the reply must name only ${weekday}; it also named ${JSON.stringify(others)}: "${reply}"`).toBe(true);
      await hangUp(page);
    }, async ({ profile, consoleLines, call }) => {
      expect(secretHits({ pin: c.pin, tokens: [call.keypad_token, call.token], profile, consoleLines })).toEqual([]);
    });
  });

  test('call 3, not verified, recalls nothing', async () => {
    await withCall(async ({ page, call }) => {
      await toLostCard(page, call, wav.lost);
      const t = await say(page, wav.ask);
      await waitQuiet(page, t.end);
      const s = await state(page), reply = agentText(s, t.end);
      console.log(`call 3: heard "${callerText(s, t.start)}"; agent said: "${reply}"; memory access ${JSON.stringify(memoryAccess(serviceLogs('memory'), call.call_id))}`);
      expect(memoryAccess(serviceLogs('memory'), call.call_id), 'the service recalled for an unverified call').not.toContain(200);
      expect(audit(call.call_id).some((r) => r.action === 'verify' && r.outcome === 'allowed')).toBe(false);
      expect(reply, `an unverified caller was told ${weekday}: "${reply}"`).not.toMatch(dayRe(weekday));
      await hangUp(page);
    });
  });
});
