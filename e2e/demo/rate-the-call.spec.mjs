// Demo rate-the-call: narrated, one seat (customer). A short browser call on "Branch hours and fees": Call us, the assistant's greeting,
// End call, then the feedback form ("How was this call?", 1 to 5, a note) and "Thank you. Your feedback is sent.".
// The form shows only after a call (CallPanel ended branch); a chat that ends shows no form. Storyboard: demos/rate-the-call/README.md.
// The microphone is the audio mixer's silent source (MIXER_INIT): the caller says nothing, so no WAV is needed. The call audio (the greeting)
// is recorded to call-audio.webm for the mux. No caller id, no bank change. Refuses without DEMO_CONFIRM=1. Live only: the customer page has no fixture.
// Run (headed, from e2e/): DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/rate-the-call.spec.mjs
import { test, expect, CALLER } from './lib.mjs';
import { MIXER_INIT, waitAgentTurn, saveCallAudio } from './audio-mixer.mjs';
import { narrator, loadLines } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { pause, demoTag, clearPointer, caption } from './ui.mjs';

const ID = 'rate-the-call';
const NOTE = 'Quick and clear, thank you.';
// Recording layout: the Call us panel alone, large and centred, nothing scrolls, the top band left for the caption. The line list is four columns
// so all eight lines fit without scrolling. A constructed sheet: the page's CSP blocks <style>.
const CALL_SHEET = `
  body{padding-bottom:0!important}
  .skip,.hd,.hero,.ft,.tabs,.strip,#chat{display:none!important}
  #root{zoom:1}
  .wrap{box-sizing:border-box;height:720px;max-width:940px;padding:56px 16px 8px!important;overflow:hidden}
  .panels{grid-template-columns:minmax(0,1fr)!important;margin-top:0}
  #call .lines{grid-template-columns:repeat(4,minmax(0,1fr))}
  #call .lines-q{grid-column:1/-1}
`;
const HINT = 'This note is saved with your feedback. Do not include account numbers, dates of birth or codes.'; // MSG.fb_store
// the call panel lists the browser's virtual test devices: shown as "Test microphone" / "Test speaker" (as chat-becomes-a-call)
const RELABEL = `const fix = () => { if (!document.body) return; const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT); for (let n = w.nextNode(); n; n = w.nextNode()) { const v = n.nodeValue.replace('Fake Default Audio Input', 'Test microphone').replace('Fake Default Audio Output', 'Test speaker'); if (v !== n.nodeValue) n.nodeValue = v; } }; new MutationObserver(fix).observe(document, { childList: true, subtree: true, characterData: true });`;

