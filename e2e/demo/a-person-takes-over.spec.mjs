// Demo a-person-takes-over: narrated, two seats in turn. Live only (it opens the caller page): DEMO_CONFIRM=1 is always required.
// Seat 1, the customer: "Talk to a person", "Waiting for a person", "A colleague has joined the chat", the person's reply, the hand-back line, End chat.
// demo-agent-1 takes that chat on an offscreen desk (its own context, closed before seat 2).
// Seat 2, the desk (demo-agent-1): Offline, Ready, a second customer's chat offer (summary, badge), Accept, reply, Send, Hand back to AI, wrap-up.
// The two seats show two contacts: the mux plays each seat once, in marker order. Storyboard and owner steps: demos/a-person-takes-over/README.md.
// Built from the old j3 spec (git show 85d2e387:e2e/demo/j3-person-takes-over.spec.mjs) and j4's live-proven chat selectors.
// Nobody is verified: the "Talk to a person" line has no bank tools, so nothing private is typed, shown or spoken.
import { test, expect, signIn, CALLER, CONSOLE, pickOption } from './lib.mjs';
import { narrator, loadLines, loadDurations, lineSeconds, writeCueLog } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { pause, demoTag, clearPointer, typeSlow } from './ui.mjs';
import { statusButton, setStatus, callerAsksForPerson, awaitOffer, offerField, endCallerChat, logWrite } from './desk-common.mjs';

const ID = 'a-person-takes-over';
const RING_S = Number(process.env.DEMO_RING_S ?? 20); // an offer not answered in time sets the agent Away (missed offer): the take is lost
const SUMMARY = 'The caller asked for a person.'; // the fixed sentence (person_note in callstate)
const REPLY = 'Hello, I am on the team. How can I help?';

