// Demo after-hours: narrated, two seats in turn, two chats. BLOCKED on an owner step: queue hours have no console route, no CLI and no
// HTTP route (EscalationEngine.save_routing has no caller). The owner edits the `queues` rows in call-state's state DB first (README).
// Needed state: General closed until DEMO_GENERAL_OPENS (HH:MM, UTC, today) and open after it; Specialists closed all day ({}).
// Seat 1, the customer (default line): "Talk to a person" while General is closed: the fixed line outside_hours, no wait. Someone must be
// signed in (demo-agent-1, Away), or call-state says "nobody" first (escalation/machine.py open_escalation: R1 before R2).
// Off camera: the spec waits for DEMO_GENERAL_OPENS, then a second customer asks for a person and the chat queues on General.
// Seat 2, the desk (demo-agent-1): Ready, the offer, Accept, Transfer: Specialists shows "Closed now" and Transfer stays blocked,
// Keep the call, Hand back to AI, the wrap-up. Live only: DEMO_CONFIRM=1 is always required. Storyboard: demos/after-hours/README.md.
import { test, expect, signIn, CALLER, CONSOLE, FIXTURES, pickOption } from './lib.mjs';
import { narrator, loadLines, loadDurations, lineSeconds, writeCueLog } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { pause, demoTag, clearPointer } from './ui.mjs';
import { statusButton, setStatus, callerAsksForPerson, awaitOffer, endCallerChat, logWrite } from './desk-common.mjs';

const ID = 'after-hours';
const RING_S = Number(process.env.DEMO_RING_S ?? 20);
const CLOSED_LINE = 'Our team isn\'t available at the moment, so I\'ll keep helping you myself.'; // ESCALATION["outside_hours"]

// today's UTC time HH:MM as epoch ms; null if malformed
function opensAt(hhmm, now = new Date()) {
  const m = /^([01]\d|2[0-3]):([0-5]\d)$/.exec(hhmm ?? '');
  return m ? Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate(), Number(m[1]), Number(m[2])) : null;
}

