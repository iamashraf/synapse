// Demo decline-an-offer: narrated, two desk seats in turn, one customer chat (offscreen). Live only (it opens the caller page): DEMO_CONFIRM=1 is always required.
// Off camera: demo-agent-1 Away and demo-agent-2 Offline, so the chat queues; the customer presses "Talk to a person" and the chat is queued.
// Seat 1, demo-agent-1: Away, Ready, the chat offer (summary, "Offer ends in"), Decline, still Ready, "No one is waiting for you".
// Seat 2, demo-agent-2: Offline, Ready, the same chat offered (asserted by the queue API), no answer, the ring runs out (20 s),
//   the alert "You are Not ready" / "You missed an offer. ...", Away pressed (escalation/machine.py: Decline keeps Ready, RingExpired sets
//   not_ready "missed_offer"; both add the agent to declined_by, so neither is offered this chat again).
// Cleanup in `finally`: the chat is ended from the customer side, both desks are proven Offline. No wrap-up: nobody accepts.
// Desk selectors and helpers from a-person-takes-over and desk-common.mjs. Nobody is verified, so nothing private is typed or shown.
import { request } from '@playwright/test';
import { test, expect, signIn, CALLER, CONSOLE } from './lib.mjs';
import { narrator, loadLines, loadDurations, lineSeconds, writeCueLog } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { demoTag, clearPointer, pause } from './ui.mjs';
import { statusButton, setStatus, callerAsksForPerson, offerField, endCallerChat, logWrite } from './desk-common.mjs';
import { getJson, liveIds, newLiveCall } from './sv-lib.mjs';

const ID = 'decline-an-offer';
const RING_S = Number(process.env.DEMO_RING_S ?? 20); // general rings 20 s (escalation/store.py seed)
const MAX_WAIT_S = 180; // general: then the chat goes back to the AI, and seat 2 would get no offer
const SUMMARY = 'The caller asked for a person.'; // the fixed sentence (person_note in callstate)
const PARTNER = 'demo-agent-2';
const MISSED = 'You missed an offer. Set Ready to take calls again.'; // features/desk/messages.ts presence.serverMoved.missed_offer

