// Demo forget-my-voice, narrated, one seat. Storyboard and owner steps: demos/forget-my-voice/README.md.
// The customer verifies in chat (Customer ID, date of birth, the demo phone's code: strong_verified), then the page's "Your voice" section
// (features/privacy/ForgetVoice.tsx): "Forget my voice...", the dialog "Delete your voice?", "Delete my voice", "Your voice has been deleted."
// The section renders only when the chat stream carries voice_status, which needs SYNAPSE_VOICE_ENROL=1 on call-state (an OWNER step, off on
// the demo stack). The button needs strong_verified for real (specialists MIN_TIER forget_voiceprint: SYNAPSE_VOICE_AS_STRONG does not count).
// DELETES Ana Demo's (C2001) voiceprint and consent: run it last in the cycle; the reseed re-enrols her. Refuses without DEMO_CONFIRM=1. Live only.
// Persona values are read at run time from the seeded callers file; nothing is hard-coded or logged. The one-time code is blurred in every frame.
// Run (headed, from e2e/): DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/forget-my-voice.spec.mjs
import { readFileSync } from 'node:fs';
import { test, expect, CALLER } from './lib.mjs';
import { narrator, loadLines, writeCueLog } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { pause, demoTag, clearPointer } from './ui.mjs';
import { endCallerChat } from './desk-common.mjs';
import { BIG_PILL } from './cx-voice.mjs';

const ID = 'forget-my-voice';
const REPO = new URL('../..', import.meta.url).pathname;
const CALLERS = process.env.DEMO_CALLERS ?? `${REPO}/.secrets/demo/seed-callers.env`;
const PERSONA = process.env.DEMO_PERSONA ?? 'Ana Demo'; // C2001, the only enrolled caller
const ASK = 'What is my balance? I can confirm who I am.'; // opens the private Customer ID field on the balance line (everyday-requests rehearsal 1)
const DONE = 'Your voice has been deleted. Next time we will ask the usual questions instead.';

// seed-callers.env rows are `key<TAB>name<TAB>value`; returns the persona's id and date of birth (never printed)
function personaFrom(text, name) {
  const v = {};
  for (const line of text.split('\n')) {
    const [key, who, value] = line.split('\t');
    if (who === name && value) v[key] ??= value.trim();
  }
  if (!v['customer-id'] || !v.dob) throw new Error(`persona "${name}" has no customer-id and dob in the callers file`);
  return { id: v['customer-id'], dob: v.dob };
}
// the one-time code is blurred the moment it enters the DOM, so no frame shows it
const BLUR_CODE = `new MutationObserver(() => { for (const el of document.querySelectorAll('.phone .code')) if (el.style.filter !== 'blur(8px)') el.style.filter = 'blur(8px)'; }).observe(document, { childList: true, subtree: true });`;

