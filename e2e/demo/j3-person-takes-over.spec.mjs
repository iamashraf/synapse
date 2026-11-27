// Demo j3: a person takes over, narrated, two seats. Seat 1, the customer: the help page asks for a person, shows the queue place and the
// "Waiting for a person" label, then "A colleague has joined the chat", the person's reply and the hand-back line (the desk is offscreen for this part).
// Seat 2, the agent desk (demo-agent-1): Away with a reason, Ready, decline one chat offer, take the next chat (reply, Hand back to AI, wrap-up),
// take a phone call (Accept, Join audio, both people talk), Transfer it to Specialists, then go Offline in the wrap-up and save it.
// Storyboard and owner steps: demos/j3-person-takes-over/README.md.
// The mux plays each seat once, in marker order: the customer page is closed before the desk page opens (its mixer marker is its load).
// Offscreen, asserted, never narrated: the desk during seat 1 (demo-agent-1, a separate context closed before seat 2), the declined and the
// taken chat customers, the caller, and demo-agent-2, who is Ready only for the transfer and takes the transferred call.
// No persona and no verification: the "Talk to a person" topic and line have no bank tools, so nothing private is typed, shown or spoken.
// Spends model calls (four handoffs) and takes the desks of demo-agent-1 and demo-agent-2. Refuses without DEMO_CONFIRM=1.
// Dry run offline: DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 runs the desk seat against the fixture console (fixture offers, no
// customers, no call audio, no transfer partner); the customer seat runs only if DEMO_CALLER points at the customer fixture (npm run dev:customer).
import { existsSync } from 'node:fs';
import { test, expect, signIn, useRole, CALLER, CONSOLE, ARTIFACTS, FIXTURES, pickOption } from './lib.mjs';
import { MIXER_INIT, say, waitAgentTurn, saveCallAudio } from './audio-mixer.mjs';
import { narrator, loadLines, loadDurations, lineSeconds, fixtureRunOk, writeCueLog } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { pause, demoTag, clearPointer, typeSlow } from './ui.mjs';
import { statusButton, setStatus, callerAsksForPerson, awaitOffer, offerField, endCallerChat, logWrite } from './desk-common.mjs';

const ID = 'j3-person-takes-over';
const WAVS = process.env.DEMO_WAVS ?? `${ARTIFACTS}/wav-person`;
const LINES = ['person', 'reason', 'staff-hello'];
const RING_S = Number(process.env.DEMO_RING_S ?? 20); // an offer not answered in time sets the staff member Away (missed offer): the take is lost
const SUMMARY = 'The caller asked for a person.'; // the fixed sentence the lines name (person_note in callstate)
const REPLY = 'Hello, I am a member of the team. How can I help?';
const TARGET = 'Specialists'; // the demo stack's second queue (callstate demo_seed); a transfer needs someone else Ready for it
const PARTNER = 'demo-agent-2'; // Team Alpha, Ready only for the transfer
const CUSTOMER_FIXTURE = FIXTURES && Boolean(process.env.DEMO_CALLER); // the customer fixture page plays queue and joined, never left
// the page-load cover: the sync marker (black, 0.6 s) is drawn when the mixer's recorder starts, the cover sits under it so the video never shows the bare page
const COVER = `document.addEventListener('DOMContentLoaded', () => { const c = document.createElement('div'); c.id = 'demo-card'; c.style.cssText = 'position:fixed;inset:0;z-index:2147483646;background:#F2F4F1'; document.body.append(c); });`;

