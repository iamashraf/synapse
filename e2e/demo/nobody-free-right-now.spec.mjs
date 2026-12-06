// Demo nobody-free-right-now: narrated, two seats in turn, ONE chat. Live only (it opens the caller page): DEMO_CONFIRM=1 is always required.
// Seat 1, the supervisor (demo-sup-1) on Queue and agents: nobody Ready, one agent on a break, then a customer's chat waits, Queued.
// Seat 2, the customer (page open from the start, marker after seat 1): the queued line and "Waiting for a person", a turn while waiting
// gets WAITING_NOTICE, the customer types "Carry on, please." (waiting.is_cancel), the wait ends and the assistant replies again.
// Off camera: demo-agent-1 is signed in and Away for the whole take. It must be: with every agent Offline, call-state says "nobody" at once
// (escalation/machine.py open_escalation R1): no queue, no notice, no carry on. Its page stays open so its heartbeat keeps it signed in.
// The alert's button "Keep chatting with the assistant" only hides the alert on the page (useCaller dismissQueue): it is never pressed here.
// The "Talk to a person" chip is pressed on the default line (Main line): the radio "Talk to a person" (person_line) has no other tools,
// so a dead end there ends the chat with NO_COLLEAGUE. Storyboard and owner steps: demos/nobody-free-right-now/README.md.
// Update: on the Main line the request now goes to general help and never queues, so the spec picks the person line. With demo-agent-1
// signed in there is no dead end, and the customer's cancel is not one (machine.py R11); the reply after it is unproven live.
import { test, expect, signIn, CALLER, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, writeCueLog } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { demoTag, typeSlow, callerView } from './ui.mjs';
import { statusButton, setStatus, endCallerChat, logWrite } from './desk-common.mjs';
import { getJson, liveIds, newLiveCall } from './sv-lib.mjs';

const ID = 'nobody-free-right-now';
const WHILE_WAITING = 'Is anyone there yet?'; // no cancel phrase: the gate drops it and says the notice once
const CARRY_ON = 'Carry on, please.'; // "please" is a filler word: the filtered text is exactly "carry on"
const NOTICE = 'Our team hasn\'t picked up yet, and I can\'t help while you wait.'; // lines.WAITING_NOTICE, first sentence

