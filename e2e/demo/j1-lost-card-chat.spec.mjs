// Demo j1: lost card in chat, narrated, two seats. The customer verifies, freezes the card and orders a replacement (each after a read-back); the supervisor then checks the record.
// Every named element is lit with n.show / n.point, chapters open with a title card. Storyboard and status: demos/j1-lost-card-chat/README.md.
// Spends model calls and changes live demo state (the card ends up frozen, a replacement is ordered). Refuses without DEMO_CONFIRM=1.
// Before each take: erase, then reseed (demos/reseed-demo-callers.md), and make the clips (scripts/demo_narration.sh j1-lost-card-chat).
// Run (headed, from e2e/): DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/j1-lost-card-chat.spec.mjs
// Then: node scripts/demo_narrated_mux.mjs $DEMO_OUT/j1-lost-card-chat demos/j1-lost-card-chat/j1-lost-card-chat-demo.mp4 --seat customer=$DEMO_OUT/j1-lost-card-chat/customer.webm --seat supervisor=$DEMO_OUT/j1-lost-card-chat/supervisor.webm
// Dry run offline: DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 runs the supervisor chapter only, on a fixture call (the customer page is live only and never opened).
// Persona values (customer id, date of birth) are read at run time from the seeded callers file; nothing is hard-coded or logged.
import { readFileSync } from 'node:fs';
import { test, expect, signIn, useRole, CALLER, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { pause, demoTag, clearPointer, caption } from './ui.mjs';

const ID = 'j1-lost-card-chat';
const REPO = new URL('../..', import.meta.url).pathname;
const CALLERS = process.env.DEMO_CALLERS ?? `${REPO}/.secrets/demo/seed-callers.env`;
const PERSONA = process.env.DEMO_PERSONA ?? 'Cy Demo'; // not Ana Demo, which j2 uses: both takes run on one reset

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

// call ids and trace ids on the supervisor page (12+ hex digits, or the short form "Call ab12") are cut to dots plus their last 4 characters as soon as they enter the DOM, so no frame shows a full id and a lit row stays legible
const BLUR_IDS = `const mask = (t) => t.replace(/[0-9a-f]{12,}/g, (m) => '••••••••' + m.slice(-4));
// edits the text nodes in place (never replaces them): React keeps a reference to each node and would stop updating a replaced one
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

// the part of an element's text that matches `re`, as a spotlight target (the box of just those words)
const textIn = (loc, re) => ({
  scrollIntoViewIfNeeded: () => loc.scrollIntoViewIfNeeded(),
  boundingBox: () => loc.evaluate((el, src) => {
    const w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    for (let n = w.nextNode(); n; n = w.nextNode()) {
      const m = new RegExp(src).exec(n.nodeValue);
      if (!m) continue;
      const r = document.createRange(); r.setStart(n, m.index); r.setEnd(n, m.index + m[0].length);
      const b = r.getBoundingClientRect(); return { x: b.x, y: b.y, width: b.width, height: b.height };
    }
    return null;
  }, re.source),
});

// the status pill is 12 px at zoom 1: about 14 px in the video. A constructed sheet: the customer page's CSP blocks a <style> tag
const BIG_PILL = () => { const sh = new CSSStyleSheet(); sh.replaceSync('.pill{zoom:1.2}'); document.adoptedStyleSheets = [...document.adoptedStyleSheets, sh]; };

test(`${ID} lost card in chat: verify, freeze, replacement, supervisor check`, async ({ kase }) => {
  test.setTimeout(15 * 60 * 1000);
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this spends model calls and changes live demo state (freezes a card). Set DEMO_CONFIRM=1.');
  const persona = FIXTURES ? null : personaFrom(readFileSync(CALLERS, 'utf8'), PERSONA);
  const lines = loadLines(ID);
  const log = { marker: 0, cues: [] };
  const top = { top: 12 }, tailMs = 1100; // tailMs: >= 1.0 s between lines, also in the cold open // captions go to the top band (they move to the other edge when they would cover the lit target)

  const { page } = FIXTURES ? { page: null } : await kase.open('customer', { initScript: BLUR_CODE });
  const sup = await kase.open('supervisor', { initScript: BLUR_IDS });
  const s = sup.page;
  const nc = FIXTURES ? null : narrator(kase, lines, { page, dir: kase.dir, seat: 'customer', log, captionPos: top, tailMs, gap: 0 });
  const ns = narrator(kase, lines, { page: s, dir: kase.dir, seat: 'supervisor', log, captionPos: top, tailMs, gap: 0 });

  const mark = async (p) => { await p.evaluate(() => { document.body.style.paddingBottom = '64px'; }); await demoTag(p); }; // the Demo data tag stays on screen for the whole video
  const captionPx = async (p) => { const px = await p.evaluate(() => getComputedStyle(document.getElementById('demo-caption')).fontSize); console.log(`caption font size ${px}`); expect(px, 'captions are 22 px').toBe('22px'); };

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
      // the agent's latest message once it matches `re` and the typing dots are gone
      const lastMatching = async (re, what, timeout = 120000, after = 0, settleMs = 300) => { // after: only a message beyond this many agent messages counts (not the read-back itself)
        let text = '';
        await expect.poll(async () => {
          text = (await bots.last().innerText().catch(() => '')).trim();
          return (await bots.count()) > after && re.test(text) && (await typing.count()) === 0;
        }, { message: what, timeout, intervals: [100] }).toBe(true);
        if (settleMs) await pause(page, settleMs);
        return text;
      };
      // typing is the beat's action; Enter comes after the line, so the typed text (dots for a secret) stays lit while it is spoken
      // pressSequentially is one action (slowMo applies once), so a short reply is typed in about a second: the caller's yes must reach a read-back within its window
      const typeIn = (sel, text) => async () => { await page.locator(sel).click(); await page.locator(sel).pressSequentially(text, { delay: 60 }); };
      const typed = async (n, id, target, sel, text, opts) => { await n.show(id, target, typeIn(sel, text), opts); await page.keyboard.press('Enter'); };
      const field = (label) => expect(page.getByLabel(label, { exact: true }), `the ${label} field appears`).toBeVisible({ timeout: 120000 });
      const status = page.getByRole('status', { name: 'Verification status' });

      await page.goto(CALLER); // no zoom: the page is read at its own size; each lit target is scrolled into view
      await page.evaluate(BIG_PILL);
      await mark(page);
      await page.bringToFront();
      await nc.marker();

      await test.step('open: the outcome, the title, the risk', async () => {
        await card(page, { title: 'A lost card is frozen in minutes', subtitle: 'A new card is on its way', tag: 'Demo data' }, { n: nc, say: 'cold-1' });
        await captionPx(page);
        await card(page, { title: 'Staff can check every step', subtitle: 'Here is how', tag: 'Demo data' }, { n: nc, say: 'cold-2' });
        await card(page, { title: 'Lost card in chat', subtitle: 'Synapse Bank and its customers are fictional.', tag: 'Demo data' }, { n: nc, say: 'title' });
        await nc.say('risk');
        await nc.say('scope');
        await expect(status.getByText('Not yet verified')).toBeVisible();
        await status.evaluate((el) => el.scrollIntoView({ block: 'center' }));
        await nc.point('status', status, { hold: 2000 });
      });

      await test.step('1 ask for help', async () => {
        await chapterCard(page, nc, { num: 1, title: 'Ask for help', subtitle: 'The customer\'s screen' }, { ms: 2400 });
        const tab = page.getByRole('tab', { name: 'Chat with us' }); // the tabs only switch panels on a narrow viewport; at 1280 both panels show
        const wide = !(await tab.isVisible());
        await nc.show('tab', wide ? chat.getByRole('heading', { name: 'Chat with us' }) : tab, wide ? null : () => tab.click());
        await expect(chat).toBeVisible();
        const topic = chat.getByRole('button', { name: 'Lost or stolen card' });
        await nc.show('topic', topic, async () => { await topic.click(); await clearPointer(page); }, { actAt: 1900, hold: 1800 }); // lit first, clicked once the topic is named; the spotlight is released on the click (the button is gone) and the message stays on screen >= 1.5 s
        await expect(page.locator('.msg.me .b').first()).toHaveText('I lost my debit card.');
        const waitHello = await nc.say('wait-reply', { wait: false }); // the first reply takes about 4 s
        await field('Customer ID'); // its focus scrolls the page: wait for it first, or the next light is left where the label was
        await waitHello.done();
        const who = chat.locator('header').getByText('Automated assistant', { exact: true });
        await expect(who, 'the person pill says no person is on the chat').toBeVisible();
        await nc.point('who-ai', who, { hold: 1500 }); // person state: the pill turns to "A person" only when staff join (j3)
        await expect(s.getByTestId('wall-row').first(), 'the live chat is on the wall').toBeVisible({ timeout: 60000 });
        await kase.shot(page, '01-topic');
      });

      await test.step('2 prove who you are', async () => {
        await chapterCard(page, nc, { num: 2, title: 'Prove who you are', subtitle: 'The customer\'s screen' }, { ms: 2400 });
        await field('Customer ID');
        const steps = page.getByRole('list', { name: 'Verification progress' });
        await expect(steps).toBeVisible();
        await nc.point('steps', steps, { hold: 1500 });
        await typed(nc, 'id-ask', secretForm, '#secret', persona.id, { hold: 600 });
        const waitId = await nc.say('wait-reply', { wait: false }); // covers the assistant's reply
        const idMsg = page.locator('.msg.me .b', { hasText: '[customer ID withheld]' }); // the chat message, not the field's hint that names it
        await expect(idMsg).toBeVisible();
        await settle();
        await waitId.done();
        await nc.point('id-hidden', idMsg, { hold: 2000 });
        await field('Date of birth');
        await typed(nc, 'dob-ask', secretForm, '#secret', persona.dob, { hold: 600 });
        const waitDob = await nc.say('wait-reply', { wait: false });
        const dobMsg = page.locator('.msg.me .b', { hasText: '[date of birth withheld]' });
        await expect(dobMsg).toBeVisible();
        await settle();
        await waitDob.done();
        await nc.point('dob-hidden', dobMsg, { hold: 2000 });
        await nc.point('masked', textIn(bots.filter({ hasText: /digit code/ }).last(), /\[number withheld\]/), { hold: 1500, pad: 4 }); // the code length, shown as withheld in the assistant's message
        const phone = page.getByRole('group', { name: /^Demo phone/ });
        await expect(phone, 'the demo phone panel is missing: the customer bundle must be the STACK_DEMO=1 build').toBeVisible({ timeout: 120000 });
        const code = page.locator('.phone .code');
        await expect(code, 'the demo phone shows a code').toBeVisible({ timeout: 120000 });
        expect(await code.evaluate((el) => el.style.filter), 'the code is blurred').toBe('blur(8px)');
        const digits = (await code.innerText()).trim();
        await nc.point('phone', phone, { hold: 2000 });
        await field('One-time code');
        await typed(nc, 'code', secretForm, '#secret', digits, { hold: 1800 });
        await expect(status.getByText('We have confirmed it is you')).toBeVisible({ timeout: 120000 });
        await expect(page.locator('.msg', { hasText: digits })).toHaveCount(0); // the code is not echoed in the chat (the phone panel still shows it, blurred)
        await kase.shot(page, '02-verified');
        await status.evaluate((el) => el.scrollIntoView({ block: 'center' }));
        await nc.point('verified', status, { hold: 3000 });
      });

      await test.step('3 freeze the card', async () => {
        await chapterCard(page, nc, { num: 3, title: 'Freeze the card', subtitle: 'The customer\'s screen' }, { ms: 2400 });
        const hand = bots.filter({ hasText: /put you through|through to the|transfer|connect you|specialist/i }).first();
        await expect(hand, 'the hand-off message "I\'ll put you through to the team"').toBeVisible({ timeout: 120000 });
        const readbackIn = /freeze[\s\S]*\?\s*$/i.test((await bots.last().innerText().catch(() => '')).trim());
        const waitRb = readbackIn ? null : await nc.say('wait-reply', { wait: false }); // only while the read-back is still being written (unrehearsed: needs a verified caller)
        await lastMatching(/freeze[\s\S]*\?\s*$/i, 'the read-back'); // the agent reads the freeze back by itself once the caller is verified; waited for first: its arrival scrolls the log, which left take 1's hand-off light on the wrong message
        await waitRb?.done();
        await nc.point('handoff', hand, { hold: 1500 });
        await nc.point('readback', bots.last(), { hold: 300 });
        await nc.point('masked-card', textIn(bots.last(), /ending \[number withheld\]/), { hold: 800, pad: 4 }); // the first real masked card number
        const asked = await bots.count();
        await typed(nc, 'yes-1', composer, '#msg', 'Yes, freeze it.', { hold: 400 }); // sent only after the line, so the reply lands on its own line
        const done = await lastMatching(/\b(is|been|now) frozen|already|sorry|can't tell|haven't|not frozen/i, 'the freeze outcome', 120000, asked, 0); // no wait line: the reply must not be on screen before its own line
        expect(done, 'the freeze is confirmed').toMatch(/\b(is|been|now) frozen/i);
        expect(done, 'the confirmation did not time out').not.toMatch(/haven't/i);
        await kase.shot(page, '03-frozen');
        await nc.point('done-1', bots.last(), { hold: 3000 });
      });

      await test.step('4 order a replacement', async () => {
        await chapterCard(page, nc, { num: 4, title: 'Order a replacement', subtitle: 'The customer\'s screen' }, { ms: 2400 });
        // the caller's yes must be a plain one: "yes, please order it" is judged unclear
        await typed(nc, 'order-ask', composer, '#msg', "I'd also like a replacement card.", { hold: 300 }); // short: take 1's longer request outlasted its line by 3.2 s
        const wait1 = await nc.say('wait-reply', { wait: false });
        const readback = await lastMatching(/(replacement|new card)[\s\S]*\?\s*$/i, 'the order read-back');
        await wait1.done();
        await nc.point('order-readback', bots.last(), { hold: 3000 });
        const askedOrder = await bots.count();
        await typed(nc, 'yes-2', composer, '#msg', 'Yes, please go ahead.', { hold: 400 });
        const done = await lastMatching(/on its way|already|sorry|plain yes|can't tell/i, 'the order outcome', 120000, askedOrder, 0);
        expect(done, 'reseed needed: stale order').not.toMatch(/already been ordered/i);
        expect(done, 'the order is placed').toMatch(/replacement[^.]*on its way/i);
        expect(done, 'a new message, not the read-back again').not.toBe(readback);
        await kase.shot(page, '04-replacement-ordered');
        await nc.point('done-2', bots.last(), { hold: 3000 });
        const endBtn = chat.locator('header').getByRole('button', { name: 'End chat', exact: true });
        await nc.show('end-chat', endBtn, async () => {
          await endBtn.click();
          await clearPointer(page); // the confirm strip opens over the chat: the spotlight is not left on the header
          await page.getByRole('alert').filter({ hasText: 'End this chat?' }).getByRole('button', { name: 'End chat' }).click();
          await page.getByText('Chat ended').scrollIntoViewIfNeeded({ timeout: 30000 }); // inside the line: take 1 ended on the confirm strip, "Chat ended" below the fold
        }, { hold: 1500 });
        await expect(page.getByText('Chat ended')).toBeVisible({ timeout: 30000 });
        await pause(page, 2500);
        await caption(page, ''); // a last visible change: the mux ends a seat on its last changed frame, so "Chat ended" stays 2.5 s before the cross-fade
      });
    }

    await test.step('5 supervisor view: check the record', async () => {
      await s.bringToFront();
      await ns.marker();
      await chapterCard(s, ns, { num: 5, title: 'Supervisor view', subtitle: 'Check the record. A different seat.' }, { ms: 2400 });
      const filter = (name) => s.getByRole('button', { name, exact: true });
      await ns.show('sup-live', filter('Live'), () => filter('Live').click(), { actAt: 2500, hold: 1500, pad: 1 }); // pad 1: the neighbour buttons stay clear
      await ns.show('sup-ended', filter('Ended'), () => filter('Ended').click(), { actAt: 2500, hold: 1500, pad: 1 });
      const row = s.getByTestId('wall-row').first(); // newest first
      await expect(row, 'the ended chat is on the wall').toBeVisible({ timeout: 60000 });
      if (!FIXTURES) {
        await expect.soft(row, 'the wall row says Chat, not Call').toContainText('Chat', { timeout: 1000 }); // short: a miss must not leave the line quiet
        await expect.soft(row, 'the wall row shows the verified tier once the chat ended').toContainText('strong_verified', { timeout: 1000 });
      }
      await ns.point('sup-row', row, { hold: 1500 });
      await row.click(); // after the beat: the spotlight is fixed on screen and would be left over the call page
      await captionPx(s);
      await expect(s.getByTestId('call-detail-ended'), 'the call page says the call ended').toBeVisible({ timeout: 30000 });
      if (!FIXTURES) {
        const banner = s.getByTestId('call-detail-ended');
        await expect.soft(banner).toContainText('Chat ended');
        await expect.soft(banner).toContainText('Customer ended the chat');
        const transcript = await s.getByRole('log', { name: 'Call transcript' }).innerText();
        expect.soft(transcript, 'the date of birth is masked').not.toContain(persona.dob);
        expect.soft(transcript, 'the customer id is masked').not.toContain(persona.id);
      }
      await expect(s.getByTestId('call-detail-turn').first(), 'the transcript is shown').toBeVisible();
      await kase.shot(s, '05-call-detail');
      const fact = (label) => { const dt = s.locator('dt').filter({ hasText: new RegExp(`^${label}$`) }); return { dt, dd: dt.locator('xpath=following-sibling::dd[1]') }; };
      const ver = fact('Verification'), flow = fact('Flow');
      if (!FIXTURES) await expect.soft(ver.dd, 'the call page shows the verification tier').toContainText('strong_verified'); // soft from here on: chapter 5 runs after the freeze, a failed take needs an owner reset
      await ns.point('sup-verified', together(ver.dt, ver.dd), { hold: 2000, pad: 2 });
      if (!FIXTURES) await expect.soft(flow.dd, 'the flow and its version').toContainText(/(main_line|lost_card_line)@v\d+/); // the chat runs on the page's default line (Main line), whose flow routes to the lost-card specialist
      await ns.point('sup-flow', together(flow.dt, flow.dd), { hold: 2000, pad: 2 });

      const actions = s.getByTestId('call-actions');
      await expect(actions, 'the actions panel is shown').toBeVisible({ timeout: 30000 });
      const rows = (a) => actions.locator(`[data-testid=call-actions-row][data-action=${a}]`);
      const freeze = ['request_freeze', 'confirm_freeze', 'freeze_card'], order = ['request_order_card', 'confirm_order_card', 'order_card'];
      if (!FIXTURES) for (const a of [...freeze, ...order]) await expect.soft(rows(a).and(s.locator('[data-outcome=done]')).first(), `${a} is done`).toBeVisible();
      const lit = (names) => (FIXTURES ? [rows(names.at(-1))] : names.map((n) => rows(n).first())); // first(): a repeated act must not abort the beat; the fixture lists only the last row of each
      await actions.evaluate((el) => { el.style.scrollMarginTop = '120px'; el.scrollIntoView({ block: 'start' }); }); // 120 px: the panel's "Account actions" title stays in view
      await kase.shot(s, '06-call-actions');
      await ns.point('sup-freeze', together(...lit(freeze)), { hold: 3000, pad: 1 });
      await ns.point('sup-order', together(...lit(order)), { hold: 3000, pad: 1 });
      const refusals = s.getByTestId('call-refusals');
      await expect(refusals, 'the refused attempts panel is shown').toBeVisible({ timeout: 30000 });
      const none = s.getByTestId('call-refusals-empty'), refused = s.getByTestId('call-refusals-row');
      await expect(none.or(refused.first()), 'the refused attempts have loaded').toBeVisible({ timeout: 30000 });
      if (await none.isVisible()) await ns.point('sup-refusals', refusals, { hold: 2500 });
      else { // the front door asks for the hand-off at once; call-state refuses it until the caller is strong_verified (on every lost-card chat of this build)
        if (!FIXTURES) {
          const kinds = await refused.evaluateAll((rs) => rs.map((r) => r.dataset.action));
          expect.soft(kinds.every((k) => k === 'handoff'), `every refused attempt is the early hand-off (${kinds.join(', ')})`).toBe(true); // soft: this runs after the freeze, a second take needs an owner reset
        }
        await ns.point('sup-refused', refusals, { hold: 2500 });
      }

      const path = s.getByRole('region', { name: 'Path', exact: true });
      await path.evaluate((el) => { el.style.scrollMarginTop = '64px'; el.scrollIntoView({ block: 'start' }); }); // 64 px: the heading stays below the console header; the whole Path card, heading included
      await ns.point('sup-path', path, { hold: 1500 });
      const item = s.getByTestId('call-detail-path-item');
      const pathStep = (re) => (FIXTURES ? item.filter({ hasText: re }).or(item.first()).first() : item.filter({ hasText: re }).first()); // the fixture path has its own step names
      await ns.point('sup-step-hand', pathStep(/handoff_lost_card/), { hold: 1000 });
      await ns.point('sup-step-freeze', pathStep(/freeze_confirm/), { hold: 1000 });
      await ns.point('sup-step-order', pathStep(/order_confirm/), { hold: 1000 });
      const withheld = s.getByTestId('call-detail-turn').filter({ hasText: /withheld/ }).first();
      const turn = FIXTURES ? withheld.or(s.getByTestId('call-detail-turn').first()).first() : withheld;
      await expect(turn, 'a withheld value in the transcript').toBeVisible();
      await ns.point('sup-transcript', turn, { hold: 3000 });
      const tail = { title: 'Lost card in chat', subtitle: 'What this does not show: a freeze refused before verification, a phone call, a person joining, memory from an earlier chat, the audit log entry, a real bank. The record shown is the call page.', tag: 'Demo data' };
      await card(s, tail, { n: ns, say: ['limits', 'next'], keep: true }); // one end card, each line with its caption; the video ends on it
      await pause(s, 800);
    });
  } finally {
    ns.write();
  }
});
