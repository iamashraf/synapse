// Demo lost-card-by-voice, narrated, two seats in turn. Storyboard and owner steps: demos/lost-card-by-voice/README.md.
// 1 customer (caller page, WAVs as the microphone): the line "Lost or stolen card", Call us, "Hi, I lost my debit card.", the Customer ID said by
//   voice (the enrolled synthetic voice), "We have confirmed it is you.", the pill "Partly verified".
// 2 customer: the freeze read-back "I'll freeze your debit card. Shall I go ahead?" (not interruptible, synapse/workers/confirm.py). A "Yes." is
//   played while it is still speaking: code drops it (no confirm_freeze row). After the question, "Yes, freeze it.": the card is frozen. End call.
// 3 supervisor: the ended call page: Verification voice_verified, the transcript (one yes after the read-back), Account actions (three rows Done).
// FREEZES Ana Demo's (C2001) debit card: the bank has no unfreeze. Owner reseed after (demos/reseed-demo-callers.md). Refuses without DEMO_CONFIRM=1.
// Live only: the caller page has no fixture for a voice call. WAVs: DEMO_WAVS (default $DEMO_OUT/wav-voice, scripts/demo_caller_wavs.sh): lost, freeze,
// yes, yes-freeze, id. Persona values (customer id, last 4) are read at run time from the seeded callers file; never hard-coded or logged.
// Run (headed, from e2e/): DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/lost-card-by-voice.spec.mjs
import { readFileSync, existsSync } from 'node:fs';
import { request } from '@playwright/test';
import { test, expect, signIn, CALLER, CONSOLE, ARTIFACTS } from './lib.mjs';
import { MIXER_INIT, say as mixSay, saveCallAudio } from './audio-mixer.mjs';
import { keypadPersona } from './persona.mjs';
import { narrator, loadLines, loadDurations, writeCueLog } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { pause, demoTag, clearPointer } from './ui.mjs';
import { liveIds, newLiveCall } from './sv-lib.mjs';
import { COVER, RELABEL, MASK_IDS, BIG_PILL, squash, together, fact, voiceCall } from './cx-voice.mjs';

const ID = 'lost-card-by-voice';
const REPO = new URL('../..', import.meta.url).pathname;
const CALLERS = process.env.DEMO_CALLERS ?? `${REPO}/.secrets/demo/seed-callers.env`;
const PERSONA = process.env.DEMO_PERSONA ?? 'Ana Demo'; // C2001, the only enrolled caller
const WAVS = process.env.DEMO_WAVS ?? `${ARTIFACTS}/wav-voice`;
const NEED = ['lost', 'freeze', 'yes', 'yes-freeze', 'id'];
const LINE = /^Lost or stolen card/;
const READBACK = /I'll freeze your [\s\S]*Shall I go ahead\?/i; // lines.readback(): "debit card" with no digits after a voice match (call-state masks the last 4)
const ANSWER_WAIT_S = 20; // confirm.py WAIT_SECONDS: the caller must answer this soon after the read-back ends

