// Demo replace-a-card: narrated, two seats. On the line "Replace a card" the customer verifies in chat (ID, date of birth, one-time code),
// hears the order read back, says yes, and a replacement is ordered. Asked again, the answer is "already ordered". The supervisor then reads
// Account actions: three Done rows and one order only. Storyboard: demos/replace-a-card/README.md. Built on freeze-a-card-in-chat.spec.mjs.
// ORDERS a replacement for the persona's debit card (one-way: one card_orders row; a reseed clears it for C2001 to C2003 only).
// Persona: Eli Demo (C2005), a fresh caller (`scripts/demo_reseed.sh add-callers`). Refuses without DEMO_CONFIRM=1.
// Run (headed, from e2e/): DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/replace-a-card.spec.mjs
// Dry run offline: DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 runs the supervisor chapter only, on a fixture call (the customer page is never opened).
// Persona values are read at run time from the seeded callers file; nothing is hard-coded or logged.
import { readFileSync } from 'node:fs';
import { test, expect, signIn, useRole, CALLER, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk, stopBeforeYes } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { pause, demoTag, clearPointer, caption, callerView } from './ui.mjs';

const ID = 'replace-a-card';
const REPO = new URL('../..', import.meta.url).pathname;
const CALLERS = process.env.DEMO_CALLERS ?? `${REPO}/.secrets/demo/seed-callers.env`;
const PERSONA = process.env.DEMO_PERSONA ?? 'Eli Demo'; // C2005, one debit card (plan CX02)
const ASK = 'I need a replacement for my debit card.';
const YES = 'Yes, please.'; // answer() in synapse/workers/common.py: "order" or "replacement" after the yes would make it unclear
const AGAIN = 'Please order another replacement for my debit card.';
// lines.order_readback / order_done (the voice wording, also used in chat: lost_card._order calls the module, not deps.lines); the last four are masked on the page
const READBACK = /I'll order a replacement for your debit card[\s\S]*Shall I go ahead\?\s*$/i;

// seed-callers.env rows are `key<TAB>name<TAB>value`; returns the persona's id and date of birth (never printed). Copied from freeze-a-card-in-chat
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

// call ids and trace ids on the supervisor page are cut to dots plus their last 4 characters from the first frame (as freeze-a-card-in-chat)
const BLUR_IDS = `const mask = (t) => t.replace(/[0-9a-f]{12,}/g, (m) => '••••••••' + m.slice(-4));
const run = () => {
  if (!document.body) return;
  const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n = w.nextNode(); n; n = w.nextNode()) { const m = mask(n.nodeValue); if (m !== n.nodeValue) n.nodeValue = m; }
  for (const el of document.querySelectorAll('h1, h2, h3, span, div, td, a')) {
    if ([...el.childNodes].some((c) => c.nodeType !== 3) || !/^\\s*Call [0-9a-f]{4}\\s*$/.test(el.textContent)) continue;
    const last = el.lastChild; last.nodeValue = last.nodeValue.replace(/[0-9a-f]{4}(\\s*)$/, '••••$1');
  }
};
new MutationObserver(run).observe(document, { childList: true, subtree: true, characterData: true });`;

// several locators as one spotlight target (their bounding box together)
const together = (...locs) => ({
  scrollIntoViewIfNeeded: () => locs[0].scrollIntoViewIfNeeded(),
  async boundingBox() {
    const bs = (await Promise.all(locs.map((l) => l.boundingBox()))).filter(Boolean);
    const x = Math.min(...bs.map((b) => b.x)), y = Math.min(...bs.map((b) => b.y));
    return { x, y, width: Math.max(...bs.map((b) => b.x + b.width)) - x, height: Math.max(...bs.map((b) => b.y + b.height)) - y };
  },
});

// the status pill is 12 px at zoom 1. A constructed sheet: the customer page's CSP blocks a <style> tag
const BIG_PILL = () => { const sh = new CSSStyleSheet(); sh.replaceSync('.pill{zoom:1.2}'); document.adoptedStyleSheets = [...document.adoptedStyleSheets, sh]; };

