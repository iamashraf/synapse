// Demo talk-like-a-person, narrated, two seats in turn. Storyboard and owner steps: demos/talk-like-a-person/README.md.
// 1 customer (caller page, WAVs as the microphone, Main line, nobody verified): a sentence split by a 0.6 s pause, a barge-in over a long answer,
//   two questions in one turn, a change of topic to a lost card. End call.
// 2 supervisor: the ended call page: one caller turn for the paused sentence, "… interrupted" on the cut answer.
// Changes nothing but a call record: no persona, no card, no lock (the caller is never verified). Refuses without DEMO_CONFIRM=1. Live only (no voice fixture).
// Does NOT cover the plan's chapter 5 (verified: "freeze my card, and also a person"): it needs a PIN-verified persona and the freeze confirm (README, Not shown).
// WAVs: DEMO_WAVS (default $DEMO_OUT/wav-turns, `DEMO_SET=turns scripts/demo_caller_wavs.sh`): pause-a, pause-b, long, cut, two, topic.
// Run (headed, from e2e/): DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/talk-like-a-person.spec.mjs
import { existsSync } from 'node:fs';
import { request } from '@playwright/test';
import { test, expect, signIn, CALLER, CONSOLE, ARTIFACTS } from './lib.mjs';
import { MIXER_INIT, say as mixSay, saveCallAudio } from './audio-mixer.mjs';
import { narrator, loadLines, loadDurations, writeCueLog } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { pause, demoTag, clearPointer } from './ui.mjs';
import { liveIds, newLiveCall } from './sv-lib.mjs';
import { COVER, RELABEL, MASK_IDS, BIG_PILL, together, voiceCall } from './cx-voice.mjs';

const ID = 'talk-like-a-person';
const WAVS = process.env.DEMO_WAVS ?? `${ARTIFACTS}/wav-turns`;
const NEED = ['pause-a', 'pause-b', 'long', 'cut', 'two', 'topic'];
const PAUSE_MS = 600; // longer than the 0.5 s of the plan, shorter than the end-of-turn wait; unverified live
const BARGE_AFTER_MS = 2500; // into the long answer
const HOURS = /hour|open|close|weekend|saturday|sunday/i, RATE = /rate|percent|%|apr|interest/i;