test(`${ID} lost card by voice: voiceprint, a yes over the read-back is dropped, the yes after it freezes the card`, async ({ kase }) => {
  test.setTimeout(15 * 60 * 1000);
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this places a live voice call, spends model calls and FREEZES a demo card (no unfreeze). Set DEMO_CONFIRM=1.');
  const persona = keypadPersona(readFileSync(CALLERS, 'utf8'), PERSONA);
  const missing = NEED.map((n) => `${WAVS}/${n}.wav`).filter((f) => !existsSync(f));
  if (missing.length) throw new Error(`missing caller WAVs: ${missing.join(', ')}. Run scripts/demo_caller_wavs.sh first`);
  const wav = (name) => `${WAVS}/${name}.wav`;
  const lines = loadLines(ID);
  const dur = loadDurations(`${kase.dir}/narration`);
  const tail = 1.5;
  // between the read-back's end and the real yes two lines are spoken: they must end well inside the answer window
  const between = ['early-heard', 'real-yes'].reduce((t, id) => t + dur[id] + tail, 2);
  if (between > ANSWER_WAIT_S - 5) throw new Error(`the lines after the read-back need ${between.toFixed(1)} s; the caller must answer within ${ANSWER_WAIT_S} s: shorten them`);
  const log = { marker: 0, cues: [] };
  const opts = { dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 };

  const api = await request.newContext(); // the console API as supervisor: call ids, transcripts and actions, never shown or logged
  const apiCtx = { request: api };
  await signIn(apiCtx, 'supervisor');
  expect(await liveIds(apiCtx, CONSOLE), 'no live call on the stack').toEqual([]);

  const cust = await kase.open('customer', { initScript: MIXER_INIT + COVER + RELABEL });
  const page = cust.page;
  page.setDefaultTimeout(30000);
  const nc = narrator(kase, lines, { page, seat: 'customer', ...opts });
  const call = voiceCall(page, apiCtx, nc, dur);
  const mark = async (p) => { await p.evaluate(() => { document.body.style.paddingBottom = '64px'; }); await demoTag(p); };
  const centre = (loc) => loc.evaluate((el) => el.scrollIntoView({ block: 'center' }));
  const status = page.getByRole('status', { name: 'Verification status' });
  const callPanel = page.getByRole('region', { name: 'Call us' });
  const lineRadio = page.getByRole('radio', { name: LINE });
  let s = null, ch = 0, saved = 0;
  try {
    await page.goto(CALLER);
    await page.evaluate(BIG_PILL);
    await mark(page);
    const tab = page.getByRole('tab', { name: 'Call us' }); // tabs exist only on narrow viewports; at 1280 both panels show
    if (await tab.isVisible()) await tab.click();
    await expect(callPanel).toBeVisible({ timeout: 30000 });
    await page.bringToFront();
    await nc.marker();

    await test.step('open', async () => {
      await card(page, { title: 'Report a lost card by voice', subtitle: 'Proved by voice. The card is frozen only after a clear yes.', tag: 'Demo data' }, { n: nc, say: 'cold-1' });
      await card(page, { title: 'Lost card by voice', subtitle: 'Synapse Bank and its customers are fictional.', tag: 'Demo data' }, { n: nc, say: ['title', 'voice'] });
      await expect(status.getByText('Not yet verified')).toBeVisible();
    });

    let m0 = 0;
    await test.step('1 call and prove who you are', async () => {
      await chapterCard(page, nc, { num: ++ch, title: 'Call and prove who you are', subtitle: 'The customer\'s screen' }, { ms: 2400 });
      await expect(lineRadio, 'the lost card line is offered').toBeVisible();
      await nc.show('line', page.locator('label', { has: lineRadio }), () => lineRadio.check(), { actAt: 1500, hold: 800, pad: 4 });
      await expect(lineRadio).toBeChecked();
      const before = await liveIds(apiCtx, CONSOLE);
      const callBtn = callPanel.getByRole('button', { name: 'Call us', exact: true });
      await nc.show('call', callBtn, async () => { await callBtn.click(); await clearPointer(page); }, { actAt: 1200, hold: 300 });
      await expect(callPanel.getByText('On a call').first(), 'the call is live').toBeVisible({ timeout: 60000 });
      call.id = await newLiveCall(apiCtx, CONSOLE, before);
      await call.said(/through to Synapse Bank/i, 0, 'the greeting');
      await call.listen(0, 'greeting');
      await call.say('greeting');
      m0 = (await call.transcript()).length;
      await call.say('lost');
      const lost = await mixSay(page, wav('lost'), 'lost');
      await call.said(/customer\s*I\s*D/i, m0, 'the assistant asks for the Customer ID by voice (ASK_CUSTOMER_ID)');
      await call.listen(lost.end, 'lost');
      await call.say('ask-id');
      await call.say('say-id');
      const m1 = (await call.transcript()).length;
      const { end } = await mixSay(page, wav('id'), 'id'); // tagged "id": muted in the published audio (--mute-tag id)
      await nc.clearCaption();
      await call.listen(end, 'id');
      await call.said(/confirmed it is you/i, m1, 'the voice matched the enrolled voiceprint (VOICE_OK_AS_STRONG)');
      await expect(page.getByRole('group', { name: 'Enter your PIN on this keypad' }), 'no keypad on a voice match').toBeHidden();
      await expect(status.locator('.pill', { hasText: 'Partly verified' }), 'the caller page shows the voice match').toBeVisible({ timeout: 30000 });
      await expect(page.getByText(/^Your voice matches\./)).toBeVisible();
      expect(squash(await page.locator('body').innerText()), 'the caller page does not show the spoken ID').not.toContain(squash(persona.id));
      await kase.shot(page, '01-partly-verified');
      await centre(status);
      await call.point('partly', status.locator('xpath=..'), { hold: 2000 });
    });

    let rbEnd = 0;
    await test.step('2 read back first', async () => {
      await chapterCard(page, nc, { num: ++ch, title: 'Read back first', subtitle: 'The customer\'s screen. Listen to the call.' }, { ms: 2400 });
      // the front door hands over to the lost-card team; its agent either asks the freeze at once or asks first, then "Please freeze my debit card."
      const confirmStep = async (ms) => expect.poll(async () => (await call.record()).step_type, { timeout: ms, intervals: [500] }).toBe('confirm').then(() => true, () => false);
      if (!(await confirmStep(45000))) {
        await call.say('freeze');
        await mixSay(page, wav('freeze'), 'freeze');
        expect(await confirmStep(60000), 'the freeze is asked for (the call is on the confirm step)').toBe(true);
      }
      expect((await call.actions()).map((a) => a.action), 'nothing confirmed yet').not.toContain('confirm_freeze');
      const t = Date.now();
      await page.waitForFunction((since) => window.__mix.lastLoud > since, t - 300, { timeout: 15000, polling: 50 }); // the read-back is playing
      await pause(page, 600);
      const early = await mixSay(page, wav('yes'), 'early-yes'); // "Yes." while the question still plays
      const stillTalking = await page.evaluate(() => window.__mix.quietMs() < 400);
      console.log(`early yes played ${early.start - t} to ${early.end - t} ms after the read-back began; assistant still speaking at its end: ${stillTalking}`);
      expect(stillTalking, 'the early yes ended while the read-back was still playing (otherwise it proves nothing)').toBe(true);
      await page.waitForFunction(() => window.__mix.quietMs() >= 1200, null, { timeout: 30000, polling: 100 });
      rbEnd = Date.now();
      await pause(page, 1500); // the answer window's 1.0 s endpointing plus margin: an accepted yes would have acted by now
      const tr = await call.transcript();
      const at = tr.findLastIndex((x) => x.who === 'agent' && READBACK.test(x.text));
      expect(at, 'the full read-back is in the transcript').toBeGreaterThanOrEqual(0);
      expect(tr.slice(at + 1).filter((x) => x.who === 'caller'), 'the yes spoken over the question is not taken as an answer').toEqual([]);
      expect((await call.actions()).map((a) => a.action), 'no confirmation from the early yes').not.toContain('confirm_freeze');
      await nc.say('early-heard');
      await nc.say('real-yes');
      expect(Date.now() - rbEnd, 'the real yes is inside the answer window').toBeLessThan((ANSWER_WAIT_S - 3) * 1000);
      const m2 = (await call.transcript()).length;
      const yes = await mixSay(page, wav('yes-freeze'), 'yes');
      await call.said(/is now frozen|already frozen|haven't frozen|couldn't freeze|can't tell/i, m2, 'the freeze outcome', 60000);
      const outcome = call.agentText(await call.transcript(), m2);
      expect(outcome, 'reseed needed: the card was frozen by an earlier take').not.toMatch(/already frozen/i);
      expect(outcome, 'the card is frozen').toMatch(/is now frozen/i);
      await call.listen(yes.end, 'yes');
      const done = await call.actions();
      for (const a of ['request_freeze', 'confirm_freeze', 'freeze_card']) expect(done.some((x) => x.action === a && x.outcome === 'done'), `${a} is done`).toBe(true);
      await call.say('frozen');
      const endBtn = callPanel.getByRole('button', { name: 'End call', exact: true });
      await nc.show('end-call', endBtn, async () => { await endBtn.click(); await clearPointer(page); }, { actAt: 1200, hold: 1200 });
      await expect(callPanel.getByText('Call ended').first(), 'the call ended').toBeVisible({ timeout: 30000 });
      await card(page, { title: 'Next: the supervisor\'s view', tag: 'Demo data' }, { ms: 1500, keep: true }); // a still end: the seat ends here
      saved = await saveCallAudio(page, kase.dir, 'call-audio-customer');
      expect(saved, 'the customer audio was recorded').toBeGreaterThan(10000);
    });

    await test.step('3 on the record', async () => {
      const sup = await kase.open('supervisor', { initScript: COVER + MASK_IDS });
      s = sup.page;
      s.setDefaultTimeout(30000);
      await signIn(sup.context, 'supervisor');
      await s.goto(`${CONSOLE}/wall/${call.id}`); // an ended call: opened by its address (as it-remembers-you)
      const turns = s.getByTestId('call-detail-turn');
      await expect(turns.first(), 'the transcript is shown').toBeVisible({ timeout: 30000 });
      await mark(s);
      await s.bringToFront();
      const ns = narrator(kase, lines, { page: s, seat: 'supervisor', ...opts });
      await ns.marker();
      await chapterCard(s, ns, { num: ++ch, title: 'On the record', subtitle: 'The supervisor\'s screen' }, { ms: 2400 });
      const ver = fact(s, 'Verification');
      await expect(ver.dd, 'the call page shows the voice tier').toContainText('voice_verified', { timeout: 30000 });
      await ns.point('sup-verified', together(ver.dt, ver.dd), { hold: 2000, pad: 2 });
      const all = await turns.allInnerTexts();
      const flat = squash(all.join(' '));
      for (const [what, v] of [['customer id', persona.id], ['last 4 digits', persona.last4]]) expect(flat, `the ${what} is not in the transcript`).not.toContain(squash(v));
      const rb = turns.filter({ hasText: READBACK }).last();
      await expect(rb, 'the read-back turn').toBeVisible();
      const yesTurn = turns.filter({ hasText: /\byes\b[\s\S]*freeze/i }).last(); // speech-to-text of "Yes, freeze it."
      await expect(yesTurn, 'the one yes after the read-back').toBeVisible();
      await rb.evaluate((el) => el.scrollIntoView({ block: 'center' }));
      await ns.point('sup-transcript', together(rb, yesTurn), { hold: 2500 });
      const actions = s.getByTestId('call-actions');
      await expect(actions, 'the actions panel is shown').toBeVisible({ timeout: 30000 });
      const rows = ['request_freeze', 'confirm_freeze', 'freeze_card'].map((a) => actions.locator(`[data-testid=call-actions-row][data-action=${a}][data-outcome=done]`).first());
      for (const r of rows) await expect(r).toBeVisible();
      await actions.evaluate((el) => { el.style.scrollMarginTop = '120px'; el.scrollIntoView({ block: 'start' }); });
      await kase.shot(s, '02-call-actions');
      await ns.point('sup-actions', together(...rows), { hold: 3000, pad: 1 });
      await card(s, { title: 'Lost card by voice', subtitle: 'A yes counts only after the whole question. The caller\'s voice is synthetic. Try it: GUIDE.md', tag: 'Demo data' }, { n: ns, say: 'close', keep: true });
      await pause(s, 800);
    });
  } finally {
    writeCueLog(kase.dir, log);
    try {
      if (!saved) await saveCallAudio(page, kase.dir, 'call-audio-customer').catch(() => {}); // a failed take keeps its audio
      await page.evaluate(() => { const c = document.getElementById('demo-card'); if (c) c.style.pointerEvents = 'none'; }).catch(() => {});
      await callPanel.getByRole('button', { name: 'End call', exact: true }).click({ timeout: 3000 }).catch(() => {}); // no live call is left behind
    } finally {
      await api.dispose();
    }
  }
});