test(`${ID} a person takes over: the customer's side, then the desk: Away, Ready, decline, a chat, a call and a transfer, Offline`, async ({ kase }) => {
  test.setTimeout(20 * 60 * 1000);
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this starts four customer contacts, spends model calls and takes two staff desks. Set DEMO_CONFIRM=1.');
  const wav = (name) => `${WAVS}/${name}.wav`;
  if (!FIXTURES) {
    const missing = LINES.filter((x) => !existsSync(wav(x)));
    if (missing.length) throw new Error(`missing WAVs: ${missing.join(', ')}. Run DEMO_SET=person scripts/demo_caller_wavs.sh "${WAVS}"`);
  }
  const lines = loadLines(ID);
  const dur = loadDurations(`${kase.dir}/narration`);
  // every offer is answered inside its ring time: its beats (line + 1.1 s tail + 0.4 s fade) plus a 'wait-more' line that may have started just before it arrived
  const beat = (id) => lineSeconds(lines.find((l) => l.id === id), dur) + 1.5;
  for (const ids of [['offer-why', 'decline'], ['offer-badge', 'accept-chat'], ['call-offer', 'accept-call']]) {
    const need = beat('wait-more') + ids.reduce((t, id) => t + beat(id), 0);
    if (need > RING_S - 2) throw new Error(`the offer beats ${ids.join(', ')} need ${need.toFixed(1)} s and the ring is ${RING_S} s: shorten the lines or raise the queue's ring time`);
  }
  const log = { marker: 0, cues: [] };
  const opts = { dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 }; // tailMs: >= 1.0 s between lines; captions go to the top band

  // offscreen contexts first (their videos are never used)
  const pre = FIXTURES ? null : await kase.open('desk-pre'); // demo-agent-1's desk while the customer's side is shown
  const partner = FIXTURES ? null : await kase.open('partner'); // demo-agent-2, the transfer's other end
  const declined = FIXTURES ? null : (await kase.open('declined')).page;
  const chat = FIXTURES ? null : (await kase.open('customer-2')).page; // the chat the desk takes
  const caller = FIXTURES ? null : (await kase.open('caller', { initScript: MIXER_INIT })).page;
  const cust = await kase.open('customer'); // seat 1
  const c = cust.page;
  c.setDefaultTimeout(30000);
  for (const pg of [pre?.page, partner?.page, declined, chat, caller]) pg?.setDefaultTimeout(30000);
  const nc = narrator(kase, lines, { page: c, seat: 'customer', ...opts });
  const captionPx = async (p) => { const px = await p.evaluate(() => getComputedStyle(document.getElementById('demo-caption')).fontSize); expect(px, 'captions are 22 px').toBe('22px'); };
  const runCustomer = !FIXTURES || CUSTOMER_FIXTURE;

  let desk, n, saved = 0, preDesk;
  const offerOf = (kind) => desk.getByRole('group', { name: `${kind} offer` });
  const noOffer = () => expect(desk.getByTestId('desk-offer'), 'no offer left on the desk (a stale card fails the take)').toHaveCount(0, { timeout: 30000 });
  const empty = () => desk.locator('main').getByText('No one is waiting for you');
  const wrapUp = () => desk.getByRole('combobox', { name: 'How did it end' });
  const saveBtn = () => desk.getByRole('button', { name: 'Save wrap-up' });
  const handBack = () => desk.getByRole('button', { name: 'Hand back to AI', exact: true });
  // the offscreen contact runs under the wait line; a second line only if no offer is up 6 s after the first ends, so no caption stays over 10 s.
  // Returns the contact's promise unawaited: the caller's side may still be finishing when the offer arrives, and the ring is already running
  const waitOffer = async (kind, line, contact) => {
    const w = await n.say(line, { wait: false });
    const started = contact ? contact() : Promise.resolve();
    started.catch(() => {}); // awaited by the step; this only stops an unhandled-rejection warning meanwhile
    await w.done();
    if (!(await offerOf(kind).waitFor({ timeout: 6000 }).then(() => true, () => false))) await n.say('wait-more');
    return started;
  };
  const summaryOf = (offer) => offer.locator('dt', { hasText: /^Summary$/ }).locator('xpath=following-sibling::dd[1]');
  const badgeOf = (offer) => (FIXTURES ? offer.locator('.pill').first() : // the fixture chat offer has no tier pill: its priority pill stands in
    offer.getByText('not verified', { exact: true }));
  const checkOffer = async (offer) => { // the lines name the summary and the badge: both are asserted, not assumed
    await expect(offer).toBeVisible({ timeout: 30000 });
    if (!FIXTURES) {
      expect(await offerField(offer, 'Summary'), 'the summary the narration names').toBe(SUMMARY);
      expect(await offerField(offer, 'Trigger'), 'the customer asked').toBe('caller_request');
    }
    await expect(badgeOf(offer), 'the badge says not verified').toBeVisible();
    console.log(`offer up, ${await offer.getByText(/Offer ends in/).innerText().catch(() => 'no countdown')}`);
  };
  const speak = async (from, to, name) => { const { start } = await say(from, wav(name), name); await waitAgentTurn(to, start); };
  // a voice-chapter line starts only when the caller has been quiet for 1.5 s (-1: nothing heard yet)
  const quiet = () => desk.waitForFunction(() => { const q = window.__mix.quietMs(); return q === -1 || q >= 1500; }, null, { polling: 150, timeout: 60000 });
  // an offscreen desk takes the next offer of `kind` at once (Join audio for a call)
  const takeOffer = async (page, kind) => {
    const offer = page.getByRole('group', { name: `${kind} offer` });
    await expect(offer, `the ${kind} is offered to the offscreen desk`).toBeVisible({ timeout: 90000 });
    await offer.getByRole('button', { name: 'Accept' }).click();
    const active = page.getByTestId('desk-active');
    await expect(active).toBeVisible({ timeout: 30000 });
    if (kind === 'Voice call') { await active.getByRole('button', { name: 'Join audio' }).click(); await expect(page.getByText('You are on the call.')).toBeVisible({ timeout: 15000 }); }
    return active;
  };
  // an offscreen desk hands back (if still on a call), saves the wrap-up and goes Offline
  const closeDesk = async (page) => {
    if (!page || page.isClosed()) return;
    await page.getByRole('button', { name: 'Hand back to AI', exact: true }).click({ timeout: 2000 }).catch(() => {});
    const save = page.getByRole('button', { name: 'Save wrap-up' });
    if (await save.isVisible({ timeout: 3000 }).catch(() => false)) {
      await pickOption(page, page.getByRole('combobox', { name: 'How did it end' }), 'resolved').catch(() => {});
      await save.click({ timeout: 5000 }).catch(() => {});
      await expect(page.getByText('No one is waiting for you')).toBeVisible({ timeout: 15000 }).catch(() => {});
    }
    if (page.url().includes('/desk')) {
      await statusButton(page, 'Offline').click({ timeout: 5000 }).catch(() => {});
      await expect(statusButton(page, 'Offline')).toHaveAttribute('aria-pressed', 'true', { timeout: 15000 });
    }
  };
  // fixture only: the fixture desk has one chat and one voice offer, kept in the page; a reload brings both back (the video of a fixture run is not used)
  const fixtureReset = async () => {
    if (!FIXTURES) return;
    await desk.reload();
    await desk.evaluate(() => document.getElementById('demo-card')?.remove());
    await useRole(desk, 'agent');
    await statusButton(desk, 'Ready').click();
    await demoTag(desk);
  };
  const offlineAtStart = async (page) => {
    await expect(page.getByRole('heading', { name: 'Agent desk' })).toBeVisible({ timeout: 30000 });
    if (!FIXTURES) await expect(page.getByTestId('desk-offer'), 'no offer on the desk').toHaveCount(0, { timeout: 15000 });
    if (await statusButton(page, 'Offline').getAttribute('aria-pressed') !== 'true') await statusButton(page, 'Offline').evaluate((el) => el.click()); // a DOM click: the cover may be over the page
    await expect(statusButton(page, 'Offline')).toHaveAttribute('aria-pressed', 'true');
  };

  try {
    // off camera: both offscreen desks signed in; demo-agent-1 Away, so the customer's chat queues with nobody Ready
    if (!FIXTURES) {
      await signIn(pre.context, 'agent');
      preDesk = pre.page;
      await preDesk.goto(`${CONSOLE}/desk`);
      await offlineAtStart(preDesk);
      await setStatus(preDesk, kase.dir, 'Away', 'Break'); // signed in but not Ready: the chat queues. With every agent Offline it would be refused ("nobody", escalation machine R1)
      await signIn(partner.context, PARTNER);
      await partner.page.goto(`${CONSOLE}/desk`);
      await offlineAtStart(partner.page);
    }

    if (runCustomer) {
      await c.goto(CALLER);
      await c.evaluate(() => { document.getElementById('root').style.zoom = '0.75'; document.body.style.paddingBottom = '64px'; }); // the whole chat panel fits the frame
      await demoTag(c); // the Demo data tag stays on screen for the whole video
      await nc.marker();

      await test.step('open: the outcome, the title, the problem', async () => {
        await card(c, { title: 'A person took over the chat', subtitle: 'Asked for, joined, answered and handed back', tag: 'Demo data' }, { n: nc, say: ['cold-1', 'cold-2'] });
        await captionPx(c);
        await card(c, { title: 'A person takes over', subtitle: 'Synapse Bank, its customers and its staff are fictional.', tag: 'Demo data' }, { n: nc, say: ['title', 'problem'] });
      });

      await test.step('1 ask for a person (the customer)', async () => {
        await chapterCard(c, nc, { num: 1, title: 'Ask for a person', subtitle: 'The customer\'s screen' }, { ms: 2400 });
        const tab = c.getByRole('tab', { name: 'Chat with us' }); // tabs exist only on narrow viewports
        if (await tab.count()) await tab.click();
        const topic = c.getByRole('group', { name: 'Common topics' }).getByRole('button', { name: 'Talk to a person' });
        await nc.show('cust-topic', topic, async () => { await clearPointer(c); await topic.click(); }, { actAt: 2200 });
        await expect(c.locator('.msg.me .b').first()).toHaveText(/talk to a person/i);
        logWrite(kase.dir, 'one customer chat asked for a person (seat 1)');
        const queued = c.getByRole('status').filter({ hasText: 'Waiting for a person' });
        const joined = c.locator('.sys').filter({ hasText: /has joined the chat$/ });
        const w = await nc.say('cust-wait-ai', { wait: false });
        await expect(FIXTURES ? queued.or(joined).first() : queued, 'the chat is queued (nobody Ready)').toBeVisible({ timeout: 120000 });
        await w.done();
        if (!FIXTURES || await queued.isVisible()) { // the fixture customer page joins about 1 s after queueing
          await expect(queued).toContainText(/You are number \d+ in the queue\.|A person will join this chat soon\./);
          await nc.point('cust-queued', queued, { hold: 2000 });
          const pill = c.locator('#chat .pill').filter({ hasText: /^Waiting for a person$/ }).first();
          await nc.point('cust-pill', pill, { hold: 1500 });
        }
        // offscreen: demo-agent-1 goes Ready and takes the chat
        const taking = FIXTURES ? Promise.resolve() : (async () => {
          await setStatus(preDesk, kase.dir, 'Ready');
          await takeOffer(preDesk, 'Chat');
          logWrite(kase.dir, 'seat 1 chat accepted on the offscreen desk');
        })();
        taking.catch(() => {}); // awaited below
        await nc.say('cust-wait-join');
        await taking;
        await expect(joined).toBeVisible({ timeout: 60000 });
        if (!FIXTURES) await expect(joined).toHaveText('A colleague has joined the chat');
        await nc.point('cust-joined', joined, { hold: 2000 });
        await nc.point('cust-person-pill', c.locator('#chat .pill').filter({ hasText: /^A person$/ }).first(), { hold: 1500 });
        if (!FIXTURES) { // offscreen: the reply, typed on the desk
          await preDesk.getByRole('textbox', { name: 'Your reply to the caller' }).fill(REPLY);
          await preDesk.getByRole('button', { name: 'Send', exact: true }).click();
          await expect(preDesk.getByText('Sent.', { exact: true })).toBeVisible({ timeout: 15000 });
        }
        const reply = c.locator('.msg.agent').last();
        await expect(reply).toBeVisible({ timeout: 30000 });
        if (!FIXTURES) await expect(reply.locator('.b')).toHaveText(REPLY);
        await nc.point('cust-reply', reply, { hold: 2000 });
        if (!FIXTURES) { // the fixture customer page never plays the hand-back
          await preDesk.getByRole('button', { name: 'Hand back to AI', exact: true }).click(); // offscreen
          const left = c.locator('.sys').filter({ hasText: 'The person has left. The assistant is helping you again.' });
          await expect(left).toBeVisible({ timeout: 30000 });
          await nc.point('cust-left', left, { hold: 2500 });
          logWrite(kase.dir, 'seat 1 chat handed back to the AI');
        }
        const end = c.getByRole('button', { name: 'End chat', exact: true });
        await nc.show('cust-end', end, async () => { await clearPointer(c); await end.click(); await c.getByRole('alert').getByRole('button', { name: 'End chat' }).click(); }, { actAt: 1500, hold: 1500 });
      });
    }
    // seat 1 ends: its context is closed now, so its video is not played on through the desk part
    if (!FIXTURES) {
      await closeDesk(preDesk);
      logWrite(kase.dir, 'seat 1 desk wrapped up and Offline');
      await pre.context.close();
    }
    await cust.context.close();

    // seat 2: the narrated desk, loaded once (a reload would restart the mixer's recorder and its sync marker)
    const seat = await kase.open('agent', { initScript: MIXER_INIT + COVER });
    desk = seat.page;
    desk.setDefaultTimeout(30000); // no action may hang the take (a hang past the test's timeout skips `finally`)
    n = narrator(kase, lines, { page: desk, seat: 'agent', ...opts });
    if (!FIXTURES) await signIn(seat.context, 'agent');
    await desk.goto(`${CONSOLE}/desk`);
    if (FIXTURES) await desk.evaluate(() => document.getElementById('demo-card')?.remove()); // the fixture role switcher sits under the cover
    await useRole(desk, 'agent');
    await offlineAtStart(desk);
    await desk.evaluate(() => { document.body.style.paddingBottom = '64px'; });
    // the offer's badges and the desk's status notes ("Sent.", "You are on the call.") are 12 px: about 15 px in the video. A constructed sheet, in case the CSP blocks a <style> tag
    await desk.evaluate(() => { const sh = new CSSStyleSheet(); sh.replaceSync('.desk-offer .pill, .desk-active [role=status] { zoom: 1.25 }'); document.adoptedStyleSheets = [...document.adoptedStyleSheets, sh]; });
    await demoTag(desk);
    await n.marker();
    if (!runCustomer) await card(desk, { title: 'A person takes over', subtitle: 'Synapse Bank, its customers and its staff are fictional.', tag: 'Demo data' }, { n, say: ['title', 'problem'] }); // a fixture run with no customer seat

    await test.step('2 away, then Ready', async () => {
      await chapterCard(desk, n, { num: 2, title: 'Away, then Ready', subtitle: 'The staff member\'s screen' }, { ms: 2400 });
      await n.point('seat', desk.getByRole('heading', { name: 'Agent desk' }), { hold: 1000 });
      await expect(desk.locator('main').getByText('You are offline')).toBeVisible();
      await n.point('offline', desk.locator('main').getByText('Set your status to Ready to be offered calls and chats.'), { hold: 2000 });
      await n.show('away', statusButton(desk, 'Away'), () => statusButton(desk, 'Away').click(), { actAt: 2200, hold: 800 });
      const dialog = desk.getByRole('dialog', { name: 'Why are you away' });
      await expect(dialog).toBeVisible();
      await n.show('away-reason', dialog, async () => {
        await pickOption(desk, dialog.getByRole('combobox', { name: 'Reason' }), 'break');
        await pause(desk, 700);
        await dialog.getByRole('button', { name: 'Go away' }).click();
      }, { actAt: 2200, hold: 600 });
      const why = desk.getByTestId('desk-away-reason');
      await expect(why).toHaveText('Away: Break');
      logWrite(kase.dir, 'desk status set to Away (Break)');
      await n.point('away-shown', why, { hold: 2000 });
      await n.show('ready', statusButton(desk, 'Ready'), () => statusButton(desk, 'Ready').click(), { actAt: 1800, hold: 1500 });
      await expect(statusButton(desk, 'Ready')).toHaveAttribute('aria-pressed', 'true');
      logWrite(kase.dir, 'desk status set to Ready');
      await kase.shot(desk, '01-ready');
      if (!FIXTURES) { await expect(empty()).toBeVisible(); await n.point('empty', empty(), { hold: 2000 }); } // the fixture desk has offers at once
    });

    await test.step('3 turn down an offer', async () => {
      await chapterCard(desk, n, { num: 3, title: 'Turn down an offer', subtitle: 'The staff member\'s screen' }, { ms: 2400 });
      await (await waitOffer('Chat', 'wait-offer', FIXTURES ? null : () => callerAsksForPerson(declined, kase.dir, CALLER)));
      const offer = FIXTURES ? offerOf('Chat') : await awaitOffer(desk, declined);
      await checkOffer(offer);
      await kase.shot(desk, '02-offer');
      await n.point('offer-why', summaryOf(offer), { hold: 1500 });
      const no = offer.getByRole('button', { name: 'Decline' });
      await n.show('decline', no, async () => { await clearPointer(desk); await no.click(); }, { actAt: 1800, hold: 800 }); // released first: the card goes away on the click
      await expect(offerOf('Chat')).toHaveCount(0, { timeout: 30000 });
      await expect(statusButton(desk, 'Ready'), 'the status stays Ready').toHaveAttribute('aria-pressed', 'true');
      logWrite(kase.dir, 'one chat offer declined');
      await n.point('declined', statusButton(desk, 'Ready'), { hold: 2000 });
      if (!FIXTURES) await endCallerChat(declined); // the declined chat stays queued (this desk is never offered it again): the customer ends it
    });

    await test.step('4 take a chat', async () => {
      await fixtureReset();
      await chapterCard(desk, n, { num: 4, title: 'Take a chat', subtitle: 'The staff member\'s screen' }, { ms: 2400 });
      if (!FIXTURES) await noOffer();
      await (await waitOffer('Chat', 'wait-next', FIXTURES ? null : () => callerAsksForPerson(chat, kase.dir, CALLER)));
      const offer = FIXTURES ? offerOf('Chat') : await awaitOffer(desk, chat);
      await checkOffer(offer);
      await n.point('offer-badge', badgeOf(offer), { hold: 1500 });
      const yes = offer.getByRole('button', { name: 'Accept' });
      await n.show('accept-chat', yes, async () => { await clearPointer(desk); await yes.click(); }, { actAt: 1500, hold: 800 });
      const active = desk.getByTestId('desk-active');
      await expect(active).toBeVisible({ timeout: 30000 });
      const transcript = active.getByRole('region', { name: 'Transcript' });
      await expect(transcript.getByText('Sensitive values are hidden', { exact: false })).toBeVisible();
      await kase.shot(desk, '03-chat-active');
      await n.point('chat-transcript', transcript, { hold: 2500 });
      const box = desk.getByRole('textbox', { name: 'Your reply to the caller' });
      await n.show('reply', box, async () => { await box.click(); await typeSlow(desk, REPLY); }, { actAt: 1200, hold: 800 });
      const send = desk.getByRole('button', { name: 'Send', exact: true });
      await n.show('send', send, () => send.click(), { actAt: 1500, hold: 1200 });
      const sent = desk.locator('main').getByText('Sent.', { exact: true }); // stays until the next send
      await expect(sent).toBeVisible({ timeout: 15000 });
      await n.point('sent', sent, { hold: 2000 });
      if (!FIXTURES) await expect(chat.locator('.msg.agent .b').last(), 'the customer got the reply, as a person').toHaveText(REPLY, { timeout: 30000 }); // asserted, not narrated
      await n.show('hand-back', handBack(), async () => { await clearPointer(desk); await handBack().click(); }, { actAt: 2600, hold: 800 });
      await expect(saveBtn()).toBeVisible({ timeout: 30000 });
      if (!FIXTURES) await expect(chat.locator('.sys').filter({ hasText: 'The person has left.' }), 'the customer was told').toBeVisible({ timeout: 30000 }); // asserted, not narrated
      await n.show('wrapup', wrapUp(), () => pickOption(desk, wrapUp(), 'resolved'), { actAt: 2000, hold: 1500 });
      await kase.shot(desk, '04-wrap-up');
      await n.show('save', saveBtn(), async () => { await clearPointer(desk); await saveBtn().click(); }, { actAt: 600, hold: 800 });
      await expect(saveBtn()).toHaveCount(0, { timeout: 30000 });
      await expect(statusButton(desk, 'Ready'), 'Ready again after the wrap-up').toHaveAttribute('aria-pressed', 'true');
      logWrite(kase.dir, 'one chat taken, replied to, handed back and wrapped up as resolved');
      if (!FIXTURES) { await expect(empty()).toBeVisible({ timeout: 30000 }); await n.point('ready-again', empty(), { hold: 2000 }); }
      if (!FIXTURES) await endCallerChat(chat);
    });

    await test.step('5 a phone call, then a transfer', async () => {
      await fixtureReset();
      await chapterCard(desk, n, { num: 5, title: 'A phone call, then a transfer', subtitle: 'The staff member\'s screen' }, { ms: 2400 });
      if (!FIXTURES) await noOffer();
      const calling = await waitOffer('Voice call', 'wait-call', FIXTURES ? null : async () => { // offscreen: the caller phones the "Talk to a person" line and asks for a person
        await caller.goto(CALLER);
        const tab = caller.getByRole('tab', { name: 'Call us' }); // tabs exist only on narrow viewports
        if (await tab.count()) await tab.click();
        await caller.getByRole('radio', { name: /Talk to a person/ }).check();
        await caller.getByRole('button', { name: 'Call us', exact: true }).click();
        await expect(caller.getByText('On a call').first()).toBeVisible({ timeout: 60000 });
        await waitAgentTurn(caller, 0); // the fixed greeting
        const { start } = await say(caller, wav('person'), 'person');
        await waitAgentTurn(caller, start); // the assistant says it is getting a person
        logWrite(kase.dir, 'one phone call to the person line');
      });
      const offer = offerOf('Voice call');
      await expect(offer, 'the call is offered on the desk').toBeVisible({ timeout: 90000 });
      await checkOffer(offer);
      await kase.shot(desk, '05-call-offer');
      await n.point('call-offer', offer, { hold: 1500 });
      const yes = offer.getByRole('button', { name: 'Accept' });
      await n.show('accept-call', yes, async () => { await clearPointer(desk); await yes.click(); }, { actAt: 1300, hold: 500 });
      const active = desk.getByTestId('desk-active');
      await expect(active).toBeVisible({ timeout: 30000 });
      const join = active.getByRole('button', { name: 'Join audio' }); // at once: an accepted call with no audio goes back to the queue (connect timeout)
      await n.show('join', join, async () => { await clearPointer(desk); await join.click(); }, { actAt: 600, hold: 500 });
      const joined = desk.locator('main').getByText('You are on the call.');
      await expect(joined).toBeVisible({ timeout: 15000 });
      await kase.shot(desk, '06-on-call');
      await n.point('on-call', joined, { hold: 1500 });
      if (!FIXTURES) {
        await calling; // the caller's side finished its turn before the staff member speaks
        await quiet(); await n.say('greet');
        await speak(desk, caller, 'staff-hello');
        await quiet(); await n.say('caller-says');
        await speak(caller, desk, 'reason');
        expect(await desk.evaluate(() => window.__mix.heardMs), 'the desk heard the caller').toBeGreaterThan(1000);
        await setStatus(partner.page, kase.dir, 'Ready'); // offscreen: someone else Ready, or Specialists reads "Nobody ready" and cannot be picked
        await quiet();
      }
      const transfer = desk.getByTestId('desk-transfer');
      await n.show('transfer', transfer, async () => { await clearPointer(desk); await transfer.click(); }, { actAt: 2400, hold: 600 });
      const dialog = desk.getByRole('dialog', { name: 'Transfer to another queue' });
      await expect(dialog).toBeVisible();
      await expect(dialog.getByText('The customer waits in the new queue. You move to wrap-up.')).toBeVisible();
      await n.point('transfer-dialog', dialog, { hold: 1500 });
      const target = FIXTURES ? 'Cards' : TARGET; // the fixture's pickable second queue
      const option = dialog.getByRole('radio', { name: new RegExp(`^${target}\\b`) });
      await expect(option, `${target} can be picked`).not.toHaveAttribute('aria-disabled', 'true', { timeout: 15000 });
      const confirm = dialog.getByRole('button', { name: 'Transfer', exact: true });
      let handover = Promise.resolve();
      await n.show('transfer-pick', option, async () => {
        await option.check(); await pause(desk, 900); await clearPointer(desk); await confirm.click();
        if (!FIXTURES) handover = (async () => { // offscreen, at once (the ring runs): demo-agent-2 takes the transferred call, hands it back and goes Offline
          await takeOffer(partner.page, 'Voice call');
          logWrite(kase.dir, `${PARTNER} took the transferred call`);
          await closeDesk(partner.page);
          await caller.getByRole('button', { name: 'End call', exact: true }).click({ timeout: 5000 }).catch(() => {});
        })();
        handover.catch(() => {}); // awaited below
      }, { actAt: 1800, hold: 600 });
      const moved = desk.getByTestId('desk-wrapup-transferred');
      await expect(moved).toHaveText(`Transferred to ${target}.`, { timeout: 30000 });
      logWrite(kase.dir, `the phone call transferred to ${target}`);
      await n.point('transferred', moved, { hold: 2000 });
      const off = statusButton(desk, 'Offline');
      await n.show('wrap-offline', off, async () => { await clearPointer(desk); await off.click(); }, { actAt: 2600, hold: 1500 });
      if (!FIXTURES) await expect(off).toHaveAttribute('aria-pressed', 'true', { timeout: 15000 }); // the fixture's restore reads wrap_up as Ready again
      await expect(saveBtn(), 'the wrap-up form stays open after the header toggle').toBeVisible();
      await n.show('wrap-save', saveBtn(), async () => { await clearPointer(desk); await saveBtn().click(); }, { actAt: 600, hold: 800 });
      const offline = desk.locator('main').getByText('You are offline');
      if (FIXTURES) { await expect(saveBtn()).toHaveCount(0, { timeout: 30000 }); await off.click(); } // the fixture lands Ready: Offline by hand, so the beat below has its text
      await expect(offline).toBeVisible({ timeout: 30000 });
      await expect(off).toHaveAttribute('aria-pressed', 'true');
      logWrite(kase.dir, 'the transferred call wrapped up after the header toggle to Offline');
      await kase.shot(desk, '07-offline');
      await n.point('offline-end', offline, { hold: 2000 });
      await handover;
    });

    await test.step('close: what this does not show', async () => {
      const tail = { title: 'What this does not show', subtitle: 'A missed offer. A verified caller on the offer. A supervisor listening in or taking over (j4). My calls as a list. The customer on the transferred call. The voices are synthetic.', tag: 'Demo data' };
      await card(desk, tail, { n, say: ['limits', 'next'], keep: true }); // one end card, each line with its caption; the video ends on it
      await pause(desk, 800);
      if (!FIXTURES) {
        saved = await saveCallAudio(desk, kase.dir, 'call-audio-staff'); // last: the mux lays the narrator over this track, so it must span the whole seat
        expect(saved, 'the desk call audio was recorded').toBeGreaterThan(10000);
      }
    });
  } finally {
    writeCueLog(kase.dir, log);
    if (!FIXTURES) {
      if (desk && !saved) await saveCallAudio(desk, kase.dir, 'call-audio-staff').catch(() => {}); // a failed take still keeps its audio
      await saveCallAudio(caller, kase.dir, 'call-audio-caller').catch(() => {}); // the caller side holds every voice: for review only
      if (!c.isClosed()) await endCallerChat(c);
      await endCallerChat(declined);
      await endCallerChat(chat);
      await caller.getByRole('button', { name: 'End call', exact: true }).click({ timeout: 2000 }).catch(() => {});
      // DOM clicks on the narrated desk: the kept end card covers the page. Then prove Offline: a refused toggle fails the take instead of leaving an agent Ready
      try { if (desk?.url().includes('/desk')) {
        await handBack().evaluate((el) => el.click(), null, { timeout: 2000 }).catch(() => {});
        if (await saveBtn().isVisible().catch(() => false)) {
          await pickOption(desk, wrapUp(), 'resolved').catch(() => {});
          await saveBtn().evaluate((el) => el.click(), null, { timeout: 5000 }).catch(() => {});
          await expect(saveBtn()).toHaveCount(0, { timeout: 15000 }).catch(() => {});
        }
        await statusButton(desk, 'Offline').evaluate((el) => el.click(), null, { timeout: 5000 });
        await expect(statusButton(desk, 'Offline')).toHaveAttribute('aria-pressed', 'true', { timeout: 15000 });
      } } finally { // each desk on its own: one failure must not leave another Ready
        await closeDesk(preDesk).catch((e) => console.log(`desk-pre cleanup: ${e.message}`));
        await closeDesk(partner.page);
      }
    }
  }
});