test(`${ID} decline an offer: one agent declines, the next Ready agent is offered the chat and misses it, and goes Away`, async ({ kase }) => {
  test.setTimeout(10 * 60 * 1000);
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this starts a customer chat, spends model calls and takes two staff desks. Set DEMO_CONFIRM=1.');
  const lines = loadLines(ID);
  const dur = loadDurations(`${kase.dir}/narration`);
  const beat = (id) => lineSeconds(lines.find((l) => l.id === id), dur) + 1.5; // line + 1.1 s tail + 0.4 s fade
  // the ring may start at the Ready click (0.6 s into its beat): the rest of that beat, up to 3 s of offer poll, the offer beat, then Decline 1.2 s into its line
  const need = beat('ready') - 0.6 + 3 + beat('offer') + 1.2;
  if (need > RING_S - 2) throw new Error(`the offer beat and Decline need ${need.toFixed(1)} s and the ring is ${RING_S} s: shorten the lines`);
  const log = { marker: 0, cues: [] };
  const opts = { dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 }; // >= 1.0 s between lines; captions in the top band

  const api = await request.newContext(); // the supervisor's API, off camera: preflight and the queue
  const read = (path) => getJson({ request: api }, CONSOLE, path);
  const one = await kase.open('agent'); // seat 1: demo-agent-1
  const two = await kase.open('second'); // seat 2: demo-agent-2
  const cust = (await kase.open('customer')).page; // offscreen: the chat
  const d1 = one.page, d2 = two.page;
  for (const pg of [d1, d2, cust]) pg.setDefaultTimeout(30000); // no action may hang the take (a hang past the timeout skips `finally`)
  const n1 = narrator(kase, lines, { page: d1, seat: 'agent', ...opts }); // throws here, before any contact starts, if the clips are missing
  const n2 = narrator(kase, lines, { page: d2, seat: 'second', ...opts });
  const offerOn = (p) => p.getByRole('group', { name: 'Chat offer' });
  const offlineAtStart = async (p) => {
    await p.goto(`${CONSOLE}/desk`);
    await expect(p.getByRole('heading', { name: 'Agent desk' })).toBeVisible({ timeout: 30000 });
    await expect(p.getByTestId('desk-offer'), 'no offer on the desk').toHaveCount(0, { timeout: 15000 });
    if (await statusButton(p, 'Offline').getAttribute('aria-pressed') !== 'true') await setStatus(p, kase.dir, 'Offline');
  };
  const leaveOffline = async (p) => { // DOM clicks: a kept card may cover the page; proven, so a refused toggle fails the take
    if (!p || p.isClosed() || !p.url().includes('/desk')) return;
    await statusButton(p, 'Offline').evaluate((el) => el.click(), null, { timeout: 5000 });
    await expect(statusButton(p, 'Offline')).toHaveAttribute('aria-pressed', 'true', { timeout: 15000 });
  };
  const look = async (p) => {
    await p.evaluate(() => { document.body.style.paddingBottom = '64px'; const sh = new CSSStyleSheet(); sh.replaceSync('.desk-offer .pill, .desk-offer .sm { zoom: 1.25 }'); document.adoptedStyleSheets = [...document.adoptedStyleSheets, sh]; });
    await demoTag(p);
  };
  let callId = '', queuedAt = 0;

  try {
    // preflight: an empty stack, so the one offer is this take's
    await signIn({ request: api }, 'supervisor');
    expect(await liveIds({ request: api }, CONSOLE), 'no live call on the stack').toEqual([]);
    const q0 = await read('/api/queue/overview');
    expect(q0.waiting, 'nobody waiting in the queue').toEqual([]);
    expect(q0.agents.filter((a) => a.presence === 'ready'), 'no agent Ready').toEqual([]);
    await signIn(one.context, 'agent');
    await offlineAtStart(d1);
    await setStatus(d1, kase.dir, 'Away', 'Break'); // signed in, not Ready: the chat queues (with every agent Offline it would be refused)
    await signIn(two.context, PARTNER);
    await offlineAtStart(d2);

    // off camera: the customer asks for a person; the chat queues
    const before = await liveIds({ request: api }, CONSOLE);
    await callerAsksForPerson(cust, kase.dir, CALLER, { line: 'person' });
    callId = await newLiveCall({ request: api }, CONSOLE, before);
    const queued = (timeout) => expect.poll(async () => (await read('/api/queue/overview')).waiting.map((w) => w.call_id), { message: 'the chat is queued', timeout, intervals: [1000] }).toEqual([callId]);
    await queued(45000).catch(async () => { // the assistant may only ask a question first: state the request once more (desk-common awaitOffer)
      await cust.locator('#msg').fill('Please connect me with a person.');
      await cust.keyboard.press('Enter');
      await queued(90000);
    });
    queuedAt = Date.now();
    logWrite(kase.dir, 'one customer chat asked for a person, queued');

    await look(d1);
    await d1.bringToFront();
    await n1.marker();
    await test.step('open', async () => {
      await card(d1, { title: 'Decline an offer', subtitle: 'Synapse Bank, its customers and its staff are fictional.', tag: 'Demo data' }, { n: n1, say: ['cold-1', 'title'] });
      expect(await d1.evaluate(() => getComputedStyle(document.getElementById('demo-caption')).fontSize), 'captions are 22 px').toBe('22px');
    });

    await test.step('1 decline', async () => {
      await chapterCard(d1, n1, { num: 1, title: 'Decline', subtitle: 'Agent one\'s desk. A customer is waiting for a person.' }, { say: 'seat-1' });
      await expect(statusButton(d1, 'Away')).toHaveAttribute('aria-pressed', 'true');
      await n1.point('away', statusButton(d1, 'Away'), { hold: 800 });
      await n1.show('ready', statusButton(d1, 'Ready'), () => statusButton(d1, 'Ready').click(), { actAt: 600, hold: 800 });
      await expect(statusButton(d1, 'Ready')).toHaveAttribute('aria-pressed', 'true');
      logWrite(kase.dir, 'agent one Ready');
      const offer = offerOn(d1);
      await expect(offer, 'the chat is offered to agent one').toBeVisible({ timeout: 15000 });
      expect(await offerField(offer, 'Summary'), 'the summary').toBe(SUMMARY);
      await expect(offer.getByText(/^Offer ends in /)).toBeVisible();
      await kase.shot(d1, '01-offer');
      await n1.point('offer', offer, { hold: 800 });
      const no = offer.getByRole('button', { name: 'Decline', exact: true });
      await n1.show('decline', no, async () => { await clearPointer(d1); await no.click(); }, { actAt: 1200, hold: 800 });
      await expect(d1.getByTestId('desk-offer'), 'the offer is gone').toHaveCount(0, { timeout: 15000 });
      await expect(statusButton(d1, 'Ready'), 'still Ready after Decline').toHaveAttribute('aria-pressed', 'true');
      const empty = d1.locator('main').getByText('No one is waiting for you');
      await expect(empty).toBeVisible({ timeout: 15000 });
      const q = await read('/api/queue/overview');
      expect(q.waiting.map((w) => w.call_id), 'the chat is back in the queue').toEqual([callId]);
      logWrite(kase.dir, 'agent one declined the offer');
      await kase.shot(d1, '02-declined');
      await n1.point('still-ready', empty, { hold: 1500 });
    });

    await test.step('2 the next agent', async () => {
      if ((Date.now() - queuedAt) / 1000 > MAX_WAIT_S - RING_S - 40) throw new Error('the chat has waited too long: it would go back to the AI before the ring ends. Shorten the lines');
      await look(d2);
      await d2.bringToFront();
      await n2.marker();
      await chapterCard(d2, n2, { num: 2, title: 'The next agent', subtitle: 'Agent two\'s desk' }, { say: 'seat-2' });
      await expect(d2.locator('main').getByText('You are offline')).toBeVisible();
      await n2.show('ready-2', statusButton(d2, 'Ready'), () => statusButton(d2, 'Ready').click(), { actAt: 1200, hold: 800 });
      await expect(statusButton(d2, 'Ready')).toHaveAttribute('aria-pressed', 'true');
      logWrite(kase.dir, 'agent two Ready');
      const offer = offerOn(d2);
      await expect(offer, 'the chat is offered to agent two').toBeVisible({ timeout: 15000 });
      expect(await offerField(offer, 'Summary'), 'the summary').toBe(SUMMARY);
      const q = await read('/api/queue/overview'); // off camera: it is the same chat, offered to agent two
      expect(q.waiting.map((w) => w.call_id), 'the same chat').toEqual([callId]);
      expect(q.waiting[0].offered_to, 'offered to agent two').toBeTruthy();
      await expect(offerOn(d1), 'agent one is not offered it again').toHaveCount(0);
      await kase.shot(d2, '03-offer-2');
      await n2.point('offer-2', offer, { hold: 800 });
      await n2.point('countdown', offer.getByText(/^Offer ends in /), { hold: 600, pad: 4 });
      await pause(d2, 3500); // the ring is long: say what is on screen while it runs
      await n2.say('ring-wait');
      await expect(d2.getByTestId('desk-offer'), 'the ring ran out').toHaveCount(0, { timeout: (RING_S + 15) * 1000 });
      await n2.say('ring-gone');
      const alert = d2.getByRole('alert').filter({ hasText: 'You are Not ready' });
      await expect(alert, 'the missed-offer notice').toContainText(MISSED, { timeout: (RING_S + 45) * 1000 }); // the ring, then the next presence beat (15 s)
      await expect(statusButton(d2, 'Away'), 'Away after the missed offer').toHaveAttribute('aria-pressed', 'true');
      await expect(d2.getByTestId('desk-offer'), 'the offer is gone').toHaveCount(0);
      logWrite(kase.dir, 'agent two missed the offer and was set Away');
      await kase.shot(d2, '04-missed');
      await n2.point('missed', alert, { hold: 1500, pad: 4 });
      await n2.point('away-2', statusButton(d2, 'Away'), { hold: 1200 });
      await card(d2, { title: 'Decline an offer', subtitle: 'A decline passes the chat on. A missed offer sets Away. Try it: GUIDE.md', tag: 'Demo data' }, { n: n2, say: ['limits'], keep: true });
      await pause(d2, 800);
    });
  } finally {
    writeCueLog(kase.dir, log);
    await endCallerChat(cust);
    try { await leaveOffline(d1); } finally { await leaveOffline(d2).catch((e) => console.log(`agent two cleanup: ${e.message}`)); } // each desk on its own
    await api.dispose();
  }
});
