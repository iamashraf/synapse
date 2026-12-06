// Demo dispute-goes-to-a-person: narrated, two seats in turn, ONE chat. Live only (it opens the caller page): DEMO_CONFIRM=1 is always required.
import { test, expect, signIn, CALLER, CONSOLE, FIXTURES, pickOption } from './lib.mjs';
import { narrator, loadLines, loadDurations, lineSeconds, writeCueLog } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { pause, demoTag, clearPointer, typeSlow, callerView } from './ui.mjs';
import { closeDesk, statusButton, setStatus, awaitOffer, offerField, endCallerChat, logWrite } from './desk-common.mjs';

const ID = 'dispute-goes-to-a-person';
const RING_S = Number(process.env.DEMO_RING_S ?? 20);
const LINE = 'Dispute a charge';
const ASK = 'I want to dispute a charge on my card.';
const WHY = { asked_for_person: 'The caller asked for a person.', complaint: 'The caller has a complaint.', cannot_help: 'The assistant could not help the caller.' };
const REPLY = 'Hello, I can help with the charge. Which payment is it?';

test(`${ID} a dispute goes to a person: the assistant hands the chat over, and the desk takes it`, async ({ kase }) => {
  test.setTimeout(12 * 60 * 1000);
  if (FIXTURES) throw new Error('refused: no fixture path (the spec opens the live caller page).');
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this starts a customer chat, spends model calls and takes a staff desk. Set DEMO_CONFIRM=1.');
  const lines = loadLines(ID);
  const dur = loadDurations(`${kase.dir}/narration`);
  const beat = (id) => lineSeconds(lines.find((l) => l.id === id), dur) + 1.5;
  const need = 3 + ['offer-why', 'offer-summary', 'accept'].reduce((t, id) => t + beat(id), 0);
  if (need > RING_S - 2) throw new Error(`the offer beats need ${need.toFixed(1)} s and the ring is ${RING_S} s: shorten the lines or raise the queue's ring time`);
  const log = { marker: 0, cues: [] };
  const opts = { dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 };

  const seat = await kase.open('agent');
  const desk = seat.page;
  const cust = await kase.open('customer');
  const c = cust.page;
  for (const pg of [desk, c]) pg.setDefaultTimeout(30000);
  const nc = narrator(kase, lines, { page: c, seat: 'customer', ...opts });
  const n = narrator(kase, lines, { page: desk, seat: 'agent', ...opts });
  const saveBtn = desk.getByRole('button', { name: 'Save wrap-up' });
  const wrapUp = desk.getByRole('combobox', { name: 'How did it end' });
  const handBack = desk.getByRole('button', { name: 'Hand back to AI', exact: true });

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
      await card(c, { title: 'A dispute goes to a person', subtitle: 'The assistant cannot open a dispute. A person takes it.', tag: 'Demo data' }, { n: nc, say: ['cold'] });
      await card(c, { title: 'Dispute goes to a person', subtitle: 'Synapse Bank, its customers and its staff are fictional.', tag: 'Demo data' }, { n: nc, say: ['title'] });
    });

    await test.step('1 ask about a charge (the customer)', async () => {
      await chapterCard(c, nc, { num: 1, title: 'Ask about a charge', subtitle: 'The customer\'s screen' }, { say: 'seat-customer' });
      const tab = c.getByRole('tab', { name: 'Chat with us' });
      if (await tab.count()) await tab.click();
      const radio = c.getByRole('radio', { name: new RegExp(`^${LINE}`) });
      await expect(radio, `the line "${LINE}" is offered`).toBeVisible({ timeout: 30000 });
      await nc.show('cust-line', radio.locator('xpath=ancestor::label[1]'), () => radio.check(), { actAt: 1800, hold: 1000, pad: 4 });
      await expect(radio).toBeChecked();
      await c.evaluate(() => { document.getElementById('root').style.zoom = ''; });
      await callerView(c);
      const box = c.locator('#msg');
      await nc.show('cust-ask', box, async () => { await box.click(); await typeSlow(c, ASK); }, { actAt: 1200, hold: 600 });
      await c.keyboard.press('Enter');
      await expect(c.locator('.msg.me .b').first()).toHaveText(ASK);
      logWrite(kase.dir, 'one customer chat on the Dispute a charge line');
      const queued = c.getByRole('status').filter({ hasText: 'Waiting for a person' });
      const w = await nc.say('cust-wait-ai', { wait: false });
      const offered = c.locator('.msg.bot').filter({ hasText: /would you like me to|connect you/i });
      await expect.poll(async () => (await queued.count()) + (await offered.count()), { message: 'the assistant hands over or offers to', timeout: 120000 }).toBeGreaterThan(0);
      if (!(await queued.count())) { await box.click(); await typeSlow(c, 'Yes, please.'); await c.keyboard.press('Enter'); }
      await expect(queued, 'the assistant hands the chat to a person').toBeVisible({ timeout: 120000 });
      await w.done();
      const said = c.locator('.msg.bot').filter({ hasText: 'get a member of our team' });
      await expect(said, 'the fixed queued line').toHaveCount(1, { timeout: 15000 });
      const bots = (await c.locator('.msg.bot .b').allInnerTexts()).join('\n');
      expect(bots, 'the assistant never says a dispute was opened').not.toMatch(/dispute (is|has been|was) (now )?(opened|raised|started)|opened (a|the|your) dispute/i);
      await nc.point('cust-queued-line', said.last(), { hold: 1500, pad: 4 });
      await expect(queued, 'the wait line is shown (call-state sends no queue place)').toContainText('A person will join this chat soon.');
      await nc.point('cust-queued', queued, { hold: 2000 });
    });

    await desk.evaluate(() => { document.body.style.paddingBottom = '64px'; });
    await desk.evaluate(() => { const sh = new CSSStyleSheet(); sh.replaceSync('.desk-offer .pill, .desk-active [role=status] { zoom: 1.25 }'); document.adoptedStyleSheets = [...document.adoptedStyleSheets, sh]; });
    await demoTag(desk);
    await n.marker();

    await test.step('2 take the chat (the desk)', async () => {
      await chapterCard(desk, n, { num: 2, title: 'A person takes it', subtitle: 'The staff member\'s screen' }, { say: 'seat-desk' });
      const away = desk.getByTestId('desk-away-reason');
      await expect(away).toHaveText('Away: Break');
      await n.point('away', away, { hold: 1200 });
      await n.show('ready', statusButton(desk, 'Ready'), () => statusButton(desk, 'Ready').click(), { actAt: 1600, hold: 600 });
      await expect(statusButton(desk, 'Ready')).toHaveAttribute('aria-pressed', 'true');
      logWrite(kase.dir, 'desk status set to Ready');
      const offer = await awaitOffer(desk);
      const why = await offerField(offer, 'Why');
      expect(Object.keys(WHY), 'the reason is one of the closed codes').toContain(why);
      expect(await offerField(offer, 'Trigger'), 'the assistant asked for a person').toBe('caller_request');
      expect(await offerField(offer, 'Summary'), 'the summary is the fixed sentence for that reason').toBe(WHY[why]);
      await expect(offer.getByText('not verified', { exact: true }), 'nobody verified on this line').toBeVisible();
      const row = (label) => offer.locator('dt', { hasText: new RegExp(`^${label}$`) }).locator('xpath=following-sibling::dd[1]');
      await n.point('offer-why', row('Why'), { hold: 1000, pad: 2 });
      await n.point('offer-summary', row('Summary'), { hold: 1000, pad: 2 });
      const yes = offer.getByRole('button', { name: 'Accept' });
      await n.show('accept', yes, async () => { await clearPointer(desk); await yes.click(); }, { actAt: 1300, hold: 800 });
      const active = desk.getByTestId('desk-active');
      await expect(active).toBeVisible({ timeout: 30000 });
      const transcript = active.getByRole('region', { name: 'Transcript' });
      await expect(transcript.getByText('Sensitive values are hidden', { exact: false })).toBeVisible();
      await expect(transcript, 'the desk sees the customer\'s question').toContainText('dispute a charge');
      await kase.shot(desk, '01-chat-active');
      await n.point('transcript', transcript, { hold: 2000 });
      await expect(c.locator('.sys').filter({ hasText: /has joined the chat$/ }), 'the customer was told a colleague joined').toHaveText('A colleague has joined the chat', { timeout: 60000 });
      const box = desk.getByRole('textbox', { name: 'Your reply to the caller' });
      const send = desk.getByRole('button', { name: 'Send', exact: true });
      await n.show('reply', box, async () => { await box.click(); await typeSlow(desk, REPLY); await pause(desk, 300); await send.click(); }, { actAt: 1000, hold: 800 });
      const sent = desk.locator('main').getByText('Sent.', { exact: true });
      await expect(sent).toBeVisible({ timeout: 15000 });
      await expect(c.locator('.msg.agent .b').last(), 'the customer got the reply').toHaveText(REPLY, { timeout: 30000 });
      await n.show('hand-back', handBack, async () => { await clearPointer(desk); await handBack.click(); }, { actAt: 2200, hold: 800 });
      await expect(saveBtn).toBeVisible({ timeout: 30000 });
      await n.show('wrapup', wrapUp, async () => { await pickOption(desk, wrapUp, 'resolved'); await pause(desk, 900); await clearPointer(desk); await saveBtn.click(); }, { actAt: 1500, hold: 800 });
      await expect(saveBtn).toHaveCount(0, { timeout: 30000 });
      await expect(statusButton(desk, 'Ready'), 'Ready again after the wrap-up').toHaveAttribute('aria-pressed', 'true');
      logWrite(kase.dir, 'the dispute chat taken, replied to, handed back and wrapped up as resolved');
      await expect(c.locator('.sys').filter({ hasText: 'The person has left.' }), 'the customer was told').toBeVisible({ timeout: 30000 });
    });

    await test.step('close', async () => {
      await card(desk, { title: 'Try it', subtitle: 'The line Dispute a charge, and Desk in the console (an agent login).', tag: 'Demo data' }, { n, say: ['next'], keep: true });
      await pause(desk, 800);
      await closeDesk(desk);
    });
  } finally {
    writeCueLog(kase.dir, log);
    await endCallerChat(c);
    await closeDesk(desk).catch((e) => console.log(`desk cleanup: ${e.message}`));
  }
});