test(`${ID} a strong-verified customer deletes their voiceprint and consent from the chat page`, async ({ kase }) => {
  test.setTimeout(10 * 60 * 1000);
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this spends model calls and DELETES Ana Demo\'s voiceprint (the reseed re-enrols it). Set DEMO_CONFIRM=1.');
  const persona = personaFrom(readFileSync(CALLERS, 'utf8'), PERSONA);
  const lines = loadLines(ID);
  const log = { marker: 0, cues: [] };
  const { page } = await kase.open('customer', { initScript: BLUR_CODE });
  page.setDefaultTimeout(30000);
  const nc = narrator(kase, lines, { page, seat: 'customer', dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 });
  const chat = page.getByRole('region', { name: 'Chat with us' });
  const status = page.getByRole('status', { name: 'Verification status' });
  const bots = page.locator('.msg.bot .b'), typing = page.locator('.typing');
  const composer = page.locator('#msg').locator('xpath=ancestor::*[contains(@class,"comp")][1]');
  const secretForm = page.locator('#secret').locator('xpath=ancestor::*[contains(@class,"comp")][1]');
  const lineRadio = page.getByRole('radio', { name: /^Balance and recent activity/ });
  const field = (label) => expect(page.getByLabel(label, { exact: true }), `the ${label} field appears`).toBeVisible({ timeout: 120000 });
  const secret = async (text) => { await page.locator('#secret').click(); await page.locator('#secret').pressSequentially(text, { delay: 60 }); await page.keyboard.press('Enter'); };
  const settle = async () => { // typing dots gone and no new agent message for 1 s
    let seen = -1;
    for (;;) {
      await expect(typing).toHaveCount(0, { timeout: 120000 });
      const c = await bots.count();
      if (c === seen) return;
      seen = c;
      await pause(page, 1000);
    }
  };
  try {
    await page.goto(CALLER);
    await page.evaluate(BIG_PILL);
    await page.evaluate(() => { document.body.style.paddingBottom = '64px'; });
    await demoTag(page);
    const tab = page.getByRole('tab', { name: 'Chat with us' });
    if (await tab.isVisible()) await tab.click();
    await expect(chat).toBeVisible({ timeout: 30000 });
    await page.bringToFront();
    await nc.marker();

    await test.step('open', async () => {
      await card(page, { title: 'Forget my voice', subtitle: 'A customer deletes their voice profile in two clicks.', tag: 'Demo data' }, { n: nc, say: 'cold-1' });
      await card(page, { title: 'Forget my voice', subtitle: 'Synapse Bank and its customers are fictional.', tag: 'Demo data' }, { n: nc, say: 'title' });
      await expect(status.getByText('Not yet verified')).toBeVisible();
      await expect(page.locator('#priv'), 'no voice section before the caller is known').toHaveCount(0);
    });

    await test.step('1 prove who you are', async () => {
      await chapterCard(page, nc, { num: 1, title: 'Prove who you are', subtitle: 'The customer\'s screen' }, { ms: 2400 });
      await nc.show('line', lineRadio.locator('xpath=ancestor::label[1]'), () => lineRadio.check(), { actAt: 1500, hold: 800, pad: 4 }); // the radio also sets the chat's line
      await nc.show('ask', composer, async () => { await page.locator('#msg').click(); await page.locator('#msg').pressSequentially(ASK, { delay: 50 }); }, { hold: 400 });
      await page.keyboard.press('Enter');
      await expect(chat.locator('.msg.me .b').first()).toHaveText(ASK);
      await field('Customer ID');
      await settle();
      await nc.point('verify', secretForm, { hold: 800 }); // one line for the three checks; the entries below are not narrated one by one
      await secret(persona.id);
      await field('Date of birth');
      await settle();
      await secret(persona.dob);
      const phone = page.getByRole('group', { name: /^Demo phone/ });
      await expect(phone, 'the demo phone panel is missing: the customer bundle must be the STACK_DEMO=1 build').toBeVisible({ timeout: 120000 });
      const code = page.locator('.phone .code');
      await expect(code).toBeVisible({ timeout: 120000 });
      expect(await code.evaluate((el) => el.style.filter), 'the code is blurred').toBe('blur(8px)');
      await nc.point('phone', phone, { hold: 1200 });
      await field('One-time code');
      await secret((await code.innerText()).trim());
      await expect(status.getByText('We have confirmed it is you'), 'strong_verified in chat').toBeVisible({ timeout: 120000 });
      for (const v2 of [persona.id, persona.dob]) await expect(page.locator('.msg', { hasText: v2 }), 'no secret in the chat').toHaveCount(0);
      await status.evaluate((el) => el.scrollIntoView({ block: 'center' }));
      await nc.point('verified', status, { hold: 2000 });
      await settle(); // the assistant may go on to the balance: not narrated
    });

    await test.step('2 forget my voice', async () => {
      await chapterCard(page, nc, { num: 2, title: 'Forget my voice', subtitle: 'The customer\'s screen' }, { ms: 2400 });
      const priv = page.locator('#priv');
      if (!(await priv.waitFor({ timeout: 30000 }).then(() => true, () => false))) throw new Error('no "Your voice" section: call-state needs SYNAPSE_VOICE_ENROL=1 (owner step, README)');
      await expect(priv.getByText('Voice recognition is off.'), 'C2001 has no voiceprint: reseed to re-enrol her').toHaveCount(0);
      const forget = priv.getByRole('button', { name: /^Forget my voice/ });
      await expect(forget, 'the button is enabled for a strong-verified caller').not.toHaveAttribute('aria-disabled', 'true', { timeout: 15000 });
      await priv.evaluate((el) => el.scrollIntoView({ block: 'center' }));
      await nc.point('section', priv, { hold: 1500 });
      await nc.show('forget', forget, async () => { await forget.click(); await clearPointer(page); }, { actAt: 1500, hold: 300 });
      const dialog = page.getByRole('dialog', { name: 'Delete your voice?' });
      await expect(dialog).toBeVisible();
      await expect(dialog.getByText('This cannot be undone.', { exact: false })).toBeVisible();
      await nc.point('dialog', dialog, { hold: 1500 });
      const del = dialog.getByRole('button', { name: 'Delete my voice' });
      await nc.show('delete', del, async () => { await del.click(); await clearPointer(page); }, { actAt: 900, hold: 300 });
      await expect(dialog, 'the dialog closes only after the server said yes').toBeHidden({ timeout: 30000 });
      const done = priv.getByRole('status').filter({ hasText: DONE });
      await expect(done, 'the deletion is confirmed').toBeVisible({ timeout: 30000 });
      await expect(forget, 'the button is gone').toHaveCount(0);
      await kase.shot(page, '01-deleted');
      await nc.point('deleted', done, { hold: 2500 });
      const endBtn = chat.locator('header').getByRole('button', { name: 'End chat', exact: true });
      await nc.show('end-chat', endBtn, async () => {
        await endBtn.click();
        await clearPointer(page);
        await page.getByRole('alert').filter({ hasText: 'End this chat?' }).getByRole('button', { name: 'End chat' }).click();
      }, { hold: 1200 });
      await expect(page.getByText('Chat ended')).toBeVisible({ timeout: 30000 });
      await card(page, { title: 'Forget my voice', subtitle: 'Deleted on request, after a full check. Try it: GUIDE.md', tag: 'Demo data' }, { n: nc, say: 'close', keep: true });
      await pause(page, 800);
    });
  } finally {
    writeCueLog(kase.dir, log);
    await page.evaluate(() => { const c = document.getElementById('demo-card'); if (c) c.style.pointerEvents = 'none'; }).catch(() => {});
    await endCallerChat(page); // no live chat is left behind
  }
});
