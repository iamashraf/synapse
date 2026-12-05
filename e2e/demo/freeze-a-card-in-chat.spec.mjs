// Demo freeze-a-card-in-chat: narrated, two seats. The customer verifies in chat (ID, date of birth, one-time code), hears the freeze read back,
// says yes and the card is frozen; the supervisor then reads the call page: tier, Account actions and Refused attempts.
// Built from j1 (git show 85d2e387:e2e/demo/j1-lost-card-chat.spec.mjs), whose selectors ran in one live take. Storyboard: demos/freeze-a-card-in-chat/README.md.
// FREEZES the persona's card (the bank has no unfreeze). Refuses without DEMO_CONFIRM=1. Persona: Dee Demo (C2004), a fresh caller added once by
// `scripts/demo_reseed.sh add-callers`, so no erase or reseed comes first; the take uses her card up (back only by `demo_reseed.sh all`, demos/reseed-demo-callers.md).
// Retake spare: DEMO_PERSONA='Cy Demo' (C2003) after an erase and reseed. Make the clips first (scripts/demo_narration.sh freeze-a-card-in-chat).
// Run (headed, from e2e/): DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/freeze-a-card-in-chat.spec.mjs
// Dry run offline: DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 runs the supervisor chapter only, on a fixture call (the customer page is never opened).
// Persona values are read at run time from the seeded callers file; nothing is hard-coded or logged.
import { readFileSync } from 'node:fs';
import { test, expect, signIn, useRole, CALLER, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk, stopBeforeYes } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { pause, demoTag, clearPointer, caption, callerView } from './ui.mjs';
import { BEATS_INIT, checkBeats } from './beats.mjs';

const ID = 'freeze-a-card-in-chat';
const REPO = new URL('../..', import.meta.url).pathname;
const CALLERS = process.env.DEMO_CALLERS ?? `${REPO}/.secrets/demo/seed-callers.env`;
const PERSONA = process.env.DEMO_PERSONA ?? 'Dee Demo'; // C2004, one debit card (plan CX01); not Ana Demo (C2001): her voiceprint is kept for the call demos
const TOPIC_TEXT = 'I lost my debit card.', YES = 'Yes, freeze it.';
// the read-back is code (workers/lines.py); a model may first ask in its own words whether to freeze, so the spec handles both
const READBACK = /I'll freeze your [\s\S]*Shall I go ahead\?\s*$/;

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

// call ids and trace ids on the supervisor page are cut to dots plus their last 4 characters from the first frame (as j1).
// Text nodes are edited in place: React keeps a reference to each node and would stop updating a replaced one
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

// a target in the chat log is pointed at where it is: scrolling the log would unpin it from the latest message
const still = (target) => ({ scrollIntoViewIfNeeded: async () => {}, boundingBox: () => target.boundingBox() });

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

// the status pill is 12 px at zoom 1. A constructed sheet: the customer page's CSP blocks a <style> tag
const BIG_PILL = () => { const sh = new CSSStyleSheet(); sh.replaceSync('.pill{zoom:1.2}'); document.adoptedStyleSheets = [...document.adoptedStyleSheets, sh]; };

