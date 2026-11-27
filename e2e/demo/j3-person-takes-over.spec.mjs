// Demo j3: a person takes over, narrated, one seat (the agent desk). The staff member goes Ready, declines one chat offer, accepts the next chat
// (transcript, reply, Hand back to AI, wrap-up), then takes a phone call (Accept, Join audio, the two people talk, wrap-up) and goes Offline. Storyboard: demos/j3-person-takes-over/README.md.
// Proof moments: the offer card (summary, the "not verified" badge), no offer and Ready still pressed after Decline, "Sent.", the wrap-up, "You are on the call.".
// The customers are three offscreen browser contexts (declined, customer, caller): asserted, never narrated. The narrated mux plays each seat once, in marker order, so the desk is the only seat.
// No persona and no verification: the "Talk to a person" chat topic and phone line have no bank tools, so nothing private is typed, shown or spoken (no mute ranges).
// Spends model calls (three handoffs) and takes demo-agent-1's desk. Refuses without DEMO_CONFIRM=1.
// Before each take: demo-agent-1 signed out of the desk elsewhere, no other agent Ready (every offer must reach this desk), queue general open with a ring time of DEMO_RING_S (default 20) or more.
// Clips: scripts/demo_narration.sh j3-person-takes-over. Voices: DEMO_SET=person PKI_DIR=... scripts/demo_caller_wavs.sh $DEMO_OUT/wav-person (DEMO_WAVS).
// Run (headed, from e2e/): DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/j3-person-takes-over.spec.mjs
// Then: node scripts/demo_narrated_mux.mjs $DEMO_OUT/j3-person-takes-over $DEMO_OUT/j3-person-takes-over/agent.webm demos/j3-person-takes-over/j3-person-takes-over-demo.mp4 --call $DEMO_OUT/j3-person-takes-over/call-audio-staff.webm
// UNVERIFIED until a live take: the chat accept, reply and wrap-up (old demo 38 was never recorded). The voice handoff (old 03) and the decline (old 39) passed live.
import { existsSync } from 'node:fs';
import { test, expect, signIn, CALLER, CONSOLE, ARTIFACTS, pickOption } from './lib.mjs';
import { MIXER_INIT, say, waitAgentTurn, saveCallAudio } from './audio-mixer.mjs';
import { narrator, loadLines, loadDurations } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { pause, demoTag, clearPointer, typeSlow } from './ui.mjs';
import { statusButton, callerAsksForPerson, awaitOffer, offerField, endCallerChat, logWrite } from './desk-common.mjs';

const ID = 'j3-person-takes-over';
const WAVS = process.env.DEMO_WAVS ?? `${ARTIFACTS}/wav-person`;
const LINES = ['person', 'reason', 'staff-hello', 'staff-help']; // the person set also has thanks and staff-bye: left out, so no caption stays over 10 s between narrator cues
const RING_S = Number(process.env.DEMO_RING_S ?? 20); // an offer not answered in time sets the staff member Away (missed offer): the take is lost
const SUMMARY = 'The caller asked for a person.'; // the fixed sentence the lines name (person_note in callstate)
const REPLY = 'Hello, I am a member of the team. How can I help?';
// the page-load cover: the sync marker (black, 0.6 s) is drawn when the mixer's recorder starts, the cover sits under it so the video never shows the bare page
const COVER = `document.addEventListener('DOMContentLoaded', () => { const c = document.createElement('div'); c.id = 'demo-card'; c.style.cssText = 'position:fixed;inset:0;z-index:2147483646;background:#F2F4F1'; document.body.append(c); });`;