test(`${ID} nobody is free: the chat waits, the customer says carry on, and the assistant helps again`, async ({ kase }) => {
  test.setTimeout(12 * 60 * 1000);
  if (FIXTURES) throw new Error('refused: no fixture path (the spec opens the live caller page).');
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this starts a customer chat, spends model calls and signs in a staff desk. Set DEMO_CONFIRM=1.');
  const lines = loadLines(ID);
  const log = { marker: 0, cues: [] };
  const opts = { dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 };

  const staff = await kase.open('desk-pre'); // offscreen for the whole take: demo-agent-1 Away (its video is not used)
  const desk = staff.page;
  const sup = await kase.open('supervisor'); // seat 1
  const s = sup.page;
  const cust = await kase.open('customer'); // seat 2, open from the start
  const c = cust.page;
  for (const pg of [desk, s, c]) pg.setDefaultTimeout(30000);
  const ns = narrator(kase, lines, { page: s, seat: 'supervisor', ...opts }); // throws here, before any contact, if the clips are missing
  const nc = narrator(kase, lines, { page: c, seat: 'customer', ...opts });
  const api = (path) => getJson(sup.context, CONSOLE, path);
  let chatId = null;

  try {
    // preflight, off camera: nobody waiting, nobody Ready; then demo-agent-1 signed in and Away
    await signIn(sup.context, 'supervisor');
    const q0 = await api('/api/queue/overview');
    expect(q0.waiting, 'nobody waiting in the queue').toEqual([]);
    expect(q0.agents.filter((a) => a.presence !== 'offline'), 'no agent signed in (the one Not ready row on camera must be demo-agent-1)').toEqual([]);
    await signIn(staff.context, 'agent');
    await desk.goto(`${CONSOLE}/desk`);
    await expect(desk.getByRole('heading', { name: 'Agent desk' })).toBeVisible({ timeout: 30000 });
    await setStatus(desk, kase.dir, 'Away', 'Break');

    // the customer page, loaded once and chat only, like a-person-takes-over's on-camera page
    await c.goto(CALLER);
    const tab = c.getByRole('tab', { name: 'Chat with us' }); // tabs exist only on narrow viewports
    if (await tab.count()) await tab.click();
    await expect(c.getByRole('region', { name: 'Chat with us' })).toBeVisible();
    await c.getByRole('radio', { name: /^Talk to a person/ }).check(); // on the Main line the request went to general help and never queued
    await callerView(c); // the chat fills the frame

    await s.goto(`${CONSOLE}/queue`);
    await expect(s.getByRole('heading', { name: 'Queue and agents' })).toBeVisible();
    await s.evaluate(() => { document.body.style.paddingBottom = '64px'; });
    await demoTag(s);
    await ns.marker();

    await test.step('open', async () => {
      await card(s, { title: 'Nobody free right now', subtitle: 'The customer waits, then chooses to carry on with the assistant.', tag: 'Demo data' }, { n: ns, say: ['cold'] });
      await card(s, { title: 'Nobody free right now', subtitle: 'Synapse Bank, its customers and its staff are fictional.', tag: 'Demo data' }, { n: ns, say: ['title'] });
    });

    await test.step('1 nobody is Ready (the supervisor)', async () => {
      await chapterCard(s, ns, { num: 1, title: 'Nobody is Ready', subtitle: 'The supervisor\'s screen' }, { say: 'seat-supervisor' });
      const stat = (label) => s.getByTestId('queue-stat').filter({ hasText: label });
      const empty = s.locator('main').getByText('Nobody is waiting.', { exact: false });
      await expect(empty).toBeVisible();
      await ns.point('sup-empty', empty, { hold: 1200 });
      await expect(stat('Ready agents').locator('.stat-v'), 'Ready agents reads 0').toHaveText('0');
      await ns.point('sup-ready', stat('Ready agents'), { hold: 1200 });
      const onBreak = s.getByTestId('queue-agent-row').filter({ hasText: 'Not ready' });
      await expect(onBreak, 'the one agent signed in is Not ready').toHaveCount(1, { timeout: 30000 });
      await ns.point('sup-agent', onBreak, { hold: 1200, pad: 2 });
      // offscreen: the customer presses "Talk to a person" on the default line, under the next line
      const before = await liveIds(sup.context, CONSOLE);
      const asking = (async () => {
        await c.getByRole('group', { name: 'Common topics' }).getByRole('button', { name: 'Talk to a person' }).click();
        await expect(c.locator('.msg.me .b').first()).toHaveText('I want to talk to a person.');
        logWrite(kase.dir, 'one customer chat asked for a person');
      })();
      asking.catch(() => {}); // awaited below
      await ns.say('sup-asks');
      await asking;
      chatId = await newLiveCall(sup.context, CONSOLE, before);
      const row = s.locator(`[data-testid="queue-waiting-row"][data-call-id="${chatId}"]`);
      await expect(row, 'the chat is queued (an agent is signed in, nobody is Ready)').toBeVisible({ timeout: 120000 });
      await expect(row.getByText('Queued')).toBeVisible();
      await expect(row.getByText('Asked for a person')).toBeVisible();
      await kase.shot(s, '01-queue');
      await ns.point('sup-row', row, { hold: 2000, pad: 2 });
    });
    // seat 1 ends; its page stays open (no further narration on it)

    await demoTag(c);
    await nc.marker(); // late on purpose: the mux cuts this seat's video before its marker (as transfer-and-coach's seat 1)

    await test.step('2 carry on (the customer)', async () => {
      await chapterCard(c, nc, { num: 2, title: 'Carry on with the assistant', subtitle: 'The customer\'s screen' }, { say: 'seat-customer' });
      await nc.point('cust-asked', c.locator('.msg.me').first(), { hold: 1000, pad: 4 }); // "I want to talk to a person."
      const queuedLine = c.locator('.msg.bot').filter({ hasText: 'get a member of our team' }); // ESCALATION["queued"]
      await expect(queuedLine, 'the fixed queued line').toHaveCount(1, { timeout: 30000 });
      await nc.point('cust-queued-line', queuedLine, { hold: 1200, pad: 4 });
      const banner = c.getByRole('status').filter({ hasText: 'Waiting for a person' });
      await expect(banner).toContainText('A person will join this chat soon.');
      await nc.point('cust-banner', banner, { hold: 1500 });
      const box = c.locator('#msg');
      await nc.show('cust-ask-again', box, async () => { await box.click(); await typeSlow(c, WHILE_WAITING); }, { actAt: 1200, hold: 400 });
      await c.keyboard.press('Enter');
      const notice = c.locator('.msg.bot').filter({ hasText: NOTICE });
      await expect(notice, 'the waiting notice, said once').toHaveCount(1, { timeout: 60000 });
      await expect(notice).toContainText('You can keep holding, or say carry on');
      await kase.shot(c, '02-notice');
      await nc.point('cust-notice', notice, { hold: 1500, pad: 4 });
      await nc.point('cust-choice', notice, { hold: 1500, pad: 4 });
      const botsBefore = await c.locator('.msg.bot').count();
      await nc.show('cust-carry-on', box, async () => { await box.click(); await typeSlow(c, CARRY_ON); }, { actAt: 1200, hold: 400 });
      await c.keyboard.press('Enter');
      logWrite(kase.dir, 'the customer typed carry on: the escalation is cancelled');
      await expect(banner, 'the wait ends: the alert goes').toHaveCount(0, { timeout: 30000 });
      const fixed = /Thanks for waiting|get a member of our team|hasn't picked up yet/; // the reassure, queued and notice lines are not "the reply"
      await expect.poll(async () => (await c.locator('.msg.bot').count()) > botsBefore && (await c.locator('.typing').count()) === 0
        && !fixed.test(await c.locator('.msg.bot .b').last().innerText()),
        { message: 'the assistant replies after carry on', timeout: 120000, intervals: [500] }).toBe(true);
      await nc.point('cust-back', c.locator('.msg.bot').last(), { hold: 2000, pad: 4 });
      await expect.poll(async () => (await api('/api/queue/overview')).waiting.some((w) => w.callId === chatId || w.call_id === chatId),
        { message: 'the chat left the queue', timeout: 30000, intervals: [1000] }).toBe(false); // asserted, not narrated
    });

    await test.step('close', async () => {
      await card(c, { title: 'Try it', subtitle: 'Talk to a person on the help page, with nobody Ready. Then type carry on.', tag: 'Demo data' }, { n: nc, say: ['next'], keep: true });
    });
  } finally {
    writeCueLog(kase.dir, log);
    await endCallerChat(c);
    try {
      if (desk.url().includes('/desk')) {
        await statusButton(desk, 'Offline').evaluate((el) => el.click(), null, { timeout: 5000 });
        await expect(statusButton(desk, 'Offline')).toHaveAttribute('aria-pressed', 'true', { timeout: 15000 });
      }
    } catch (e) { console.log(`desk cleanup: ${e.message}`); }
  }
});
