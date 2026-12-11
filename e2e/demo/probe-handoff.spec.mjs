// Probe: hours line hands off to a person. Caller dials, says hours.wav; a Desk seat (PROBE_AGENT, default demo-agent-1) is Ready, accepts the offer, speaks person.wav; then the Explain read.
// env: DEMO_CONFIRM=1, PROBE_WAVS (dir with hours.wav, person.wav), DEMO_NUMBER, PROBE_USER, PROBE_AGENT
import { test, expect, signIn, CALLER, CONSOLE } from './lib.mjs';
import { MIXER_INIT, say as mixSay, waitAgentTurn } from './audio-mixer.mjs';
import { getJson, liveIds, newLiveCall, setReady, leaveOffline } from './sv-lib.mjs';

const NUMBER = process.env.DEMO_NUMBER ?? '+15550100193';
const WAVS = process.env.PROBE_WAVS;

test('probe handoff', async ({ kase }) => {
  test.setTimeout(10 * 60 * 1000);
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('set DEMO_CONFIRM=1: this places a live call and spends model calls');
  const staff = await kase.open('probe-staff');
  await signIn(staff.context, process.env.PROBE_USER ?? 'demo-admin-sup');
  expect(await liveIds(staff.context, CONSOLE), 'no live call on the stack').toEqual([]);
  const seat = await kase.open('probe-person', { initScript: MIXER_INIT });
  await signIn(seat.context, process.env.PROBE_AGENT ?? 'agent');
  const d = seat.page; d.setDefaultTimeout(30000);
  await d.goto(`${CONSOLE}/desk`);
  await setReady(d);
  const cust = await kase.open('probe-caller', { initScript: MIXER_INIT });
  const c = cust.page; c.setDefaultTimeout(30000);
  await c.goto(CALLER);
  const panel = c.getByRole('region', { name: 'Call us' });
  const before = await liveIds(staff.context, CONSOLE);
  await panel.getByRole('textbox', { name: 'Dial a number (optional)' }).pressSequentially(NUMBER, { delay: 30 });
  const placed = Date.now();
  await panel.getByRole('button', { name: 'Call us', exact: true }).click();
  await expect(panel.getByText('On a call').first()).toBeVisible({ timeout: 60000 });
  const callId = await newLiveCall(staff.context, CONSOLE, before);
  await waitAgentTurn(c, placed, { quietMs: 1500, timeout: 30000 }).catch(() => {});
  const asked = await mixSay(c, `${WAVS}/hours.wav`, 'hours');
  await waitAgentTurn(c, asked.end, { quietMs: 1800, timeout: 60000 }).catch(() => {});
  const ask = await mixSay(c, `${WAVS}/person.wav`, 'person-request'); // the caller asks for a person
  const offer = d.getByRole('group', { name: /offer/i }).first();
  let offered = false;
  try { await expect(offer).toBeVisible({ timeout: 90000 }); offered = true; } catch (e) { console.log('PROBE no offer on desk:', String(e.message).split('\n')[0]); }
  console.log('PROBE call', callId, 'offer_seen', offered);
  if (offered) {
    await offer.getByRole('button', { name: 'Accept' }).click();
    await d.waitForTimeout(5000);
    await mixSay(d, `${WAVS}/rate.wav`, 'human-line');
    await d.waitForTimeout(3000);
    await kase.shot(d, 'desk-after-accept');
  } else await waitAgentTurn(c, asked.end, { quietMs: 1800, timeout: 30000 }).catch(() => {});
  const endBtn = panel.getByRole('button', { name: 'End call', exact: true });
  if (await endBtn.isVisible()) await endBtn.click();
  await expect.poll(async () => (await getJson(staff.context, CONSOLE, `/api/calls/${callId}`)).state, { timeout: 60000 }).toBe('ended');
  await leaveOffline(d).catch((e) => console.log('PROBE leaveOffline', e.message.split('\n')[0]));
  await c.waitForTimeout(15000);
  const ex = await getJson(staff.context, CONSOLE, `/api/calls/${callId}/explain`);
  for (const t of ex.turns ?? []) console.log('PROBE turn', t.seq, JSON.stringify({ d: t.decisions.map((x) => [x.action, x.outcome, x.reason, x.agent, x.queue, x.admitted_by, x.route_reason]), tools: t.timing?.tools, q: t.quality }));
  const call = await getJson(staff.context, CONSOLE, `/api/calls/${callId}`);
  console.log('PROBE transcript', JSON.stringify(call.transcript.map((x) => [x.who, x.text])), 'agent', call.agent, 'step', call.step);
  console.log('PROBE decisions', JSON.stringify(ex.decisions).slice(0, 1500));
});
