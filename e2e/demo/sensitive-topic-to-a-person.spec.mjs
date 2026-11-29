// Demo sensitive-topic-to-a-person: narrated, two seats in turn, ONE chat. Live only (it opens the caller page): DEMO_CONFIRM=1 is always required.
// Seat 1, the customer on "Branch hours and fees" (general_line: general_help answers from approved documents, untagged search):
// a bereavement question, an answer with Sources ending in REGULATED_OFFER, "Yes please.", the queued line and "Waiting for a person".
// Seat 2, the desk (demo-agent-1): open from the start and Away (so the chat queues), marker after seat 1. On camera: Ready, the offer
// with Why "bereavement" and Trigger "regulated_topic", Accept, the transcript, a reply, Hand back to AI, the wrap-up.
// The knowledge worker sends a KnowledgeAttachment, so call-state's person_note is skipped: the offer has an empty Summary and no
// verification pill. Not narrated as a sentence; asserted. Storyboard and owner steps: demos/sensitive-topic-to-a-person/README.md.
import { request } from '@playwright/test';
import { test, expect, signIn, CALLER, CONSOLE, FIXTURES, pickOption } from './lib.mjs';
import { narrator, loadLines, loadDurations, lineSeconds, writeCueLog } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { pause, demoTag, clearPointer, typeSlow } from './ui.mjs';
import { statusButton, setStatus, awaitOffer, offerField, endCallerChat, logWrite } from './desk-common.mjs';

const ID = 'sensitive-topic-to-a-person';
const RING_S = Number(process.env.DEMO_RING_S ?? 20);
const LINE = 'Branch hours and fees';
const ASK = 'My mum passed away last year. How do I claim the money in her old account?'; // "passed away": REGULATED_TOPICS bereavement
const YES = 'Yes please.'; // exactly in knowledge._YES once punctuation is dropped
const OFFER = 'Our team can help with this directly. Would you like me to pass your question to them?'; // lines.REGULATED_OFFER
const DOC = 'policy-account-closure-dormant'; // the document that answers it (knowledge/eval answers_heldout a226); refused answers offer no regulated hand-off
const REPLY = 'I am sorry for your loss. I can help you claim it. May I ask a few details?';

// what is missing for the take, as owner steps; [] when the document is approved for everyone (general_help searches every tag)
function missingDoc(documents) {
  const d = documents.find((x) => x.id === DOC);
  if (!d || d.status !== 'approved') return [`${DOC} is ${d ? d.status : 'not uploaded'}: upload knowledge/docs/${DOC}.md without its front matter and approve it`];
  if (d.audience !== 'public') return [`${DOC} is for verified callers only: it must be for Everyone`];
  return [];
}

