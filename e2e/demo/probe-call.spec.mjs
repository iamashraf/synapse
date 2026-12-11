// Probe: one live call to a number, caller lines from wav files, then the call's Explain read through the API. Prints transcript and tool-run facts, never credentials.
// env: DEMO_CONFIRM=1, PROBE_WAVS (dir with rate.wav and hours.wav, or PROBE_LINES=comma list of names), DEMO_NUMBER, PROBE_USER
import { readFileSync } from 'node:fs';
import { test, expect, signIn, CALLER, CONSOLE } from './lib.mjs';
import { MIXER_INIT, say as mixSay, waitAgentTurn } from './audio-mixer.mjs';
import { getJson, liveIds, newLiveCall } from './sv-lib.mjs';

const NUMBER = process.env.DEMO_NUMBER ?? '+15550100193';
const USER = process.env.PROBE_USER ?? 'demo-admin-sup';
const WAVS = process.env.PROBE_WAVS;
const LINES = (process.env.PROBE_LINES ?? 'rate,hours').split(',');

test('probe call', async ({ kase }) => {
  test.setTimeout(10 * 60 * 1000);
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('set DEMO_CONFIRM=1: this places a live call and spends model calls');
  const staff = await kase.open('probe-staff');
  await signIn(staff.context, USER);
  expect(await liveIds(staff.context, CONSOLE), 'no live call on the stack').toEqual([]);
  const cust = await kase.open('probe-caller', { initScript: MIXER_INIT });
  const c = cust.page;
  c.setDefaultTimeout(30000);
  await c.goto(CALLER);
  const panel = c.getByRole('region', { name: 'Call us' });
  const before = await liveIds(staff.context, CONSOLE);
  await panel.getByRole('textbox', { name: 'Dial a number (optional)' }).pressSequentially(NUMBER, { delay: 30 });
  const placed = Date.now();
  await panel.getByRole('button', { name: 'Call us', exact: true }).click();
  await expect(panel.getByText('On a call').first()).toBeVisible({ timeout: 60000 });
  const callId = await newLiveCall(staff.context, CONSOLE, before);
  await waitAgentTurn(c, placed, { quietMs: 1500, timeout: 30000 }).catch(() => {});
  for (const name of LINES) {
    const asked = await mixSay(c, `${WAVS}/${name}.wav`, name);
    await waitAgentTurn(c, asked.end, { quietMs: 1800 });
  }
  await panel.getByRole('button', { name: 'End call', exact: true }).click();
  await expect.poll(async () => (await getJson(staff.context, CONSOLE, `/api/calls/${callId}`)).state, { timeout: 60000 }).toBe('ended');
  await c.waitForTimeout(15000);
  const ex = await getJson(staff.context, CONSOLE, `/api/calls/${callId}/explain`);
  console.log('PROBE call', callId, 'engine', ex.engine, 'cost', ex.cost?.total_usd);
  for (const t of ex.turns ?? []) {
    console.log('PROBE turn', t.seq, JSON.stringify({ caller: t.caller_text ?? t.caller, reply: t.reply ?? t.agent_text, timing: t.timing, decisions: (t.decisions ?? []).map((d) => ({ a: d.action, o: d.outcome, d: d.detail ?? d.text })) }).slice(0, 1500));
  }
  console.log('PROBE keys', Object.keys(ex).join(','), 'turnkeys', Object.keys(ex.turns?.[0] ?? {}).join(','));
});