test(`${ID} verify in chat, read-back, yes, card frozen; the supervisor reads actions and refusals`, async ({ kase }) => {
  test.setTimeout(12 * 60 * 1000);
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this spends model calls and freezes a demo card (no unfreeze). Set DEMO_CONFIRM=1.');
  const persona = FIXTURES ? null : personaFrom(readFileSync(CALLERS, 'utf8'), PERSONA);
  const lines = loadLines(ID);
  const log = { marker: 0, cues: [] };
  const opts = { dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 }; // >= 1.0 s between lines; captions in the top band

  // the customer page is opened only on a live run: a fixture run must never reach it (it would freeze a card)
  const { page } = FIXTURES ? { page: null } : await kase.open('customer', { initScript: BLUR_CODE + BEATS_INIT });
  const sup = await kase.open('supervisor', { initScript: BLUR_IDS });
  const s = sup.page;
  const nc = FIXTURES ? null : narrator(kase, lines, { page, seat: 'customer', ...opts });
  const ns = narrator(kase, lines, { page: s, seat: 'supervisor', ...opts });
  const mark = async (p) => { await p.evaluate(() => { document.body.style.paddingBottom = '64px'; }); await demoTag(p); }; // the Demo data tag stays on screen for the whole video

  let keepBeats = null;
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
      keepBeats = async () => {
        const seen = await page.evaluate(() => ({ beats: window.__beats, clips: window.__clips }));
        log.beats = { customer: seen.beats };
        log.clips = { customer: seen.clips };
      };

      await page.goto(CALLER);
      await page.evaluate(BIG_PILL);
      await callerView(page); // the chat fills the frame; nothing of it is ever below the fold
      await mark(page);
      await page.bringToFront();
      await nc.marker();

      await test.step('open: the title and the starting status', async () => {
        await card(page, { title: 'Freeze a card in chat', subtitle: 'Synapse Bank and its customers are fictional.', tag: 'Demo data' }, { n: nc, say: 'title' });
        await expect(status.getByText('Not yet verified'), 'the page starts unverified').toBeVisible();
        await nc.point('status', status, { hold: 1500 });
      });

      await test.step('1 prove who you are', async () => {
        await chapterCard(page, nc, { num: 1, title: 'Prove who you are', subtitle: 'The customer\'s screen' }, { ms: 2400 });
        const tab = page.getByRole('tab', { name: 'Chat with us' }); // the tabs only switch panels on a narrow viewport; at 1280 both panels show
        if (await tab.isVisible()) await tab.click();
        await expect(chat).toBeVisible();
        const topic = chat.getByRole('button', { name: 'Lost or stolen card' });
        await nc.show('topic', topic, async () => { await topic.click(); await clearPointer(page); }, { actAt: 2800, hold: 300, gap: 0 }); // clicked as the line ends, so the greeting is said while it is new
        await expect(page.locator('.msg.me .b').first(), 'the topic sends its message').toHaveText(TOPIC_TEXT);
        // one line per reply, said when the reply is on screen: the screen waits for the voice, never the other way
        const reply = (re) => bots.filter({ hasText: re }).last();
        const landed = (re) => expect(reply(re), `the reply ${re}`).toBeVisible({ timeout: 120000 });
        await nc.point('greet', still(reply(/through to Synapse/)), { hold: 0 });
        await nc.whileWaiting('wait-reply', field('Customer ID')); // its focus scrolls the page: wait for it first, or the next light is left where the label was
        await nc.point('id-request', still(reply(/customer ID/)), { hold: 0 });
        await expect(s.getByTestId('wall-row').first(), 'the live chat is on the wall').toBeVisible({ timeout: 60000 });
        const steps = page.getByRole('list', { name: 'Verification progress' });
        await expect(steps, 'the checklist').toBeVisible();
        for (const step of ['Customer ID', 'Date of birth', 'One-time code']) await expect(steps, `the checklist names ${step}`).toContainText(step);
        await nc.point('steps', steps, { hold: 300 });
        await expect(page.locator('#secret'), 'the private field shows dots').toHaveAttribute('type', 'password');
        await typed('id-ask', secretForm, '#secret', persona.id, { hold: 600 });
        await nc.whileWaiting('wait-reply', field('Date of birth'));
        await landed(/date of birth/);
        const idMsg = page.locator('.msg.me .b', { hasText: '[customer ID withheld]' }); // the chat message, not the field's hint
        await expect(idMsg, 'the chat shows the ID as withheld').toBeVisible();
        await nc.point('id-reply', still(together(idMsg, reply(/date of birth/))), { hold: 300 });
        await expect(page.locator('#secret'), 'the same private field').toHaveAttribute('type', 'password');
        await typed('dob-ask', secretForm, '#secret', persona.dob, { hold: 600 });
        await nc.whileWaiting('wait-reply', field('One-time code'));
        await landed(/6-digit code/);
        const dobMsg = page.locator('.msg.me .b', { hasText: '[date of birth withheld]' });
        await expect(dobMsg, 'the chat shows the date of birth as withheld').toBeVisible();
        const phone = page.getByRole('group', { name: /^Demo phone/ });
        await expect(phone, 'the demo phone panel is missing: the customer bundle must be the STACK_DEMO=1 build').toBeVisible({ timeout: 120000 });
        await nc.point('dob-reply', still(together(dobMsg, reply(/6-digit code/))), { hold: 300 });
        const code = page.locator('.phone .code');
        await expect(code, 'the demo phone shows a code').toBeVisible({ timeout: 120000 });
        expect(await code.evaluate((el) => el.style.filter), 'the code is blurred').toBe('blur(8px)');
        const digits = (await code.innerText()).trim();
        await nc.point('phone', phone, { hold: 1500 });
        await field('One-time code');
        await typed('code', secretForm, '#secret', digits, { hold: 1500 });
        await expect(status.getByText('We have confirmed it is you'), 'the status changes').toBeVisible({ timeout: 120000 });
        await expect(page.locator('.msg', { hasText: digits }), 'the code is not echoed in the chat').toHaveCount(0);
        await kase.shot(page, '01-verified');
        await nc.point('verified', status, { hold: 0, gap: 0 });
      });

      await test.step('2 freeze the card', async () => {
        await chapterCard(page, nc, { num: 2, title: 'Freeze the card', subtitle: 'The customer\'s screen' }, { ms: 2400 });
        // the agent hands over and asks about the freeze by itself once the caller is verified
        const first = await nc.whileWaiting('wait-reply', lastMatching(/\?\s*$/, 'the question about the freeze'));
        let line = 'readback';
        if (!READBACK.test(first)) {
          line = 'readback-after';
          await nc.point('ask-first', still(bots.last()), { hold: 0 });
          const before = await bots.count();
          await typed('yes-first', composer, '#msg', 'Yes, please.', { hold: 300 });
          await nc.whileWaiting('wait-reply', lastMatching(READBACK, 'the read-back', 120000, before));
        }
        await nc.point(line, still(bots.last()), { hold: 300 });
        await expect(bots.last(), 'the read-back asks first').toContainText('?');
        await expect(bots.last(), 'the card number is withheld in the read-back').toContainText('[number withheld]');
        await nc.point('masked-card', still(textIn(bots.last(), /\[number withheld\]/)), { hold: 800, pad: 4 });
        const asked = await bots.count();
        if (stopBeforeYes()) test.skip(true, 'stopped before the yes (DEMO_STOP_BEFORE_YES): nothing was frozen');
        await typed('yes', composer, '#msg', YES, { hold: 400 }); // sent only after the line, so the reply lands on its own line
        const done = await nc.whileWaiting('wait-reply', lastMatching(/\b(is|been|now) frozen|already|sorry|can't tell|haven't|not frozen/i, 'the freeze outcome', 120000, asked));
        expect(done, `${PERSONA}'s card was frozen by an earlier take: use the retake spare or reset (demos/reseed-demo-callers.md)`).not.toMatch(/already/i);
        expect(done, 'the freeze is confirmed').toMatch(/\b(is|been|now) frozen/i);
        expect(done, 'the confirmation did not time out').not.toMatch(/haven't/i);
        await kase.shot(page, '02-frozen');
        await nc.point('done', still(bots.last()), { hold: 2500 });
        const endBtn = chat.locator('header').getByRole('button', { name: 'End chat', exact: true });
        await nc.show('end-chat', endBtn, async () => {
          await endBtn.click();
          await clearPointer(page); // the confirm strip opens over the chat: the spotlight is not left on the header
          await pause(page, 1200); // long enough to read the question
          await page.getByRole('alert').filter({ hasText: 'End this chat?' }).getByRole('button', { name: 'End chat' }).click();
          await page.getByText('Chat ended').scrollIntoViewIfNeeded({ timeout: 30000 });
        }, { hold: 1500 });
        await expect(page.getByText('Chat ended'), 'the chat ended').toBeVisible({ timeout: 30000 });
        await nc.point('chat-ended', page.locator('#chat .comp'), { hold: 1500 });
        await keepBeats();
        await caption(page, ''); // a last visible change: the mux ends a seat on its last changed frame
      });
    }

    await test.step('3 supervisor view: actions and refusals', async () => {
      await s.bringToFront();
      await ns.marker();
      await chapterCard(s, ns, { num: 3, title: 'Supervisor view', subtitle: 'The call page. A different seat.' }, { ms: 2400 });
      const ended = s.getByRole('button', { name: 'Ended', exact: true });
      await ns.show('sup-ended', ended, () => ended.click(), { actAt: 2500, hold: 1500, pad: 1 }); // pad 1: the neighbour buttons stay clear
      const row = s.getByTestId('wall-row').first(); // newest first
      await expect(row, 'the ended chat is on the wall').toBeVisible({ timeout: 60000 });
      if (!FIXTURES) {
        await expect.soft(row, 'the wall row says Chat').toContainText('Chat', { timeout: 1000 }); // soft from here on: the card is frozen, a failed take needs an owner reset
        await expect.soft(row, 'the wall row shows the verified tier').toContainText('Verified', { timeout: 1000 });
      }
      // opened while the line says so; the spotlight is cleared first, it is fixed on screen and would be left over the call page
      await ns.show('sup-row', row, async () => { await clearPointer(s); await row.click(); }, { actAt: 2200, hold: 1500 });
      await expect(s.getByTestId('call-detail-ended'), 'the call page says the call ended').toBeVisible({ timeout: 30000 });
      const turns = s.getByTestId('call-detail-turn');
      await expect(turns.first(), 'the transcript is shown').toBeVisible();
      if (!FIXTURES) {
        const transcript = await s.getByRole('log', { name: 'Call transcript' }).innerText();
        // other agents share the stack: the newest ended row must be this take's chat
        expect(transcript, 'the opened call is this take\'s chat (its topic message and the yes)').toContain(TOPIC_TEXT);
        expect.soft(transcript).toContain(YES);
        expect.soft(transcript, 'the date of birth is masked').not.toContain(persona.dob);
        expect.soft(transcript, 'the customer id is masked').not.toContain(persona.id);
      }
      await kase.shot(s, '03-call-detail');
      const fact = (label) => { const dt = s.locator('dt').filter({ hasText: new RegExp(`^${label}$`) }); return { dt, dd: dt.locator('xpath=following-sibling::dd[1]') }; };
      const ver = fact('Verification');
      if (!FIXTURES) await expect.soft(ver.dd, 'the call page shows the verification tier').toContainText('Verified');
      await ns.point('sup-verified', together(ver.dt, ver.dd), { hold: 2000, pad: 2 });

      const actions = s.getByTestId('call-actions');
      await expect(actions, 'the actions panel is shown').toBeVisible({ timeout: 30000 });
      const rows = (a) => actions.locator(`[data-testid=call-actions-row][data-action=${a}]`);
      const freeze = ['request_freeze', 'confirm_freeze', 'freeze_card']; // "Freeze read back", "Caller confirmed the freeze", "Card frozen"
      if (!FIXTURES) for (const a of freeze) await expect.soft(rows(a).and(s.locator('[data-outcome=done]')).first(), `${a} is done`).toBeVisible();
      const lit = FIXTURES ? [rows(freeze.at(-1))] : freeze.map((a) => rows(a).first()); // the fixture lists only the last row
      const refusals = s.getByTestId('call-refusals');
      await expect(refusals, 'the refused attempts panel is shown').toBeVisible({ timeout: 30000 });
      const none = s.getByTestId('call-refusals-empty'), refused = s.getByTestId('call-refusals-row');
      await expect(none.or(refused.first()), 'the refused attempts have loaded').toBeVisible({ timeout: 30000 });
      // refused attempts at the bottom edge: the actions panel is above it, and the Turns panel below stays out of the shot
      await refusals.evaluate((el) => { el.style.scrollMarginBottom = '20px'; el.scrollIntoView({ block: 'end' }); });
      await kase.shot(s, '04-call-actions');
      await ns.point('sup-cost', s.getByTestId('cost-total'), { hold: 300 });
      await ns.point('sup-freeze', together(...lit), { hold: 1500, pad: 1 });

      if (await none.isVisible()) {
        await expect(none).toHaveText('No refused attempts on this call');
        await ns.point('sup-refusals', refusals, { hold: 2500 });
      } else { // the front door asks for the hand-off at once; call-state refuses it until the caller is strong_verified (j1 take notes)
        if (!FIXTURES) {
          const kinds = await refused.evaluateAll((rs) => rs.map((r) => r.dataset.action));
          expect.soft(kinds.every((k) => k === 'handoff'), `every refused attempt is the early hand-off (${kinds.join(', ')})`).toBe(true);
          await expect.soft(refused.first()).toContainText('Hand-off to a specialist');
        }
        await kase.shot(s, '05-call-refusals');
        await ns.point('sup-refused', refusals, { hold: 2500 });
      }

      const withheld = turns.filter({ hasText: /withheld/ }).first();
      const turn = FIXTURES ? withheld.or(turns.first()).first() : withheld;
      await expect(turn, 'a withheld value in the transcript').toBeVisible();
      await ns.point('sup-transcript', turn, { hold: 2500 });
      await card(s, { title: 'Freeze a card in chat', subtitle: 'Verified. Read back. Confirmed. Frozen. On the record.', tag: 'Demo data' }, { n: ns, say: 'close', keep: true });
      await pause(s, 800);
    });
  } finally {
    if (keepBeats && !log.beats) await keepBeats().catch(() => {});
    ns.write(); // one shared cue log for both seats
    // soft: the card is already frozen, so the whole take is recorded and then judged (scripts/check_demo_gaps.mjs checks the same)
    if (log.beats) expect.soft([...checkBeats(log.beats.customer, log.cues.filter((c) => c.seat === 'customer')), ...log.clips.customer.map((c) => `clipped ${c.what}`)], 'every visible change is narrated in time, nothing clipped').toEqual([]);
  }
});