test(`${ID} a sensitive topic goes to a person: the assistant offers a person, and the desk sees why`, async ({ kase }) => {
  test.setTimeout(12 * 60 * 1000);
  if (FIXTURES) throw new Error('refused: no fixture path (the spec opens the live caller page).');
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this starts a customer chat, spends model calls and takes a staff desk. Set DEMO_CONFIRM=1.');
  const lines = loadLines(ID);
  const dur = loadDurations(`${kase.dir}/narration`);
  const beat = (id) => lineSeconds(lines.find((l) => l.id === id), dur) + 1.5;
  const need = 3 + ['offer-why', 'offer-trigger', 'accept'].reduce((t, id) => t + beat(id), 0); // 3 s: the offer poll after Ready
  if (need > RING_S - 2) throw new Error(`the offer beats need ${need.toFixed(1)} s and the ring is ${RING_S} s: shorten the lines or raise the queue's ring time`);

  // off camera, before any page: the document the answer needs. An admin API session only; nothing written
  const adm = await request.newContext();
  try {
    await signIn({ request: adm }, 'admin');
    const r = await adm.get(`${CONSOLE}/api/documents`);
    expect(r.status(), 'the admin can list documents').toBe(200);
    const missing = missingDoc((await r.json()).documents);
    if (missing.length) throw new Error(`refused before the take: ${missing.join('; ')}. See README, Owner steps. Nothing was changed.`);
  } finally { await adm.dispose(); }

  const log = { marker: 0, cues: [] };
  const opts = { dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 };
  const seat = await kase.open('agent'); // seat 2, open from the start: Away off camera
  const desk = seat.page;
  const cust = await kase.open('customer'); // seat 1
  const c = cust.page;
  for (const pg of [desk, c]) pg.setDefaultTimeout(30000);
  const nc = narrator(kase, lines, { page: c, seat: 'customer', ...opts });
  const n = narrator(kase, lines, { page: desk, seat: 'agent', ...opts });
  const saveBtn = desk.getByRole('button', { name: 'Save wrap-up' });
  const wrapUp = desk.getByRole('combobox', { name: 'How did it end' });
  const handBack = desk.getByRole('button', { name: 'Hand back to AI', exact: true });
  const closeDesk = async () => {
    if (desk.isClosed() || !desk.url().includes('/desk')) return;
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
      await card(c, { title: 'A sensitive topic goes to a person', subtitle: 'A bereaved customer is offered a person, and the desk sees why.', tag: 'Demo data' }, { n: nc, say: ['cold'] });
      await card(c, { title: 'Sensitive topic to a person', subtitle: 'Synapse Bank, its customers and its staff are fictional.', tag: 'Demo data' }, { n: nc, say: ['title'] });
    });

    await test.step('1 a hard question (the customer)', async () => {
      await chapterCard(c, nc, { num: 1, title: 'A hard question', subtitle: 'The customer\'s screen' }, { say: 'seat-customer' });
      const tab = c.getByRole('tab', { name: 'Chat with us' });
      if (await tab.count()) await tab.click();
      const radio = c.getByRole('radio', { name: new RegExp(`^${LINE}`) });
      await expect(radio, `the line "${LINE}" is offered`).toBeVisible({ timeout: 30000 });
      await nc.show('cust-line', c.locator('label', { has: radio }), () => radio.check(), { actAt: 1800, hold: 1000, pad: 4 });
      await expect(radio).toBeChecked();
      const box = c.locator('#msg');
      await nc.show('cust-ask', box, async () => { await box.click(); await typeSlow(c, ASK); }, { actAt: 1200, hold: 600 });
      await c.keyboard.press('Enter');
      await expect(c.locator('.msg.me .b').first()).toHaveText(ASK);
      logWrite(kase.dir, 'one customer chat on the Branch hours and fees line');
      const offered = c.locator('.msg.bot').filter({ hasText: OFFER });
      const w = await nc.say('cust-wait-ai', { wait: false });
      await expect(offered, 'the answer ends with the offer of a person').toHaveCount(1, { timeout: 120000 });
      await expect(c.locator('.typing')).toHaveCount(0, { timeout: 60000 });
      await w.done();
      await expect(offered.getByRole('list', { name: 'Sources' }), 'the answer cites its document').toBeVisible(); // a refused answer has none and offers no regulated hand-off
      await kase.shot(c, '01-offer');
      await nc.point('cust-answer', offered, { hold: 1500, pad: 4 });
      await nc.point('cust-offer', offered, { hold: 1500, pad: 4 });
      await nc.show('cust-yes', box, async () => { await box.click(); await typeSlow(c, YES); }, { actAt: 1200, hold: 400 });
      await c.keyboard.press('Enter');
      const queued = c.getByRole('status').filter({ hasText: 'Waiting for a person' });
      await expect(queued, 'the yes queues the chat for a person').toBeVisible({ timeout: 60000 });
      await expect(queued).toContainText('A person will join this chat soon.');
      await nc.point('cust-queued', queued, { hold: 2000 });
    });

    await desk.evaluate(() => { document.body.style.paddingBottom = '64px'; });
    await desk.evaluate(() => { const sh = new CSSStyleSheet(); sh.replaceSync('.desk-offer .pill, .desk-active [role=status] { zoom: 1.25 }'); document.adoptedStyleSheets = [...document.adoptedStyleSheets, sh]; });
    await demoTag(desk);
    await n.marker();

    await test.step('2 the desk sees why (the desk)', async () => {
      await chapterCard(desk, n, { num: 2, title: 'The desk sees why', subtitle: 'The staff member\'s screen' }, { say: 'seat-desk' });
      await n.show('ready', statusButton(desk, 'Ready'), () => statusButton(desk, 'Ready').click(), { actAt: 1600, hold: 600 });
      await expect(statusButton(desk, 'Ready')).toHaveAttribute('aria-pressed', 'true');
      logWrite(kase.dir, 'desk status set to Ready');
      const offer = await awaitOffer(desk);
      expect(await offerField(offer, 'Why'), 'the topic the caller\'s words touched').toBe('bereavement');
      expect(await offerField(offer, 'Trigger'), 'a regulated topic, not a plain request').toBe('regulated_topic');
      expect(await offerField(offer, 'Summary'), 'no person_note: the knowledge attachment carries no summary').toBe(''); // asserted, not narrated
      const row = (label) => offer.locator('dt', { hasText: new RegExp(`^${label}$`) }).locator('xpath=following-sibling::dd[1]');
      await n.point('offer-why', row('Why'), { hold: 1000, pad: 2 });
      await n.point('offer-trigger', row('Trigger'), { hold: 1000, pad: 2 });
      const yes = offer.getByRole('button', { name: 'Accept' });
      await n.show('accept', yes, async () => { await clearPointer(desk); await yes.click(); }, { actAt: 1300, hold: 800 });
      const active = desk.getByTestId('desk-active');
      await expect(active).toBeVisible({ timeout: 30000 });
      const transcript = active.getByRole('region', { name: 'Transcript' });
      await expect(transcript.getByText('Sensitive values are hidden', { exact: false })).toBeVisible();
      await expect(transcript, 'the desk sees the question').toContainText('passed away');
      await kase.shot(desk, '02-chat-active');
      await n.point('transcript', transcript, { hold: 2000 });
      const box = desk.getByRole('textbox', { name: 'Your reply to the caller' });
      const send = desk.getByRole('button', { name: 'Send', exact: true });
      await n.show('reply', box, async () => { await box.click(); await typeSlow(desk, REPLY); await pause(desk, 300); await send.click(); }, { actAt: 1000, hold: 800 });
      await expect(desk.locator('main').getByText('Sent.', { exact: true })).toBeVisible({ timeout: 15000 });
      await expect(c.locator('.msg.agent .b').last(), 'the customer got the reply').toHaveText(REPLY, { timeout: 30000 }); // asserted, not narrated
      await n.show('hand-back', handBack, async () => { await clearPointer(desk); await handBack.click(); }, { actAt: 2200, hold: 800 });
      await expect(saveBtn).toBeVisible({ timeout: 30000 });
      await n.show('wrapup', wrapUp, async () => { await pickOption(desk, wrapUp, 'resolved'); await pause(desk, 900); await clearPointer(desk); await saveBtn.click(); }, { actAt: 1500, hold: 800 });
      await expect(saveBtn).toHaveCount(0, { timeout: 30000 });
      logWrite(kase.dir, 'the chat taken, replied to, handed back and wrapped up as resolved');
    });

    await test.step('close', async () => {
      await card(desk, { title: 'Try it', subtitle: 'Ask about a bereavement on Branch hours and fees, then say yes to a person.', tag: 'Demo data' }, { n, say: ['next'], keep: true });
      await pause(desk, 800);
      await closeDesk();
    });
  } finally {
    writeCueLog(kase.dir, log);
    await endCallerChat(c);
    await closeDesk().catch((e) => console.log(`desk cleanup: ${e.message}`));
  }
});