test(`${ID} verify in chat, read-back, yes, replacement ordered, asked again: already ordered; the supervisor reads the actions`, async ({ kase }) => {
  test.setTimeout(12 * 60 * 1000);
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this spends model calls and orders a replacement for a demo card (one-way). Set DEMO_CONFIRM=1.');
  const persona = FIXTURES ? null : personaFrom(readFileSync(CALLERS, 'utf8'), PERSONA);
  const lines = loadLines(ID);
  const log = { marker: 0, cues: [] };
  const opts = { dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 }; // >= 1.0 s between lines; captions in the top band

  // the customer page is opened only on a live run: a fixture run must never reach it (it would order a card)
  const { page } = FIXTURES ? { page: null } : await kase.open('customer', { initScript: BLUR_CODE });
  const sup = await kase.open('supervisor', { initScript: BLUR_IDS });
  const s = sup.page;
  const nc = FIXTURES ? null : narrator(kase, lines, { page, seat: 'customer', ...opts });
  const ns = narrator(kase, lines, { page: s, seat: 'supervisor', ...opts });
  const mark = async (p) => { await p.evaluate(() => { document.body.style.paddingBottom = '64px'; }); await demoTag(p); }; // the Demo data tag stays on screen for the whole video

  try {
    await signIn(sup.context, 'supervisor');
    await s.goto(`${CONSOLE}/wall`); // open before the chat starts: the wall lists an ended call only if it was open while the call was live
    await useRole(s, 'supervisor');
    await mark(s);

    if (!FIXTURES) {
      const bots = page.locator('.msg.bot .b');
      const typing = page.locator('.typing');
      const composer = page.locator('#msg').locator('xpath=ancestor::*[contains(@class,"comp")][1]');
      const secretForm = page.locator('#secret').locator('xpath=ancestor::*[contains(@class,"comp")][1]');
      const chat = page.getByRole('region', { name: 'Chat with us' });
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
      // the agent's latest message once it matches `re` and the typing dots are gone; after: only a message beyond this many agent messages counts
      const lastMatching = async (re, what, timeout = 120000, after = 0) => {
        let text = '';
        await expect.poll(async () => {
          text = (await bots.last().innerText().catch(() => '')).trim();
          return (await bots.count()) > after && re.test(text) && (await typing.count()) === 0;
        }, { message: what, timeout, intervals: [100] }).toBe(true);
        return text;
      };
      // typing is the beat's action; Enter comes after the line, so the typed text (dots for a secret) stays lit while it is spoken
      const typeIn = (sel, text) => async () => { await page.locator(sel).click(); await page.locator(sel).pressSequentially(text, { delay: 60 }); };
      const typed = async (id, target, sel, text, o) => { await nc.show(id, target, typeIn(sel, text), o); await page.keyboard.press('Enter'); };
      const field = (label) => expect(page.getByLabel(label, { exact: true }), `the ${label} field appears`).toBeVisible({ timeout: 120000 });
      const status = page.getByRole('status', { name: 'Verification status' });
      const lineRadio = page.getByRole('radio', { name: /^Replace a card/ }); // label from synapse/customer/routes_table.py LINES
      const lineLabel = lineRadio.locator('xpath=ancestor::label[1]');

      await page.goto(CALLER);
      await page.evaluate(BIG_PILL);
      await mark(page);
      await page.bringToFront();
      await nc.marker();

      await test.step('open: the title', async () => {
        await card(page, { title: 'Replace a card', subtitle: 'Synapse Bank and its customers are fictional.', tag: 'Demo data' }, { n: nc, say: 'title' });
        await expect(status.getByText('Not yet verified'), 'the page starts unverified').toBeVisible();
      });

      await test.step('1 ask and prove who you are', async () => {
        await chapterCard(page, nc, { num: 1, title: 'Ask and prove who you are', subtitle: 'The customer\'s screen' }, { ms: 2400 });
        const tab = page.getByRole('tab', { name: 'Chat with us' }); // the tabs only switch panels on a narrow viewport; at 1280 both panels show
        if (await tab.isVisible()) await tab.click();
        await expect(chat).toBeVisible();
        await expect(lineRadio, 'the Replace a card line is offered').toBeVisible({ timeout: 30000 });
        await nc.show('line', lineLabel, () => lineRadio.check(), { actAt: 1500, hold: 1000, pad: 4 }); // the line goes with the first message only: pick it first
        await expect(lineRadio).toBeChecked();
        await callerView(page); // chat fills the frame; only now, because it hides the line chooser
        await typed('ask', composer, '#msg', ASK, { hold: 600 });
        await expect(chat.locator('.msg.me .b').first(), 'the request is sent').toHaveText(ASK);
        const waitHello = await nc.say('wait-reply', { wait: false });
        await field('Customer ID'); // its focus scrolls the page: wait for it first
        await waitHello.done();
        await expect(s.getByTestId('wall-row').first(), 'the live chat is on the wall').toBeVisible({ timeout: 60000 });
        await expect(page.locator('#secret'), 'the private field shows dots').toHaveAttribute('type', 'password');
        await typed('id-ask', secretForm, '#secret', persona.id, { hold: 600 });
        const idMsg = page.locator('.msg.me .b', { hasText: '[customer ID withheld]' }); // the chat message, not the field's hint
        await expect(idMsg, 'the chat shows the ID as withheld').toBeVisible();
        await settle();
        await field('Date of birth');
        await expect(page.locator('#secret'), 'the same private field').toHaveAttribute('type', 'password');
        await typed('dob-ask', secretForm, '#secret', persona.dob, { hold: 600 });
        await expect(page.locator('.msg.me .b', { hasText: '[date of birth withheld]' }), 'the chat shows the date of birth as withheld').toBeVisible();
        const phone = page.getByRole('group', { name: /^Demo phone/ });
        await expect(phone, 'the demo phone panel is missing: the customer bundle must be the STACK_DEMO=1 build').toBeVisible({ timeout: 120000 });
        const code = page.locator('.phone .code');
        await expect(code, 'the demo phone shows a code').toBeVisible({ timeout: 120000 });
        expect(await code.evaluate((el) => el.style.filter), 'the code is blurred').toBe('blur(8px)');
        const digits = (await code.innerText()).trim();
        await nc.point('phone', phone, { hold: 1200 });
        await field('One-time code');
        await typed('code', secretForm, '#secret', digits, { hold: 1200 });
        await expect(status.getByText('We have confirmed it is you'), 'the status changes').toBeVisible({ timeout: 120000 });
        await expect(page.locator('.msg', { hasText: digits }), 'the code is not echoed in the chat').toHaveCount(0);
        await kase.shot(page, '01-verified');
        await status.evaluate((el) => el.scrollIntoView({ block: 'center' }));
        await nc.point('verified', status, { hold: 2000 });
      });

      await test.step('2 order the card', async () => {
        await chapterCard(page, nc, { num: 2, title: 'Order the card', subtitle: 'The customer\'s screen' }, { ms: 2400 });
        const readbackIn = READBACK.test((await bots.last().innerText().catch(() => '')).trim());
        const waitRb = readbackIn ? null : await nc.say('wait-reply', { wait: false }); // only while the read-back is still being written
        // nothing is ordered before the yes: a miss here stops the take with the persona's card unchanged
        await lastMatching(READBACK, 'the order read-back (the assistant moves to the card team and reads the order back by itself)');
        await waitRb?.done();
        await expect(bots.last(), 'the card number is withheld in the read-back').toContainText('[number withheld]');
        await nc.point('readback', bots.last(), { hold: 800 });
        const asked = await bots.count();
        if (stopBeforeYes()) test.skip(true, 'stopped before the yes (DEMO_STOP_BEFORE_YES): nothing was ordered');
        await typed('yes', composer, '#msg', YES, { hold: 400 }); // sent only after the line, so the reply lands on its own line
        // soft from here on: the order is placed, a failed take needs another caller
        const done = await lastMatching(/is on its way|already|haven't done|didn't go through|can't tell/i, 'the order outcome', 120000, asked);
        expect.soft(done, `${PERSONA}'s card was ordered by an earlier take: use the retake spare (README)`).not.toMatch(/already/i);
        expect.soft(done, 'the order is confirmed').toMatch(/replacement for your debit card[\s\S]*is on its way/i);
        await kase.shot(page, '02-ordered');
        await nc.point('done', bots.last(), { hold: 2000 });
        const before = await bots.count();
        await typed('again', composer, '#msg', AGAIN, { hold: 400 });
        const again = await lastMatching(/\S/, 'the answer to the second ask', 120000, before);
        await settle();
        expect.soft(again, 'asked again: already ordered (ORDER_ALREADY, or the model reading list_cards "ordered")').toMatch(/already (been )?ordered/i);
        await kase.shot(page, '03-already');
        await nc.point('already', bots.last(), { hold: 2000 });
        const endBtn = chat.locator('header').getByRole('button', { name: 'End chat', exact: true });
        await nc.show('end-chat', endBtn, async () => {
          await endBtn.click();
          await clearPointer(page); // the confirm strip opens over the chat: the spotlight is not left on the header
          await page.getByRole('alert').filter({ hasText: 'End this chat?' }).getByRole('button', { name: 'End chat' }).click();
          await page.getByText('Chat ended').scrollIntoViewIfNeeded({ timeout: 30000 });
        }, { hold: 1200 });
        await expect.soft(page.getByText('Chat ended'), 'the chat ended').toBeVisible({ timeout: 30000 });
        await pause(page, 2000);
        await caption(page, ''); // a last visible change: the mux ends a seat on its last changed frame
      });
    }

    await test.step('3 supervisor view: the account actions', async () => {
      await s.bringToFront();
      await ns.marker();
      await chapterCard(s, ns, { num: 3, title: 'Supervisor view', subtitle: 'The call page. A different seat.' }, { ms: 2400 });
      const ended = s.getByRole('button', { name: 'Ended', exact: true });
      await ns.show('sup-ended', ended, () => ended.click(), { actAt: 2500, hold: 1500, pad: 1 }); // pad 1: the neighbour buttons stay clear
      const row = s.getByTestId('wall-row').first(); // newest first
      await expect(row, 'the ended chat is on the wall').toBeVisible({ timeout: 60000 });
      if (!FIXTURES) await expect.soft(row, 'the wall row says Chat').toContainText('Chat', { timeout: 1000 });
      await ns.point('sup-row', row, { hold: 1500 });
      await row.click(); // after the beat: the spotlight is fixed on screen and would be left over the call page
      await expect(s.getByTestId('call-detail-ended'), 'the call page says the call ended').toBeVisible({ timeout: 30000 });
      if (!FIXTURES) await expect(s.locator('.react-flow__node').first(), 'the flow graph has loaded (it moves what is below it)').toBeVisible({ timeout: 30000 });
      if (!FIXTURES) {
        const transcript = await s.getByRole('log', { name: 'Call transcript' }).innerText();
        // other agents share the stack: the newest ended row must be this take's chat
        expect(transcript, 'the opened call is this take\'s chat (its request)').toContain(ASK);
        expect.soft(transcript, 'the date of birth is masked').not.toContain(persona.dob);
        expect.soft(transcript, 'the customer id is masked').not.toContain(persona.id);
      }
      const actions = s.getByTestId('call-actions');
      await expect(actions, 'the actions panel is shown').toBeVisible({ timeout: 30000 });
      const rows = (a) => actions.locator(`[data-testid=call-actions-row][data-action=${a}]`);
      const doneRows = (a) => actions.locator(`[data-testid=call-actions-row][data-action=${a}][data-outcome=done]`);
      const order = ['request_order_card', 'confirm_order_card', 'order_card']; // "Replacement read back", "Caller confirmed the replacement", "Replacement ordered"
      if (!FIXTURES) for (const a of order) await expect.soft(doneRows(a).first(), `${a} is done`).toBeVisible();
      const lit = FIXTURES ? [rows(order.at(-1))] : order.map((a) => doneRows(a).first()); // the fixture lists only the last row
      await actions.evaluate((el) => { el.style.scrollMarginTop = '120px'; el.scrollIntoView({ block: 'start' }); }); // the panel's title stays in view
      await kase.shot(s, '04-call-actions');
      await ns.point('sup-actions', together(...lit), { hold: 3000, pad: 1 });
      if (!FIXTURES) expect.soft(await doneRows('order_card').count(), 'one order: the second ask ordered nothing').toBe(1);
      await ns.point('sup-once', rows('order_card').first(), { hold: 2000, pad: 1 });
      // the second ask may reach call-state (refused "already ordered") or be answered by the model from list_cards: the row shows only in the first case
      const refusedAgain = actions.locator('[data-testid=call-actions-row][data-action=request_order_card][data-outcome=refused]');
      if (await refusedAgain.count()) await ns.point('sup-refused-again', refusedAgain.first(), { hold: 2000, pad: 1 });
      await card(s, { title: 'Replace a card', subtitle: 'Read back. Confirmed. Ordered once. On the record.', tag: 'Demo data' }, { n: ns, say: 'close', keep: true });
      await pause(s, 800);
    });
  } finally {
    ns.write(); // one shared cue log for both seats
  }
});