test(`${ID} talk like a person: a pause, an interruption, two questions, a change of topic`, async ({ kase }) => {
  test.setTimeout(15 * 60 * 1000);
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this places a live voice call and spends model calls. Set DEMO_CONFIRM=1.');
  const missing = NEED.map((n) => `${WAVS}/${n}.wav`).filter((f) => !existsSync(f));
  if (missing.length) throw new Error(`missing caller WAVs: ${missing.join(', ')}. Run DEMO_SET=turns scripts/demo_caller_wavs.sh first`);
  const wav = (name) => `${WAVS}/${name}.wav`;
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
  const callPanel = page.getByRole('region', { name: 'Call us' });
  const lineRadio = page.getByRole('radio', { name: /^Main line/ });
  const speakText = (t, from) => call.agentText(t, from);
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
      await card(page, { title: 'Talk like a person', subtitle: 'Pauses, interruptions, a change of topic, two questions at once.', tag: 'Demo data' }, { n: nc, say: 'cold-1' });
      await card(page, { title: 'Talk like a person', subtitle: 'Synapse Bank is fictional. The caller\'s voice is synthetic and timed.', tag: 'Demo data' }, { n: nc, say: ['title', 'synthetic'] });
    });

    await test.step('call', async () => {
      await expect(lineRadio, 'the Main line is offered').toBeVisible();
      await lineRadio.check();
      const before = await liveIds(apiCtx, CONSOLE);
      const callBtn = callPanel.getByRole('button', { name: 'Call us', exact: true });
      await nc.show('call', callBtn, async () => { await callBtn.click(); await clearPointer(page); }, { actAt: 1200, hold: 300 });
      await expect(callPanel.getByText('On a call').first(), 'the call is live').toBeVisible({ timeout: 60000 });
      call.id = await newLiveCall(apiCtx, CONSOLE, before);
      await call.said(/through to Synapse Bank/i, 0, 'the greeting');
      await call.listen(0, 'greeting');
      await call.say('greeting');
    });

    // one caller turn: plays the clips `gap` ms apart, then waits for the whole answer
    const turn = async (id, wavs, { gap = 0 } = {}) => {
      let last = null;
      for (const [i, w] of wavs.entries()) { if (i) await pause(page, gap); last = await mixSay(page, wav(w), w); }
      await call.listen(last.end, id);
      return last;
    };

    let m = 0;
    await test.step('1 a pause in the middle of a sentence', async () => {
      await chapterCard(page, nc, { num: ++ch, title: 'A pause mid-sentence', subtitle: 'The customer\'s screen. Listen to the call.' }, { ms: 2400 });
      await call.say('pause-say');
      m = (await call.transcript()).length;
      await turn('pause', ['pause-a', 'pause-b'], { gap: PAUSE_MS });
      const after = (await call.transcript()).slice(m);
      expect.soft(after.filter((x) => x.who === 'caller').length, 'the paused sentence is one caller turn').toBe(1);
      expect.soft(speakText(after, 0), 'one answer, about the hours').toMatch(HOURS);
      await call.say('pause-done');
    });

    await test.step('2 the caller talks over a long answer', async () => {
      await chapterCard(page, nc, { num: ++ch, title: 'Talking over the answer', subtitle: 'The customer\'s screen. Listen to the call.' }, { ms: 2400 });
      await call.say('cut-say');
      const asked = await mixSay(page, wav('long'), 'long');
      // wait for the answer to start, let it run, then play the interruption over it (one evaluate: slowMo delays every Playwright call)
      await page.waitForFunction((since) => window.__mix.lastLoud > since, asked.end, { timeout: 120000, polling: 100 });
      // a filler line can come first, then a lookup: wait for BARGE_AFTER_MS of unbroken speech, not for time after the first sound
      await page.evaluate(() => { window.__talkFrom = 0; });
      await page.waitForFunction((ms) => {
        if (window.__mix.quietMs() >= 600) { window.__talkFrom = 0; return false; }
        window.__talkFrom ||= Date.now();
        return Date.now() - window.__talkFrom >= ms;
      }, BARGE_AFTER_MS, { timeout: 120000, polling: 100 }).catch(() => {});
      const talking = await page.evaluate(() => window.__mix.quietMs() < 600);
      expect(talking, 'the assistant was still speaking when the caller cut in (a short answer proves nothing)').toBe(true);
      const cut = await mixSay(page, wav('cut'), 'cut');
      await call.listen(cut.end, 'cut');
      await call.say('cut-done');
    });

    await test.step('3 two questions in one turn', async () => {
      await chapterCard(page, nc, { num: ++ch, title: 'Two questions at once', subtitle: 'The customer\'s screen. Listen to the call.' }, { ms: 2400 });
      await call.say('two-say');
      m = (await call.transcript()).length;
      await turn('two', ['two']);
      const reply = speakText(await call.transcript(), m);
      expect.soft(reply, 'the reply covers the hours').toMatch(HOURS);
      expect.soft(reply, 'the reply covers the loan rate').toMatch(RATE);
      await call.say('two-done');
    });

    await test.step('4 a change of topic', async () => {
      await chapterCard(page, nc, { num: ++ch, title: 'A change of topic', subtitle: 'The customer\'s screen. Listen to the call.' }, { ms: 2400 });
      await call.say('topic-say');
      m = (await call.transcript()).length;
      await turn('topic', ['topic']);
      expect.soft(speakText(await call.transcript(), m), 'the reply follows the lost card').toMatch(/card/i);
      await call.say('topic-done');
      const endBtn = callPanel.getByRole('button', { name: 'End call', exact: true });
      await nc.show('end-call', endBtn, async () => { await endBtn.click(); await clearPointer(page); }, { actAt: 1200, hold: 1200 });
      await expect(callPanel.getByText('Call ended').first(), 'the call ended').toBeVisible({ timeout: 30000 });
      await card(page, { title: 'Next: the supervisor\'s view', tag: 'Demo data' }, { ms: 1500, keep: true });
      saved = await saveCallAudio(page, kase.dir, 'call-audio-customer');
      expect.soft(saved, 'the customer audio was recorded').toBeGreaterThan(10000);
    });

    await test.step('5 on the record', async () => {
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
      await chapterCard(s, ns, { num: ++ch, title: 'On the record', subtitle: 'The supervisor\'s screen' }, { say: 'sup-open' });
      const cutMark = s.getByTestId('call-detail-turn-cut').first();
      await expect.soft(cutMark, 'the cut-off answer is marked').toHaveText('Stopped here: the caller spoke', { timeout: 30000 });
      if (await cutMark.isVisible()) {
        await cutMark.evaluate((el) => el.scrollIntoView({ block: 'center' }));
        await ns.point('sup-cut', cutMark.locator('xpath=ancestor::li[1]'), { hold: 2500 });
      }
      const paused = turns.filter({ hasText: /ask about/i }).filter({ hasText: /opening hours/i }).first();
      await expect.soft(paused, 'the paused sentence is one turn').toBeVisible({ timeout: 15000 });
      if (await paused.isVisible()) {
        await paused.evaluate((el) => el.scrollIntoView({ block: 'center' }));
        await ns.point('sup-pause', together(paused), { hold: 2500 });
      }
      await card(s, { title: 'Talk like a person', subtitle: 'The caller\'s voice is synthetic and timed. Try it: GUIDE.md', tag: 'Demo data' }, { n: ns, say: 'close', keep: true });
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