test(`${ID} after hours: the closed line for the customer, and Closed now in the transfer dialog`, async ({ kase }) => {
  test.setTimeout(30 * 60 * 1000);
  if (FIXTURES) throw new Error('refused: no fixture path (the spec opens the live caller page).');
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this starts two customer chats, spends model calls and takes a staff desk. Set DEMO_CONFIRM=1.');
  const opens = opensAt(process.env.DEMO_GENERAL_OPENS);
  if (opens === null) throw new Error('refused: set DEMO_GENERAL_OPENS=HH:MM (UTC), the time the owner set General to open today (README, Owner steps).');
  const lead = opens - Date.now();
  if (lead < 4 * 60 * 1000 || lead > 25 * 60 * 1000) throw new Error(`refused: General opens in ${Math.round(lead / 60000)} min; it must be 4 to 25 min from now, so chapter 1 runs while it is closed`);
  const lines = loadLines(ID);
  const dur = loadDurations(`${kase.dir}/narration`);
  const beat = (id) => lineSeconds(lines.find((l) => l.id === id), dur) + 1.5;
  const need = 3 + ['offer', 'accept'].reduce((t, id) => t + beat(id), 0);
  if (need > RING_S - 2) throw new Error(`the offer beats need ${need.toFixed(1)} s and the ring is ${RING_S} s: shorten the lines or raise the queue's ring time`);
  const log = { marker: 0, cues: [] };
  const opts = { dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 };

  const seat = await kase.open('agent'); // seat 2, open from the start: Away off camera keeps someone signed in
  const desk = seat.page;
  const chat = (await kase.open('customer-2')).page; // offscreen: the chat the desk takes after General opens
  const cust = await kase.open('customer'); // seat 1
  const c = cust.page;
  for (const pg of [desk, chat, c]) pg.setDefaultTimeout(30000);
  const nc = narrator(kase, lines, { page: c, seat: 'customer', ...opts });
  const n = narrator(kase, lines, { page: desk, seat: 'agent', ...opts });
  const saveBtn = desk.getByRole('button', { name: 'Save wrap-up' });
  const wrapUp = desk.getByRole('combobox', { name: 'How did it end' });
  const handBack = desk.getByRole('button', { name: 'Hand back to AI', exact: true });
  const closeDesk = async () => {
    if (desk.isClosed() || !desk.url().includes('/desk')) return;
    await desk.getByRole('button', { name: 'Keep the call' }).evaluate((el) => el.click(), null, { timeout: 1000 }).catch(() => {});
    await handBack.evaluate((el) => el.click(), null, { timeout: 2000 }).catch(() => {});
    if (await saveBtn.waitFor({ state: 'visible', timeout: 3000 }).then(() => true, () => false)) {
      await pickOption(desk, wrapUp, 'resolved').catch(() => {});
      await saveBtn.evaluate((el) => el.click(), null, { timeout: 5000 }).catch(() => {});
      await expect(saveBtn).toHaveCount(0, { timeout: 15000 }).catch(() => {});
    }
    await statusButton(desk, 'Offline').evaluate((el) => el.click(), null, { timeout: 5000 });
    await expect(statusButton(desk, 'Offline')).toHaveAttribute('aria-pressed', 'true', { timeout: 15000 });
  };

  try {
    await signIn(seat.context, 'agent');
    await desk.goto(`${CONSOLE}/desk`);
    await expect(desk.getByRole('heading', { name: 'Agent desk' })).toBeVisible({ timeout: 30000 });
    await expect(desk.getByTestId('desk-offer'), 'no offer on the desk').toHaveCount(0, { timeout: 15000 });
    await setStatus(desk, kase.dir, 'Away', 'Break');

    await c.goto(CALLER);
    await c.evaluate(() => { document.getElementById('root').style.zoom = '0.75'; document.body.style.paddingBottom = '64px'; });
    await demoTag(c);
    await nc.marker();

    await test.step('open', async () => {
      await card(c, { title: 'After hours', subtitle: 'Outside queue hours, the customer is told the team is not available.', tag: 'Demo data' }, { n: nc, say: ['cold'] });
      await card(c, { title: 'After hours', subtitle: 'Synapse Bank, its customers and its staff are fictional.', tag: 'Demo data' }, { n: nc, say: ['title'] });
    });

    await test.step('1 the team is closed (the customer)', async () => {
      await chapterCard(c, nc, { num: 1, title: 'The team is closed', subtitle: 'The customer\'s screen, while the team\'s queue is closed' }, { say: 'seat-customer' });
      const tab = c.getByRole('tab', { name: 'Chat with us' });
      if (await tab.count()) await tab.click();
      if (Date.now() > opens - 60 * 1000) throw new Error('General opens within a minute: the closed line cannot be shown. Set a later DEMO_GENERAL_OPENS and retake.');
      const topic = c.getByRole('group', { name: 'Common topics' }).getByRole('button', { name: 'Talk to a person' });
      await nc.show('cust-topic', topic, async () => { await clearPointer(c); await topic.click(); }, { actAt: 2200 });
      await expect(c.locator('.msg.me .b').first()).toHaveText('I want to talk to a person.');
      logWrite(kase.dir, 'one customer chat asked for a person while General was closed');
      const closed = c.locator('.msg.bot').filter({ hasText: CLOSED_LINE });
      const w = await nc.say('cust-wait-ai', { wait: false });
      await expect(closed, 'the fixed outside-hours line').toHaveCount(1, { timeout: 120000 });
      await w.done();
      await expect(c.getByRole('status').filter({ hasText: 'Waiting for a person' }), 'no wait: nobody is coming').toHaveCount(0);
      await kase.shot(c, '01-closed');
      await nc.point('cust-closed', closed, { hold: 2000, pad: 4 });
      await nc.point('cust-no-wait', c.getByRole('region', { name: 'Chat with us' }), { hold: 1500 });
    });
    await endCallerChat(c); // seat 1 is over; its video ends after its last line

    // off camera: wait for General to open, then a second customer asks and queues (demo-agent-1 is still Away)
    const left = opens + 10 * 1000 - Date.now();
    if (left > 0) await pause(desk, left);
    await callerAsksForPerson(chat, kase.dir, CALLER);
    await expect(chat.getByRole('status').filter({ hasText: 'Waiting for a person' }), 'General is open now: the second chat queues').toBeVisible({ timeout: 120000 });

    await desk.evaluate(() => { document.body.style.paddingBottom = '64px'; });
    await desk.evaluate(() => { const sh = new CSSStyleSheet(); sh.replaceSync('.desk-offer .pill, .tq-opt .pill, .desk-active [role=status] { zoom: 1.25 }'); document.adoptedStyleSheets = [...document.adoptedStyleSheets, sh]; });
    await demoTag(desk);
    await n.marker();

    await test.step('2 Closed now (the desk)', async () => {
      await chapterCard(desk, n, { num: 2, title: 'Closed now', subtitle: 'The staff member\'s screen, later, with General open' }, { say: 'seat-desk' });
      await n.show('ready', statusButton(desk, 'Ready'), () => statusButton(desk, 'Ready').click(), { actAt: 1600, hold: 600 });
      await expect(statusButton(desk, 'Ready')).toHaveAttribute('aria-pressed', 'true');
      const offer = await awaitOffer(desk);
      await n.point('offer', offer, { hold: 800 });
      const yes = offer.getByRole('button', { name: 'Accept' });
      await n.show('accept', yes, async () => { await clearPointer(desk); await yes.click(); }, { actAt: 1300, hold: 800 });
      await expect(desk.getByTestId('desk-active')).toBeVisible({ timeout: 30000 });
      const transfer = desk.getByTestId('desk-transfer');
      await expect(transfer).not.toHaveAttribute('aria-disabled', 'true', { timeout: 15000 }); // a chat is movable at once
      await n.show('transfer', transfer, async () => { await clearPointer(desk); await transfer.click(); }, { actAt: 1400, hold: 800 });
      const dialog = desk.getByRole('dialog', { name: 'Transfer to another queue' });
      await expect(dialog).toBeVisible();
      const option = dialog.getByRole('radio', { name: /^Specialists\b/ });
      const pill = dialog.locator('label', { has: option }).getByText('Closed now', { exact: true });
      await expect(pill, 'Specialists is outside its hours').toBeVisible({ timeout: 15000 });
      await expect(option).toHaveAttribute('aria-disabled', 'true');
      await kase.shot(desk, '02-closed-now');
      await n.point('closed-now', dialog.locator('label', { has: option }), { hold: 1500, pad: 4 });
      const confirm = dialog.getByRole('button', { name: 'Transfer', exact: true });
      await expect(confirm, 'nothing to pick: Transfer is blocked').toHaveAttribute('aria-disabled', 'true');
      await n.point('blocked', confirm, { hold: 1200 });
      const keep = dialog.getByRole('button', { name: 'Keep the call' });
      await n.show('keep', keep, async () => { await clearPointer(desk); await keep.click(); }, { actAt: 1200, hold: 600 });
      await expect(dialog).toHaveCount(0);
      await n.show('hand-back', handBack, async () => { await clearPointer(desk); await handBack.click(); }, { actAt: 2200, hold: 800 });
      await expect(saveBtn).toBeVisible({ timeout: 30000 });
      await n.show('wrapup', wrapUp, async () => { await pickOption(desk, wrapUp, 'resolved'); await pause(desk, 900); await clearPointer(desk); await saveBtn.click(); }, { actAt: 1500, hold: 800 });
      await expect(saveBtn).toHaveCount(0, { timeout: 30000 });
      logWrite(kase.dir, 'the second chat taken, kept (Specialists closed), handed back and wrapped up as resolved');
    });

    await test.step('close', async () => {
      await card(desk, { title: 'Try it', subtitle: 'Needs an owner to set queue hours first: see the README.', tag: 'Demo data' }, { n, say: ['next'], keep: true });
      await pause(desk, 800);
      await closeDesk();
    });
  } finally {
    writeCueLog(kase.dir, log);
    await endCallerChat(c);
    await endCallerChat(chat);
    await closeDesk().catch((e) => console.log(`desk cleanup: ${e.message}`));
  }
});
