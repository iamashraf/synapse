// Demo pin-on-the-keypad, narrated, two seats in turn. Storyboard and owner steps: demos/pin-on-the-keypad/README.md.
// 1 customer (caller page, WAVs as the microphone): the line "Balance and recent activity", Call us, "What is my balance, please?", Bo Demo's
//   (C2002) own Customer ID said by voice three times. He has no voiceprint, so each try is refused: "That didn't match", then
//   "I couldn't verify you by voice." (VOICE_FAILED) and the PIN keypad opens by itself (the agent's synapse.expect=pin attribute).
// 2 customer: the Customer ID and last 4 typed into the pad's password fields, the PIN sent as key presses (no digit button is clicked, so no
//   focus ring or pointer shows a digit), Send PIN, "We have confirmed it is you". The caller says "Done." End call.
// 3 supervisor: the ended call page: Verification strong_verified, Refused attempts (Voice match rows), the give-up line; no ID, PIN or last 4 in the transcript.
// Changes no card and no lock: an unenrolled customer's voice tries move no failure counter (callstate voice_verify); a right PIN resets the PIN count.
// Refuses without DEMO_CONFIRM=1. Live only (no voice fixture). WAVs: DEMO_WAVS (default $DEMO_OUT/wav-voice-bo, scripts/demo_caller_wavs.sh with
// DEMO_PERSONA set to Bo Demo's label): id, done; and the ask DEMO_ASK_WAV (default <DEMO_WAVS>/balance.wav, see the README's Caller lines).
// Persona values (customer id, PIN, last 4) are read at run time from the seeded callers file; never hard-coded or logged.
// Run (headed, from e2e/): DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/pin-on-the-keypad.spec.mjs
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

const ID = 'pin-on-the-keypad';
const REPO = new URL('../..', import.meta.url).pathname;
const CALLERS = process.env.DEMO_CALLERS ?? `${REPO}/.secrets/demo/seed-callers.env`;
const PERSONA = process.env.DEMO_PERSONA ?? 'Bo Demo (DOB check fails)'; // C2002's label in demo_seed.py _PLAN; not enrolled, so no voice matches
const WAVS = process.env.DEMO_WAVS ?? `${ARTIFACTS}/wav-voice-bo`;
const ASK_WAV = process.env.DEMO_ASK_WAV ?? `${WAVS}/balance.wav`;
const LINE = /^Balance and recent activity/;
const MISS = /didn't match|didn't catch/i, FAILED = /couldn't verify you by voice/i; // VOICE_RETRY or REASK_ID, then VOICE_FAILED (lines.py)