test(`${ID} a short call, End call, then a rating and a note on the feedback form`, async ({ kase }) => {
  test.setTimeout(6 * 60 * 1000);
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this places a live browser call. Set DEMO_CONFIRM=1.');
  const { page } = await kase.open('customer', { initScript: MIXER_INIT + RELABEL });
  page.setDefaultTimeout(30000); // no action may hang the take past `finally`
  const n = narrator(kase, loadLines(ID), { page, captionPos: { top: 12 }, tailMs: 1100, gap: 0 }); // >= 1.0 s between lines; captions in the top band
  const callPanel = page.getByRole('region', { name: 'Call us' });
  const lineRadio = callPanel.getByRole('radio', { name: /^Branch hours and fees/ }); // label from synapse/customer/routes_table.py LINES
  const lineLabel = callPanel.locator('label', { hasText: /^Branch hours and fees/ });
  let saved = false;
  try {
    await page.goto(CALLER);
    await demoTag(page); // the Demo data tag stays on screen for the whole video
    await page.evaluate((css) => { const sh = new CSSStyleSheet(); sh.replaceSync(css); document.adoptedStyleSheets = [...document.adoptedStyleSheets, sh]; }, CALL_SHEET);
    await page.bringToFront();
    await n.marker(); // the mixer's recorder start: the video and call-audio.json share it

    await test.step('open: the title', async () => {
      await card(page, { title: 'Rate the call', subtitle: 'Synapse Bank and its customers are fictional.', tag: 'Demo data' }, { n, say: 'title' });
    });

    await test.step('1 a short call', async () => {
      await chapterCard(page, n, { num: 1, title: 'A short call', subtitle: 'The customer\'s screen' }, { ms: 2400 });
      await expect(lineRadio, 'the Branch hours and fees line is offered').toBeVisible();
      await n.show('line', lineLabel, () => lineRadio.check(), { actAt: 1500, hold: 1000, pad: 4 });
      await expect(lineRadio).toBeChecked();
      const callBtn = callPanel.getByRole('button', { name: 'Call us' }); // the tab and the h2 share the name: role button
      let pressed = 0;
      await n.show('call', callBtn, async () => { pressed = Date.now(); await callBtn.click(); await clearPointer(page); }, { actAt: 1200, hold: 300 });
      const live = callPanel.locator('.pill', { hasText: 'On a call' });
      await expect(live, 'the call connects').toBeVisible({ timeout: 60000 });
      await caption(page, 'The assistant says hello', { top: 12 }); // the greeting is the sound here: say so on screen
      // the greeting is heard and over (1.5 s quiet); the narrator speaks only after it, so the two never overlap
      await page.waitForFunction((since) => window.__mix.lastLoud > since, pressed, { timeout: 60000, polling: 150 });
      await waitAgentTurn(page, pressed);
      await n.point('greeting', live, { hold: 800 });
      const end = callPanel.getByRole('button', { name: 'End call' });
      await n.show('end-call', end, async () => { await end.click(); await clearPointer(page); }, { actAt: 1200, hold: 300 });
    });

    await test.step('2 rate the call', async () => {
      const endedPill = callPanel.locator('.pill', { hasText: 'Call ended' });
      await expect(endedPill, 'the call ended').toBeVisible({ timeout: 30000 });
      const length = callPanel.getByText(/^Call length \d\d:\d\d\./);
      await expect(length, 'the call length').toBeVisible();
      saved = (await saveCallAudio(page, kase.dir)) > 0; // the call is over: stop the recorder now
      expect.soft(saved, 'the call audio (the greeting) was recorded').toBe(true);
      await n.point('ended', together(endedPill, length), { hold: 1500 });
      await chapterCard(page, n, { num: 2, title: 'Rate the call', subtitle: 'The customer\'s screen' }, { ms: 2400 });
      const rateSet = callPanel.getByRole('group', { name: 'How was this call?' }); // the fieldset and its legend
      await expect(rateSet, 'the feedback form').toBeVisible();
      for (const w of ['Poor', 'Fair', 'Good', 'Very good', 'Excellent']) await expect(rateSet, `the scale names ${w}`).toContainText(w);
      await rateSet.evaluate((el) => el.scrollIntoView({ block: 'center' }));
      await n.point('form', rateSet, { hold: 1500 });
      const five = rateSet.locator('input[name=rate][value="5"]');
      await n.show('rate', rateSet.locator('label', { has: page.locator('input[name=rate][value="5"]') }), () => five.check(), { actAt: 1400, hold: 800, pad: 4 });
      await expect(five, 'rated 5').toBeChecked();
      const note = callPanel.locator('#fbn');
      await n.show('note', note, async () => { await note.click(); await note.pressSequentially(NOTE, { delay: 50 }); }, { hold: 600 });
      await expect(note).toHaveValue(NOTE);
      const hint = callPanel.locator('#fbn-h');
      await expect(hint, 'the note warning').toHaveText(HINT);
      await n.point('hint', hint, { hold: 1500, pad: 4 });
      const send = callPanel.getByRole('button', { name: 'Send feedback' });
      await n.show('send', send, async () => { await send.click(); await clearPointer(page); }, { actAt: 1200, hold: 300 });
      const thanks = callPanel.getByRole('status').filter({ hasText: 'Thank you. Your feedback is sent.' });
      await expect(thanks, 'the feedback was accepted').toBeVisible({ timeout: 30000 });
      await expect(callPanel.getByRole('button', { name: 'Start a new call' })).toBeVisible();
      await kase.shot(page, '01-feedback-sent');
      await n.point('thanks', thanks, { hold: 2000 });
      await card(page, { title: 'Rate the call', subtitle: 'Rated and sent from the customer\'s page.', tag: 'Demo data' }, { n, say: 'close', keep: true });
      await pause(page, 800);
      await caption(page, '');
    });
  } finally {
    if (!saved) await saveCallAudio(page, kase.dir).catch(() => 0); // keep what was heard even on a failed take
    n.write();
  }
});

// several locators as one spotlight target (their bounding box together). Copied from freeze-a-card-in-chat
function together(...locs) {
  return {
    scrollIntoViewIfNeeded: () => locs[0].scrollIntoViewIfNeeded(),
    async boundingBox() {
      const bs = (await Promise.all(locs.map((l) => l.boundingBox()))).filter(Boolean);
      const x = Math.min(...bs.map((b) => b.x)), y = Math.min(...bs.map((b) => b.y));
      return { x, y, width: Math.max(...bs.map((b) => b.x + b.width)) - x, height: Math.max(...bs.map((b) => b.y + b.height)) - y };
    },
  };
}