test(`${ID} a person takes over: the customer's side, then the desk takes the next chat and hands it back`, async ({ kase }) => {
  test.setTimeout(12 * 60 * 1000);
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this starts two customer chats, spends model calls and takes a staff desk. Set DEMO_CONFIRM=1.');
  const lines = loadLines(ID);
  const dur = loadDurations(`${kase.dir}/narration`);
  // the offer is accepted inside its ring: its beats (line + 1.1 s tail + 0.4 s fade) plus a 'wait-more' line that may have started just before it came
  const beat = (id) => lineSeconds(lines.find((l) => l.id === id), dur) + 1.5;
  const need = ['wait-more', 'offer-why', 'offer-badge', 'accept'].reduce((t, id) => t + beat(id), 0);
  if (need > RING_S - 2) throw new Error(`the offer beats need ${need.toFixed(1)} s and the ring is ${RING_S} s: shorten the lines or raise the queue's ring time`);
  const log = { marker: 0, cues: [] };
  const opts = { dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 }; // >= 1.0 s between lines; captions in the top band

  const pre = await kase.open('desk-pre'); // offscreen: demo-agent-1 during seat 1 (its video is not used)
  const chat = (await kase.open('customer-2')).page; // offscreen: the chat the desk takes in seat 2
  const cust = await kase.open('customer'); // seat 1
  const c = cust.page;
  for (const pg of [pre.page, chat, c]) pg.setDefaultTimeout(30000); // no action may hang the take (a hang past the test's timeout skips `finally`)
  const nc = narrator(kase, lines, { page: c, seat: 'customer', ...opts }); // throws here, before any contact starts, if the clips are missing
  let desk, n, preDesk, seat;
  const saveBtn = (p) => p.getByRole('button', { name: 'Save wrap-up' });
  const wrapUp = (p) => p.getByRole('combobox', { name: 'How did it end' });
  const handBack = (p) => p.getByRole('button', { name: 'Hand back to AI', exact: true });
  const empty = (p) => p.locator('main').getByText('No one is waiting for you');
  // a desk hands back (if still on a chat), saves the wrap-up and goes Offline; proven Offline, so a refused toggle fails the take
  const closeDesk = async (p) => {
    if (!p || p.isClosed() || !p.url().includes('/desk')) return;
    await handBack(p).evaluate((el) => el.click(), null, { timeout: 2000 }).catch(() => {}); // DOM clicks: a kept card may cover the page
    if (await saveBtn(p).waitFor({ state: 'visible', timeout: 3000 }).then(() => true, () => false)) {
      await pickOption(p, wrapUp(p), 'resolved').catch(() => {});
      await saveBtn(p).evaluate((el) => el.click(), null, { timeout: 5000 }).catch(() => {});
      await expect(saveBtn(p)).toHaveCount(0, { timeout: 15000 }).catch(() => {});
    }
    await statusButton(p, 'Offline').evaluate((el) => el.click(), null, { timeout: 5000 });
    await expect(statusButton(p, 'Offline')).toHaveAttribute('aria-pressed', 'true', { timeout: 15000 });
  };
  const offlineAtStart = async (p) => {
    await expect(p.getByRole('heading', { name: 'Agent desk' })).toBeVisible({ timeout: 30000 });
    await expect(p.getByTestId('desk-offer'), 'no offer on the desk').toHaveCount(0, { timeout: 15000 });
    if (await statusButton(p, 'Offline').getAttribute('aria-pressed') !== 'true') await setStatus(p, kase.dir, 'Offline');
  };

  try {
    // off camera: demo-agent-1 signed in and Away, so the chat queues (with every agent Offline the assistant would say nobody is available)
    await signIn(pre.context, 'agent');
    preDesk = pre.page;
    await preDesk.goto(`${CONSOLE}/desk`);
    await offlineAtStart(preDesk);
    await setStatus(preDesk, kase.dir, 'Away', 'Break');

    await c.goto(CALLER);
    await c.evaluate(() => { document.getElementById('root').style.zoom = '0.75'; document.body.style.paddingBottom = '64px'; }); // the chat panel fits the frame
    await demoTag(c);
    await nc.marker();

    await test.step('open', async () => {
      await card(c, { title: 'A person takes over', subtitle: 'Synapse Bank, its customers and its staff are fictional.', tag: 'Demo data' }, { n: nc, say: ['title'] });
      expect(await c.evaluate(() => getComputedStyle(document.getElementById('demo-caption')).fontSize), 'captions are 22 px').toBe('22px');
    });

    await test.step('1 ask for a person (the customer)', async () => {
      await chapterCard(c, nc, { num: 1, title: 'Ask for a person', subtitle: 'The customer\'s screen' }, { say: 'seat-customer' });
      const tab = c.getByRole('tab', { name: 'Chat with us' }); // tabs exist only on narrow viewports
      if (await tab.count()) await tab.click();
      const topic = c.getByRole('group', { name: 'Common topics' }).getByRole('button', { name: 'Talk to a person' });
      await nc.show('cust-topic', topic, async () => { await clearPointer(c); await topic.click(); }, { actAt: 2200 });
      await expect(c.locator('.msg.me .b').first()).toHaveText('I want to talk to a person.');
      logWrite(kase.dir, 'one customer chat asked for a person (seat 1)');
      const queued = c.getByRole('status').filter({ hasText: 'Waiting for a person' });
      const w = await nc.say('cust-wait-ai', { wait: false });
      await expect(c.locator('.msg.bot').first(), 'the assistant answers first').toBeVisible({ timeout: 60000 });
      await expect(queued, 'the chat is queued (nobody Ready)').toBeVisible({ timeout: 120000 });
      await w.done();
      await expect(queued, 'the wait line is shown (callstate sends no queue place)').toContainText('A person will join this chat soon.');
      await nc.point('cust-queued', queued, { hold: 2000 });
      // offscreen: demo-agent-1 goes Ready and takes the chat
      const taking = (async () => {
        await setStatus(preDesk, kase.dir, 'Ready');
        const offer = preDesk.getByRole('group', { name: 'Chat offer' });
        await expect(offer, 'the chat is offered to the offscreen desk').toBeVisible({ timeout: 60000 });
        await offer.getByRole('button', { name: 'Accept' }).click();
        await expect(preDesk.getByTestId('desk-active')).toBeVisible({ timeout: 30000 });
        logWrite(kase.dir, 'seat 1 chat accepted on the offscreen desk');
      })();
      taking.catch(() => {}); // awaited below
      await nc.say('cust-wait-join');
      await taking;
      const joined = c.locator('.sys').filter({ hasText: /has joined the chat$/ });
      await expect(joined).toHaveText('A colleague has joined the chat', { timeout: 60000 });
      await nc.point('cust-joined', joined, { hold: 1500, pad: 2 });
      await preDesk.getByRole('textbox', { name: 'Your reply to the caller' }).fill(REPLY); // offscreen
      await preDesk.getByRole('button', { name: 'Send', exact: true }).click();
      const reply = c.locator('.msg.agent').last();
      await expect(reply.locator('.b')).toHaveText(REPLY, { timeout: 30000 });
      await expect(reply.locator('.who'), 'the reply is marked A person').toHaveText('A person');
      await nc.point('cust-reply', reply, { hold: 1500, pad: 4 });
      await handBack(preDesk).click(); // offscreen
      const left = c.locator('.sys').filter({ hasText: 'The person has left. The assistant is helping you again.' });
      await expect(left).toBeVisible({ timeout: 30000 });
      logWrite(kase.dir, 'seat 1 chat handed back to the AI');
      await nc.point('cust-left', left, { hold: 2000, pad: 2 });
      const end = c.getByRole('button', { name: 'End chat', exact: true });
      await nc.show('cust-end', end, async () => { await clearPointer(c); await end.click(); await c.getByRole('alert').getByRole('button', { name: 'End chat' }).click(); }, { actAt: 1100, hold: 1200 }); // inside the line: the mux ends this seat 0.9 s after it
    });
    // seat 1 ends: its contexts close now, so its video does not run on through the desk part
    await closeDesk(preDesk);
    logWrite(kase.dir, 'seat 1 desk wrapped up and Offline');
    await pre.context.close();
    await cust.context.close();

    // seat 2: the narrated desk, loaded once
    seat = await kase.open('agent');
    desk = seat.page;
    desk.setDefaultTimeout(30000);
    n = narrator(kase, lines, { page: desk, seat: 'agent', ...opts });
    await signIn(seat.context, 'agent');
    await desk.goto(`${CONSOLE}/desk`);
    await offlineAtStart(desk);
    await desk.evaluate(() => { document.body.style.paddingBottom = '64px'; });
    // the offer badges and the desk status notes ("Sent.") are 12 px: zoomed 1.25 by a constructed sheet (a <style> tag may be blocked by the CSP)
    await desk.evaluate(() => { const sh = new CSSStyleSheet(); sh.replaceSync('.desk-offer .pill, .desk-active [role=status] { zoom: 1.25 }'); document.adoptedStyleSheets = [...document.adoptedStyleSheets, sh]; });
    await demoTag(desk);
    await n.marker();

    await test.step('2 take the chat (the desk)', async () => {
      await chapterCard(desk, n, { num: 2, title: 'Take the chat', subtitle: 'The staff member\'s screen' }, { say: 'seat-desk' });
      await expect(desk.locator('main').getByText('You are offline')).toBeVisible();
      await n.show('ready', statusButton(desk, 'Ready'), () => statusButton(desk, 'Ready').click(), { actAt: 2400, hold: 1200 });
      await expect(statusButton(desk, 'Ready')).toHaveAttribute('aria-pressed', 'true');
      logWrite(kase.dir, 'desk status set to Ready');
      // offscreen: the second customer asks, under the wait line; a second line only if no offer is up 6 s after the first ends
      const w = await n.say('wait-offer', { wait: false });
      const asking = callerAsksForPerson(chat, kase.dir, CALLER);
      asking.catch(() => {}); // awaited below
      await w.done();
      const offerUp = () => desk.getByRole('group', { name: 'Chat offer' }).waitFor({ timeout: 6000 }).then(() => true, () => false);
      if (!(await offerUp())) await n.say('wait-more');
      await asking;
      const offer = await awaitOffer(desk, chat);
      expect(await offerField(offer, 'Summary'), 'the summary the narration names').toBe(SUMMARY);
      expect(await offerField(offer, 'Trigger'), 'the customer asked').toBe('caller_request');
      const summary = offer.locator('dt', { hasText: /^Summary$/ }).locator('xpath=following-sibling::dd[1]');
      await n.point('offer-why', summary, { hold: 1200, pad: 2 });
      const badge = offer.getByText('not verified', { exact: true });
      await expect(badge).toBeVisible();
      await n.point('offer-badge', badge, { hold: 1000 });
      const yes = offer.getByRole('button', { name: 'Accept' });
      await n.show('accept', yes, async () => { await clearPointer(desk); await yes.click(); }, { actAt: 1300, hold: 800 }); // released first: the card goes on the click
      const active = desk.getByTestId('desk-active');
      await expect(active).toBeVisible({ timeout: 30000 });
      const transcript = active.getByRole('region', { name: 'Transcript' });
      await expect(transcript.getByText('Sensitive values are hidden', { exact: false })).toBeVisible();
      await kase.shot(desk, '01-chat-active');
      await n.point('transcript', transcript, { hold: 2000 });
      const box = desk.getByRole('textbox', { name: 'Your reply to the caller' });
      const send = desk.getByRole('button', { name: 'Send', exact: true });
      await n.show('reply', box, async () => { await box.click(); await typeSlow(desk, REPLY); await pause(desk, 300); await send.click(); }, { actAt: 1000, hold: 800 });
      const sent = desk.locator('main').getByText('Sent.', { exact: true }); // stays until the next send
      await expect(sent).toBeVisible({ timeout: 15000 });
      await sent.evaluate((el) => el.scrollIntoView({ block: 'center' })); // j4: the chip sits under Send, at the bottom edge
      await n.point('sent', sent, { hold: 1500, pad: 4 });
      await expect(chat.locator('.msg.agent .b').last(), 'the customer got the reply, as a person').toHaveText(REPLY, { timeout: 30000 }); // after the beat: asserted, not narrated
      await n.show('hand-back', handBack(desk), async () => { await clearPointer(desk); await handBack(desk).click(); }, { actAt: 2600, hold: 800 });
      await expect(saveBtn(desk)).toBeVisible({ timeout: 30000 });
      await n.show('wrapup', wrapUp(desk), async () => { await pickOption(desk, wrapUp(desk), 'resolved'); await pause(desk, 900); await clearPointer(desk); await saveBtn(desk).click(); }, { actAt: 1500, hold: 800 });
      await expect(saveBtn(desk)).toHaveCount(0, { timeout: 30000 });
      await expect(statusButton(desk, 'Ready'), 'Ready again after the wrap-up').toHaveAttribute('aria-pressed', 'true');
      await expect(empty(desk)).toBeVisible({ timeout: 30000 });
      logWrite(kase.dir, 'one chat taken, replied to, handed back and wrapped up as resolved');
      await kase.shot(desk, '02-ready-again');
      await n.point('ready-again', empty(desk), { hold: 1500 });
      await expect(chat.locator('.sys').filter({ hasText: 'The person has left.' }), 'the second customer was told').toBeVisible({ timeout: 30000 }); // asserted, not narrated
    });

    await test.step('close', async () => {
      await card(desk, { title: 'Try it', subtitle: 'The help page, and Desk in the console (an agent login).', tag: 'Demo data' }, { n, say: ['next'], keep: true });
      await pause(desk, 800);
      await closeDesk(desk); // under the kept end card (DOM clicks), so the agent is Offline before the seat's video ends
      await seat.context.close(); // the seat's video ends on the end card, not on the cleanup below
    });
  } finally {
    writeCueLog(kase.dir, log);
    if (!c.isClosed()) await endCallerChat(c);
    await endCallerChat(chat);
    try { await closeDesk(desk); } finally { await closeDesk(preDesk).catch((e) => console.log(`desk-pre cleanup: ${e.message}`)); } // each desk on its own: one failure must not leave another Ready
  }
});