test(`${ID} the voice check fails, the PIN goes on the keypad and is never spoken, the caller is verified`, async ({ kase }) => {
  test.setTimeout(15 * 60 * 1000);
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this places a live voice call and spends model calls. Set DEMO_CONFIRM=1.');
  const persona = keypadPersona(readFileSync(CALLERS, 'utf8'), PERSONA);
  const wav = (name) => `${WAVS}/${name}.wav`;
  const missing = [ASK_WAV, wav('id'), wav('done')].filter((f) => !existsSync(f));
  if (missing.length) throw new Error(`missing caller WAVs: ${missing.join(', ')}. See demos/pin-on-the-keypad/README.md, Caller lines`);
  const lines = loadLines(ID);
  const dur = loadDurations(`${kase.dir}/narration`);
  const log = { marker: 0, cues: [] };
  const opts = { dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 };

  const api = await request.newContext();
  const apiCtx = { request: api };
  await signIn(apiCtx, 'supervisor');
  expect(await liveIds(apiCtx, CONSOLE), 'no live call on the stack').toEqual([]);

  const cust = await kase.open('customer', { initScript: MIXER_INIT + COVER + RELABEL });
  const page = cust.page;
  page.setDefaultTimeout(30000);
  const nc = narrator(kase, lines, { page, seat: 'customer', ...opts });
  const call = voiceCall(page, apiCtx, nc, dur);
  const mark = async (p) => { await p.evaluate(() => { document.body.style.paddingBottom = '64px'; }); await demoTag(p); };
  const status = page.getByRole('status', { name: 'Verification status' });
  const callPanel = page.getByRole('region', { name: 'Call us' });
  const lineRadio = page.getByRole('radio', { name: LINE });
  const pad = page.getByRole('group', { name: 'Enter your PIN on this keypad' });
  let s = null, ch = 0, saved = 0;
  try {
    await page.goto(CALLER);
    await page.evaluate(BIG_PILL);
    await mark(page);
    const tab = page.getByRole('tab', { name: 'Call us' });
    if (await tab.isVisible()) await tab.click();
    await expect(callPanel).toBeVisible({ timeout: 30000 });
    await page.bringToFront();
    await nc.marker();

    await test.step('open', async () => {
      await card(page, { title: 'PIN on the keypad', subtitle: 'When the voice check fails, the PIN is typed, never said.', tag: 'Demo data' }, { n: nc, say: 'cold-1' });
      await card(page, { title: 'PIN on the keypad', subtitle: 'Synapse Bank and its customers are fictional.', tag: 'Demo data' }, { n: nc, say: ['title', 'voice'] });
      await expect(status.getByText('Not yet verified')).toBeVisible();
    });

    await test.step('1 the voice check fails', async () => {
      await chapterCard(page, nc, { num: ++ch, title: 'The voice check fails', subtitle: 'The customer\'s screen. Listen to the call.' }, { ms: 2400 });
      await expect(lineRadio, 'the balance line is offered').toBeVisible();
      await nc.show('line', lineRadio.locator('xpath=ancestor::label[1]'), () => lineRadio.check(), { actAt: 1500, hold: 800, pad: 4 });
      const before = await liveIds(apiCtx, CONSOLE);
      const callBtn = callPanel.getByRole('button', { name: 'Call us', exact: true });
      await nc.show('call', callBtn, async () => { await callBtn.click(); await clearPointer(page); }, { actAt: 1200, hold: 300 });
      await expect(callPanel.getByText('On a call').first(), 'the call is live').toBeVisible({ timeout: 60000 });
      call.id = await newLiveCall(apiCtx, CONSOLE, before);
      await call.said(/through to Synapse Bank/i, 0, 'the greeting');
      await call.listen(0, 'greeting');
      const m0 = (await call.transcript()).length;
      await call.say('ask');
      const ask = await mixSay(page, ASK_WAV, 'ask');
      await call.said(/customer\s*I\s*D/i, m0, 'the assistant asks for the Customer ID by voice (ASK_CUSTOMER_ID)');
      await call.listen(ask.end, 'ask');
      await call.say('say-id');
      let failed = false;
      for (let i = 1; i <= 4 && !failed; i++) { // three voice tries per call (MAX_VOICE_ATTEMPTS); an unparsed answer is a miss too
        const m = (await call.transcript()).length;
        const { end } = await mixSay(page, wav('id'), 'id'); // muted in the published audio (--mute-tag id)
        if (i === 1) await nc.clearCaption();
        await call.said(new RegExp(`${MISS.source}|${FAILED.source}`, 'i'), m, `voice try ${i} is refused`);
        failed = FAILED.test(call.agentText(await call.transcript(), m));
        await call.listen(end, `id ${i}`);
        if (i === 1 && !failed) await call.say('no-match');
      }
      expect(failed, 'the voice check gave up and sent the caller to the keypad').toBe(true);
      await expect(status.getByText('Not yet verified'), 'still not verified').toBeVisible();
      await call.say('to-keypad');
    });

    await test.step('2 the PIN on the keypad', async () => {
      await chapterCard(page, nc, { num: ++ch, title: 'The PIN on the keypad', subtitle: 'The customer\'s screen' }, { ms: 2400 });
      await expect(pad, 'the PIN pad opened by itself').toBeVisible({ timeout: 30000 });
      await pad.evaluate((el) => el.scrollIntoView({ block: 'center' }));
      const note = pad.getByText(/^These keys go straight to the bank/);
      await expect(note).toBeVisible();
      await nc.point('pad', together(pad.locator('.row'), note), { hold: 2000 });
      const idField = pad.getByLabel('Customer ID', { exact: true }), last4Field = pad.getByLabel('Last 4 digits of your card', { exact: true });
      for (const f of [idField, last4Field]) await expect(f, 'the pad fields are password fields').toHaveAttribute('type', 'password');
      await nc.show('fields', pad.locator('.fields'), async () => {
        await idField.click(); await idField.pressSequentially(persona.id, { delay: 90 });
        await last4Field.click(); await last4Field.pressSequentially(persona.last4, { delay: 90 });
      }, { hold: 600 });
      const send = pad.getByRole('button', { name: 'Send PIN', exact: true });
      const dots = pad.locator('output.kpd');
      // key presses on the focused Send PIN button reach the pad's keydown handler (ui/Keypad.tsx): no digit button is pressed on camera
      await nc.show('pin', dots, async () => { await send.focus(); await page.keyboard.type(persona.pin, { delay: 250 }); }, { hold: 600 });
      await expect(dots, 'only dots show').toHaveAttribute('aria-label', `${persona.pin.length} digits entered`);
      expect(await dots.innerText(), 'no digit on the pad').not.toMatch(/\d/);
      await nc.show('send', send, async () => { await send.click(); await clearPointer(page); }, { actAt: 600, hold: 300 });
      await expect(pad, 'the pad closes after the PIN').toBeHidden({ timeout: 15000 });
      await expect(page.getByRole('alert').filter({ hasText: 'That PIN did not match' }), 'the PIN was right').toHaveCount(0);
      await expect(status.locator('.pill', { hasText: 'We have confirmed it is you' }), 'the caller page shows the keypad check').toBeVisible({ timeout: 30000 });
      expect(squash(await page.locator('body').innerText()), 'the page shows no PIN').not.toContain(squash(persona.pin));
      await kase.shot(page, '01-verified');
      await status.evaluate((el) => el.scrollIntoView({ block: 'center' }));
      await nc.point('verified', status, { hold: 2000 });
      await call.say('done');
      const m = (await call.transcript()).length;
      const done = await mixSay(page, wav('done'), 'done');
      await call.listen(done.end, 'done');
      expect((await call.transcript()).slice(m).some((x) => x.who === 'agent'), 'the assistant carries on after the keypad').toBe(true);
      const endBtn = callPanel.getByRole('button', { name: 'End call', exact: true });
      await nc.show('end-call', endBtn, async () => { await endBtn.click(); await clearPointer(page); }, { actAt: 1200, hold: 1200 });
      await expect(callPanel.getByText('Call ended').first(), 'the call ended').toBeVisible({ timeout: 30000 });
      await card(page, { title: 'Next: the supervisor\'s view', tag: 'Demo data' }, { ms: 1500, keep: true });
      saved = await saveCallAudio(page, kase.dir, 'call-audio-customer');
      expect(saved, 'the customer audio was recorded').toBeGreaterThan(10000);
    });

    await test.step('3 on the record', async () => {
      const sup = await kase.open('supervisor', { initScript: COVER + MASK_IDS });
      s = sup.page;
      s.setDefaultTimeout(30000);
      await signIn(sup.context, 'supervisor');
      await s.goto(`${CONSOLE}/wall/${call.id}`);
      const turns = s.getByTestId('call-detail-turn');
      await expect(turns.first(), 'the transcript is shown').toBeVisible({ timeout: 30000 });
      await mark(s);
      await s.bringToFront();
      const ns = narrator(kase, lines, { page: s, seat: 'supervisor', ...opts });
      await ns.marker();
      await chapterCard(s, ns, { num: ++ch, title: 'On the record', subtitle: 'The supervisor\'s screen' }, { ms: 2400 });
      const ver = fact(s, 'Verification');
      await expect(ver.dd, 'the call page shows the keypad tier').toContainText('strong_verified', { timeout: 30000 });
      await ns.point('sup-verified', together(ver.dt, ver.dd), { hold: 2000, pad: 2 });
      const refusals = s.getByTestId('call-refusals');
      await expect(refusals, 'the refused attempts panel is shown').toBeVisible({ timeout: 30000 });
      const voice = refusals.locator('[data-testid=call-refusals-row][data-action=voice_verify]');
      await expect(voice.first(), 'the voice tries are refused attempts').toBeVisible({ timeout: 30000 });
      await expect(voice.first()).toContainText('Voice match');
      await refusals.evaluate((el) => { el.style.scrollMarginTop = '120px'; el.scrollIntoView({ block: 'start' }); });
      await kase.shot(s, '02-refusals');
      await ns.point('sup-refused', together(...Array.from({ length: await voice.count() }, (_, i) => voice.nth(i))), { hold: 2500, pad: 1 });
      const flat = squash((await turns.allInnerTexts()).join(' '));
      for (const [what, v] of [['customer id', persona.id], ['PIN', persona.pin], ['last 4 digits', persona.last4]]) expect(flat, `the ${what} is not in the transcript`).not.toContain(squash(v));
      // the voice step stops each ID turn before the framework records it (verify.py raises StopResponse), so the transcript keeps the
      // assistant's lines around the tries and no caller turn for them
      const gaveUp = turns.filter({ hasText: FAILED }).last();
      await expect(gaveUp, 'the give-up line is in the transcript').toBeVisible();
      await gaveUp.evaluate((el) => el.scrollIntoView({ block: 'center' }));
      await ns.point('sup-transcript', gaveUp, { hold: 2500 });
      await card(s, { title: 'PIN on the keypad', subtitle: 'Typed on the page, sent to the bank, never said. The caller\'s voice is synthetic. Try it: GUIDE.md', tag: 'Demo data' }, { n: ns, say: 'close', keep: true });
      await pause(s, 800);
    });
  } finally {
    writeCueLog(kase.dir, log);
    try {
      if (!saved) await saveCallAudio(page, kase.dir, 'call-audio-customer').catch(() => {});
      await page.evaluate(() => { const c = document.getElementById('demo-card'); if (c) c.style.pointerEvents = 'none'; }).catch(() => {});
      await callPanel.getByRole('button', { name: 'End call', exact: true }).click({ timeout: 3000 }).catch(() => {});
    } finally {
      await api.dispose();
    }
  }
});