test(`${ID} a person takes over: Ready, decline, take a chat, take a call, Offline`, async ({ kase }) => {
  test.setTimeout(15 * 60 * 1000);
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this starts three customer contacts, spends model calls and takes a staff desk. Set DEMO_CONFIRM=1.');
  const wav = (name) => `${WAVS}/${name}.wav`;
  const missing = LINES.filter((x) => !existsSync(wav(x)));
  if (missing.length) throw new Error(`missing WAVs: ${missing.join(', ')}. Run DEMO_SET=person scripts/demo_caller_wavs.sh "${WAVS}"`);
  const lines = loadLines(ID);
  const dur = loadDurations(`${kase.dir}/narration`);
  // every offer is answered inside its ring time: its beats (line + 1.1 s tail + 0.4 s fade) plus a 'wait-more' line that may have started just before it arrived
  const beat = (id) => dur[id] + 1.5;
  for (const ids of [['offer-why', 'decline'], ['offer-badge', 'accept-chat'], ['call-offer', 'accept-call']]) {
    const need = beat('wait-more') + ids.reduce((t, id) => t + beat(id), 0);
    if (need > RING_S - 2) throw new Error(`the offer beats ${ids.join(', ')} need ${need.toFixed(1)} s and the ring is ${RING_S} s: shorten the lines or raise the queue's ring time`);
  }

  const { context, page: desk } = await kase.open('agent', { initScript: MIXER_INIT + COVER }); // the narrated seat; the mixer is the staff member's microphone on the call
  const declined = (await kase.open('declined')).page; // offscreen: the chat that is declined
  const chat = (await kase.open('customer')).page; // offscreen: the chat that is taken
  const caller = (await kase.open('caller', { initScript: MIXER_INIT })).page; // offscreen: the phone call
  const n = narrator(kase, lines, { page: desk, captionPos: { top: 12 }, tailMs: 1100, gap: 0 }); // tailMs: >= 1.0 s between lines // captions go to the top band
  const captionPx = async () => { const px = await desk.evaluate(() => getComputedStyle(document.getElementById('demo-caption')).fontSize); expect(px, 'captions are 22 px').toBe('22px'); };

  const offerOf = (kind) => desk.getByRole('group', { name: `${kind} offer` });
  const noOffer = () => expect(desk.getByTestId('desk-offer'), 'no offer left on the desk (a stale card fails the take)').toHaveCount(0, { timeout: 30000 });
  const empty = desk.getByText('No one is waiting for you');
  // the offscreen contact runs under the wait line; a second line only if no offer is up 6 s after the first ends, so no caption stays over 10 s.
  // Returns the contact's promise unawaited: the caller's side may still be finishing when the offer arrives, and the ring is already running
  const waitOffer = async (kind, line, contact) => {
    const w = await n.say(line, { wait: false });
    const started = contact();
    started.catch(() => {}); // awaited by the step; this only stops an unhandled-rejection warning meanwhile
    await w.done();
    if (!(await offerOf(kind).waitFor({ timeout: 6000 }).then(() => true, () => false))) await n.say('wait-more');
    return started;
  };
  const summaryOf = (offer) => offer.locator('dt', { hasText: /^Summary$/ }).locator('xpath=following-sibling::dd[1]');
  const checkOffer = async (offer) => { // the lines name the summary and the badge: both are asserted, not assumed
    expect(await offerField(offer, 'Summary'), 'the summary the narration names').toBe(SUMMARY);
    expect(await offerField(offer, 'Trigger'), 'the customer asked').toBe('caller_request');
    await expect(offer.getByText('not verified', { exact: true }), 'the badge says not verified').toBeVisible();
    console.log(`offer up, ${await offer.getByText(/Offer ends in/).innerText().catch(() => 'no countdown')}`);
  };
  // one person speaks, then the other side has heard it and gone quiet
  const speak = async (from, to, name) => { const { start } = await say(from, wav(name), name); await waitAgentTurn(to, start); }; // the other side quiet for 1.5 s: enough before the next narrator line
  // a voice-chapter line starts only when the caller has been quiet for 1.5 s (-1: nothing heard yet)
  const quiet = () => desk.waitForFunction(() => { const q = window.__mix.quietMs(); return q === -1 || q >= 1500; }, null, { polling: 150, timeout: 60000 });
  const wrapUp = desk.getByRole('combobox', { name: 'How did it end' });
  const saveBtn = desk.getByRole('button', { name: 'Save wrap-up' });
  const endBtn = desk.getByRole('button', { name: 'Hand back to AI', exact: true });

  let saved = 0;
  try {
    await signIn(context, 'agent');
    await desk.goto(`${CONSOLE}/desk`); // the only load of the desk: a reload would restart the mixer's recorder and its sync marker
    await expect(desk.getByRole('heading', { name: 'Agent desk' })).toBeVisible();
    await noOffer();
    if (await statusButton(desk, 'Offline').getAttribute('aria-pressed') !== 'true') await statusButton(desk, 'Offline').evaluate((el) => el.click()); // a DOM click: the cover is over the page and would take a pointer click. The story starts Offline
    await expect(statusButton(desk, 'Offline')).toHaveAttribute('aria-pressed', 'true');
    await desk.evaluate(() => { document.body.style.paddingBottom = '64px'; });
    // the offer's badges and the desk's status notes ("Sent.", "You are on the call.") are 12 px: about 15 px in the video. A constructed sheet, in case the CSP blocks a <style> tag
    await desk.evaluate(() => { const sh = new CSSStyleSheet(); sh.replaceSync('.desk-offer .pill, .desk-active [role=status] { zoom: 1.25 }'); document.adoptedStyleSheets = [...document.adoptedStyleSheets, sh]; });
    await demoTag(desk); // the Demo data tag stays on screen for the whole video
    await n.marker();

    await test.step('open: the outcome, the title, the seat', async () => {
      await card(desk, { title: 'A person took over the chat', subtitle: 'Asked for, accepted, answered and wrapped up', tag: 'Demo data' }, { n, say: ['cold-1', 'cold-2'] });
      await captionPx();
      await card(desk, { title: 'A person takes over', subtitle: 'Synapse Bank and its customers are fictional.', tag: 'Demo data' }, { n, say: ['title', 'problem', 'seat'] });
    });

    await test.step('1 go Ready', async () => {
      await chapterCard(desk, n, { num: 1, title: 'Go Ready', subtitle: 'The staff member\'s screen' }, { ms: 2400 });
      await expect(desk.getByText('You are offline')).toBeVisible();
      await n.point('offline', desk.getByText('Set your status to Ready to be offered calls and chats.'), { hold: 2000 });
      await n.show('ready', statusButton(desk, 'Ready'), () => statusButton(desk, 'Ready').click(), { actAt: 1500, hold: 1500 });
      await expect(statusButton(desk, 'Ready')).toHaveAttribute('aria-pressed', 'true');
      logWrite(kase.dir, 'desk status set to Ready');
      await expect(empty).toBeVisible();
      await kase.shot(desk, '01-ready');
      await n.point('empty', empty, { hold: 2000 });
    });

    await test.step('2 turn down an offer', async () => {
      await chapterCard(desk, n, { num: 2, title: 'Turn down an offer', subtitle: 'The staff member\'s screen' }, { ms: 2400 });
      await (await waitOffer('Chat', 'wait-offer', () => callerAsksForPerson(declined, kase.dir, CALLER)));
      const offer = await awaitOffer(desk, declined);
      await checkOffer(offer);
      await kase.shot(desk, '02-offer');
      await n.point('offer-why', summaryOf(offer), { hold: 1500 });
      const no = offer.getByRole('button', { name: 'Decline' });
      await n.show('decline', no, async () => { await clearPointer(desk); await no.click(); }, { actAt: 1800, hold: 800 }); // released first: the card goes away on the click
      await noOffer();
      await expect(statusButton(desk, 'Ready'), 'the status stays Ready').toHaveAttribute('aria-pressed', 'true');
      await expect(empty).toBeVisible();
      logWrite(kase.dir, 'one chat offer declined');
      await n.point('declined', statusButton(desk, 'Ready'), { hold: 2000 });
      await endCallerChat(declined); // the declined chat stays queued (this desk is never offered it again): the customer ends it
    });

    await test.step('3 take a chat', async () => {
      await chapterCard(desk, n, { num: 3, title: 'Take a chat', subtitle: 'The staff member\'s screen' }, { ms: 2400 });
      await noOffer();
      await (await waitOffer('Chat', 'wait-next', () => callerAsksForPerson(chat, kase.dir, CALLER)));
      const offer = await awaitOffer(desk, chat);
      await checkOffer(offer);
      const badge = offer.getByText('not verified', { exact: true });
      await n.point('offer-badge', badge, { hold: 1500 });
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
      const sent = desk.getByText('Sent.', { exact: true }); // stays until the next send
      await expect(sent).toBeVisible({ timeout: 15000 });
      await n.point('sent', sent, { hold: 2000 });
      await expect(chat.locator('.msg.agent .b').last(), 'the customer got the reply, as a person').toHaveText(REPLY, { timeout: 30000 }); // asserted, not narrated: the customer's screen is not shown
      await n.show('end-chat', endBtn, async () => { await clearPointer(desk); await endBtn.click(); }, { actAt: 2200, hold: 800 });
      await expect(saveBtn).toBeVisible({ timeout: 30000 });
      await n.show('wrapup', wrapUp, () => pickOption(desk, wrapUp, 'resolved'), { actAt: 2000, hold: 1500 });
      await kase.shot(desk, '04-wrap-up');
      await n.show('save', saveBtn, async () => { await clearPointer(desk); await saveBtn.click(); }, { actAt: 600, hold: 800 });
      await expect(empty).toBeVisible({ timeout: 30000 });
      await expect(statusButton(desk, 'Ready'), 'Ready again after the wrap-up').toHaveAttribute('aria-pressed', 'true');
      logWrite(kase.dir, 'one chat taken, replied to and wrapped up as resolved');
      await n.point('ready-again', empty, { hold: 2000 });
    });

    await test.step('4 a phone call arrives', async () => {
      await chapterCard(desk, n, { num: 4, title: 'A phone call arrives', subtitle: 'The staff member\'s screen' }, { ms: 2400 });
      await noOffer();
      const calling = await waitOffer('Voice call', 'wait-call', async () => { // offscreen: the caller phones the "Talk to a person" line and asks for a person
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
      const joined = desk.getByText('You are on the call.');
      await expect(joined).toBeVisible({ timeout: 15000 });
      await kase.shot(desk, '06-on-call');
      await n.point('on-call', joined, { hold: 1500 });
      await calling; // the caller's side finished its turn (the assistant's "getting a person" line) before the staff member speaks
      // one narrator cue before each turn, so no caption stays over 10 s
      await quiet(); await n.say('greet');
      await speak(desk, caller, 'staff-hello');
      await quiet(); await n.say('caller-says');
      await speak(caller, desk, 'reason');
      await quiet(); await n.say('staff-turn');
      await speak(desk, caller, 'staff-help');
      expect(await desk.evaluate(() => window.__mix.heardMs), 'the desk heard the caller').toBeGreaterThan(1000);
      await quiet();
      await n.show('end-call', endBtn, async () => { await clearPointer(desk); await endBtn.click(); }, { actAt: 2200, hold: 800 });
      await expect(saveBtn).toBeVisible({ timeout: 30000 });
      await n.show('wrap-call', wrapUp, async () => { await pickOption(desk, wrapUp, 'resolved'); await pause(desk, 900); await clearPointer(desk); await saveBtn.click(); }, { actAt: 1600, hold: 800 });
      await expect(empty).toBeVisible({ timeout: 30000 });
      logWrite(kase.dir, 'one phone call taken and wrapped up as resolved');
    });

    await test.step('close: Offline, then what this does not show', async () => {
      const off = statusButton(desk, 'Offline');
      await n.show('offline-end', off, () => off.click(), { actAt: 2000, hold: 1500 });
      await expect(off).toHaveAttribute('aria-pressed', 'true');
      await expect(desk.getByText('You are offline')).toBeVisible();
      logWrite(kase.dir, 'desk status set to Offline');
      await kase.shot(desk, '07-offline');
      const tail = { title: 'A person takes over', subtitle: 'What this does not show: the customers\' screens, Away with a reason, a supervisor listening in, a verified caller on the offer, a hand-back to the assistant. The voices are synthetic.', tag: 'Demo data' };
      await card(desk, tail, { n, say: ['limits', 'next'], keep: true }); // one end card, each line with its caption; the video ends on it
      await pause(desk, 800);
      saved = await saveCallAudio(desk, kase.dir, 'call-audio-staff'); // last: the mux lays the narrator over this track, so it must span the whole seat
      expect(saved, 'the desk call audio was recorded').toBeGreaterThan(10000);
    });
  } finally {
    n.write();
    if (!saved) await saveCallAudio(desk, kase.dir, 'call-audio-staff').catch(() => {}); // a failed take still keeps its audio
    await saveCallAudio(caller, kase.dir, 'call-audio-caller').catch(() => {}); // the caller side holds every voice, the assistant's too: for review only
    await endCallerChat(declined);
    await endCallerChat(chat);
    await caller.getByRole('button', { name: 'End call', exact: true }).click({ timeout: 2000 }).catch(() => {});
    // status changes are refused during a call or wrap-up: finish them first
    await endBtn.evaluate((el) => el.click(), null, { timeout: 2000 }).catch(() => {});
    if (await saveBtn.isVisible().catch(() => false)) {
      await pickOption(desk, wrapUp, 'resolved').catch(() => {});
      await saveBtn.evaluate((el) => el.click(), null, { timeout: 5000 }).catch(() => {});
      await expect(empty).toBeVisible({ timeout: 15000 }).catch(() => {});
    }
    // DOM clicks: the kept end card covers the page and would take a pointer click. Then prove Offline: a refused toggle fails the take instead of leaving the agent Ready
    if (desk.url().includes('/desk')) {
      await statusButton(desk, 'Offline').evaluate((el) => el.click(), null, { timeout: 5000 });
      await expect(statusButton(desk, 'Offline')).toHaveAttribute('aria-pressed', 'true', { timeout: 15000 });
    }
  }
});
