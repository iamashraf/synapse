// Demo it-remembers-you, narrated, three seats in turn. Storyboard and owner steps: demos/it-remembers-you/README.md.
// 1 customer: a chat on "Balance and recent activity", verified in the private field (Customer ID, date of birth, the demo phone's code),
//   the balance, then "please send my letters in large print". The chat ends.
// Off camera, a gate: the post-chat memory job writes a fact for that chat (memory audit log on the host, read only; ids and counts only).
// 2 customer2: a fresh browser, the same line, verified again, the balance, "Do you have a note of how I like my letters sent?", a reply with "large print".
// 3 supervisor (demo-sup-1): the call page of chat 1 (the request) and of chat 2 (Verified, the question, the reply, values withheld).
// Reuses j9's memory chapters (git show c2e7aafb^:e2e/demo/j9-everyday-requests.spec.mjs), without its narrated memory-log card: no product screen shows memory.
// Spends model calls; writes memory facts for the persona (90 days). No bank write: the balance is read only.
// Refuses without DEMO_CONFIRM=1, while the persona's memory fence is up (1 hour after an erase), and when the persona already holds facts.
// Run (headed, from e2e/): DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/it-remembers-you.spec.mjs
// Persona: Fay Demo (C2006) by default; DEMO_PERSONA picks another seeded caller. Live only. Persona values are read at run time from the seeded callers file and never printed; the one-time code is blurred as it is drawn.
import { readFileSync, existsSync } from 'node:fs';
import { execFileSync } from 'node:child_process';
import { request } from '@playwright/test';
import { test, expect, signIn, CALLER, CONSOLE } from './lib.mjs';
import { narrator, loadLines, writeCueLog } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { pause, demoTag, clearPointer } from './ui.mjs';
import { liveIds, newLiveCall } from './sv-lib.mjs';
import { endCallerChat } from './desk-common.mjs';

const ID = 'it-remembers-you';
const REPO = new URL('../..', import.meta.url).pathname;
const CALLERS = process.env.DEMO_CALLERS ?? `${REPO}/.secrets/demo/seed-callers.env`;
const PERSONA = process.env.DEMO_PERSONA ?? 'Fay Demo'; // C2006: fresh (never erased, no facts), so no 1-hour fence wait; the plan re-points this demo from C2001
const STACK = process.env.DEMO_STACK_DIR ?? `${REPO}/results/stack`; // the live stack's bind mounts (memory/memory.db, memory/audit.jsonl), read only
const FENCE_MS = 60 * 60 * 1000; // synapse/memory/app.py FORGET_FENCE: an erased customer's memory writes are refused for 1 hour
const JOB_WAIT_MS = Number(process.env.DEMO_JOB_WAIT_MS ?? 300000); // the extractor claims a job within 30 s idle, then one model call
const ASK = 'What is my balance, please?', ASK2 = 'Hello again. What is my balance, please?';
const PREF = 'One more thing: please send my letters in large print from now on.';
const RECALL = 'Do you have a note of how I like my letters sent?'; // does not say "large print"
const BALANCE = /\byour balance (is|of)\b|(£|\$|€)\s?\d/i; // the sentence, not the amount: the bank seeds no accounts, so a reply may read "zero pounds" (as everyday-requests)
const HEX = /^[0-9a-f]{32}$/; // call ids are token_hex(16): checked before one goes into a query
const squash = (s) => s.toLowerCase().replace(/[^a-z0-9]/g, '');

// seed-callers.env rows are `key<TAB>name<TAB>value`; the persona's id and date of birth (never printed)
function personaFrom(text, name) {
  const v = {};
  for (const line of text.split('\n')) { const [key, who, value] = line.split('\t'); if (who === name && value) v[key] ??= value.trim(); }
  if (!v['customer-id'] || !v.dob) throw new Error(`persona "${name}" has no customer-id and dob in the callers file`);
  return { id: v['customer-id'], dob: v.dob };
}
// read-only queries of the memory service's database on the host; rows as JSON, nothing printed
const memRows = (sql) => JSON.parse(execFileSync('sqlite3', ['-readonly', '-json', `${STACK}/memory/memory.db`, sql], { encoding: 'utf8' }) || '[]');
const fenceLifts = (customerId) => { // when the 1-hour fence of an erasure lifts for this customer (0: none). The id is compared here, never put in the query
  const row = memRows('SELECT customer_id, ts FROM forgotten').find((r) => r.customer_id === customerId);
  const until = row ? Date.parse(row.ts) + FENCE_MS : 0;
  return until > Date.now() ? until : 0;
};
const jobQueued = (callId) => HEX.test(callId) && memRows(`SELECT count(*) AS n FROM jobs WHERE call_id='${callId}'`)[0].n > 0;
const memAudit = (callId) => { // the memory audit rows of one call: actions, ids, counts; never text or customer ids (ADR 0100)
  const f = `${STACK}/memory/audit.jsonl`;
  if (!existsSync(f)) return [];
  return readFileSync(f, 'utf8').split('\n').filter(Boolean).map((l) => { try { return JSON.parse(l); } catch { return {}; } }).filter((r) => r.call_id === callId);
};

const COVER = `document.addEventListener('DOMContentLoaded', () => { const c = document.createElement('div'); c.id = 'demo-card'; c.style.cssText = 'position:fixed;inset:0;z-index:2147483646;background:#F2F4F1'; document.body.append(c); });`;
// the one-time code is blurred the moment it enters the DOM, so no frame shows it (j9)
const BLUR_CODE = `new MutationObserver(() => { for (const el of document.querySelectorAll('.phone .code')) if (el.style.filter !== 'blur(8px)') el.style.filter = 'blur(8px)'; }).observe(document, { childList: true, subtree: true });`;
// console pages: call ids cut to dots plus 4 characters, customer ids to C, dots and 2 digits (j4's mask, recorded)
const ID_RE = '\\b[0-9a-f]{8,}\\b';
const CID_RE = '\\bC(?!1234\\b)\\d{4}\\b';
const MASK_IDS = `const mask = (t) => t.replace(new RegExp(${JSON.stringify(ID_RE)}, 'g'), (m) => '••••••••' + m.slice(-4)).replace(/\\bCall (?=[0-9A-Za-z]*\\d)[0-9A-Za-z]{4}\\b/g, 'Call ••••').replace(new RegExp(${JSON.stringify(CID_RE)}, 'g'), (m) => 'C••' + m.slice(-2));
const run = () => {
  if (!document.body) return;
  const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n = w.nextNode(); n; n = w.nextNode()) { const m = mask(n.nodeValue); if (m !== n.nodeValue) n.nodeValue = m; }
  for (const el of document.body.querySelectorAll('*')) {
    const kids = [...el.childNodes];
    if (kids.length < 2 || kids.some((c) => c.nodeType !== 3)) continue;
    const all = kids.map((c) => c.nodeValue).join(''), m = mask(all);
    if (m !== all) { kids[0].nodeValue = m; for (const c of kids.slice(1)) c.nodeValue = ''; }
  }
};
new MutationObserver(run).observe(document, { childList: true, subtree: true, characterData: true });`;
// the status pill is 12 px at zoom 1. A constructed sheet: the customer page's CSP blocks a <style> tag
const BIGGER = () => { const sh = new CSSStyleSheet(); sh.replaceSync('.pill{zoom:1.2}'); document.adoptedStyleSheets = [...document.adoptedStyleSheets, sh]; };

test(`${ID} it remembers you: a preference in one verified chat, recalled in the next`, async ({ kase }) => {
  test.setTimeout(25 * 60 * 1000);
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this spends model calls and writes memory for a demo caller. Set DEMO_CONFIRM=1.');
  const persona = personaFrom(readFileSync(CALLERS, 'utf8'), PERSONA);
  const lifts = fenceLifts(persona.id);
  if (lifts) throw new Error(`refused: ${PERSONA} was erased less than an hour ago, so memory writes are fenced until ${new Date(lifts).toLocaleTimeString()}. Start the take after that (README, take order).`);
  const held = memRows("SELECT customer_id FROM mem WHERE text LIKE '%large print%'").filter((r) => r.customer_id === persona.id).length; // facts about this preference already held: a count only, never the text; other facts cannot answer the question
  if (held) throw new Error(`refused: ${PERSONA} already holds ${held} memory fact(s) on large print, so chat 2 could not prove it remembers chat 1. Erase ${PERSONA}, wait an hour, take again (README, take order).`);
  const lines = loadLines(ID);
  const log = { marker: 0, cues: [] };
  const opts = { dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 }; // >= 1.0 s between lines; captions in the top band
  const api = await request.newContext(); // the console API as supervisor: call ids only (never shown or logged)
  const apiCtx = { request: api };
  const mark = async (p) => { await p.evaluate(() => { document.body.style.paddingBottom = '64px'; }); await demoTag(p); }; // the Demo data tag for the whole video

  // everything on one customer page (j9's seat helpers)
  const seat = (page, n) => {
    const chat = page.getByRole('region', { name: 'Chat with us' });
    const bots = page.locator('.msg.bot .b');
    const typing = page.locator('.typing');
    const composer = page.locator('#msg').locator('xpath=ancestor::*[contains(@class,"comp")][1]');
    const secretForm = page.locator('#secret').locator('xpath=ancestor::*[contains(@class,"comp")][1]');
    const status = page.getByRole('status', { name: 'Verification status' });
    const settle = async () => { // typing dots gone and no new agent message for 1 s
      for (let seen = -1; ;) {
        await expect(typing).toHaveCount(0, { timeout: 120000 });
        const c = await bots.count();
        if (c === seen) return;
        seen = c;
        await pause(page, 1000);
      }
    };
    const reply = async (re, what, after, timeout = 120000) => { // the agent's latest message once there are more than `after` and it matches `re`
      await expect.poll(async () => (await bots.count()) > after && re.test((await bots.last().innerText().catch(() => '')).trim()) && (await typing.count()) === 0,
        { message: what, timeout, intervals: [200] }).toBe(true);
      await settle();
      return (await bots.last().innerText()).trim();
    };
    // typing is the beat's action; Enter comes after the line, so the typed text (dots for a secret) stays lit while it is spoken
    const typed = async (id, target, sel, text, o = { hold: 600 }) => {
      await n.show(id, target, async () => { await page.locator(sel).click(); await page.locator(sel).pressSequentially(text, { delay: 60 }); }, o);
      await page.keyboard.press('Enter');
    };
    const field = (label) => expect(page.getByLabel(label, { exact: true }), `the ${label} field appears`).toBeVisible({ timeout: 120000 });
    const pickLine = async (id) => {
      const radio = page.getByRole('radio', { name: /^Balance and recent activity/ });
      await expect(radio, 'the balance line is offered').toBeVisible({ timeout: 30000 });
      await n.show(id, radio.locator('xpath=ancestor::label[1]'), () => radio.check(), { actAt: 1800, hold: 1000, pad: 4 });
      await expect(radio).toBeChecked();
    };
    const ask = async (id, text) => { const before = await bots.count(); await typed(id, composer, '#msg', text); return before; };
    const endChat = async (id) => {
      const endBtn = chat.locator('header').getByRole('button', { name: 'End chat', exact: true });
      await n.show(id, endBtn, async () => {
        await endBtn.click();
        await clearPointer(page); // the confirm strip opens over the chat
        await page.getByRole('alert').filter({ hasText: 'End this chat?' }).getByRole('button', { name: 'End chat' }).click();
      }, { actAt: 900, hold: 1500 });
      await expect(chat.getByText('Chat ended'), 'the chat ended').toBeVisible({ timeout: 30000 });
    };
    let lastCode = '';
    // a secret typed in its own beat when it has a line id; without one it is typed straight after (an earlier line named it)
    const enter = async (id, text, o) => { if (id) return typed(id, secretForm, '#secret', text, o); await page.locator('#secret').pressSequentially(text, { delay: 60 }); await page.keyboard.press('Enter'); };
    const verify = async (ids) => { // { id, dob?, phone?, code?, verified? }: line ids
      await field('Customer ID');
      await typed(ids.id, secretForm, '#secret', persona.id);
      await expect(page.getByText('[customer ID withheld]').last()).toBeVisible({ timeout: 30000 });
      await settle();
      await field('Date of birth');
      await enter(ids.dob, persona.dob);
      await expect(page.getByText('[date of birth withheld]').last()).toBeVisible({ timeout: 30000 });
      await settle();
      const phone = page.getByRole('group', { name: /^Demo phone/ });
      await expect(phone, 'the demo phone panel is missing: the customer bundle must be the STACK_DEMO=1 build').toBeVisible({ timeout: 120000 });
      const code = page.locator('.phone .code');
      let digits = '';
      await expect.poll(async () => { digits = (await code.innerText().catch(() => '')).trim(); return /^\d{4,8}$/.test(digits) && digits !== lastCode; },
        { message: 'the demo phone shows a new code', timeout: 120000, intervals: [500] }).toBe(true);
      expect(await code.evaluate((el) => el.style.filter), 'the code is blurred').toBe('blur(8px)');
      lastCode = digits;
      if (ids.phone) await n.point(ids.phone, phone, { hold: 1500 });
      await field('One-time code');
      await enter(ids.code, digits, { hold: 1200 });
      await expect(status.getByText('We have confirmed it is you'), 'the chat is verified').toBeVisible({ timeout: 120000 });
      await expect(page.getByText(digits), 'the code is not echoed in the chat').toHaveCount(0);
      for (const v of [persona.id, persona.dob]) await expect(chat.getByText(v), 'no typed secret is shown in the chat').toHaveCount(0);
      if (ids.verified) { await status.evaluate((el) => el.scrollIntoView({ block: 'center' })); await n.point(ids.verified, status, { hold: 2500 }); }
    };
    return { bots, status, reply, pickLine, ask, endChat, verify };
  };

  const open = async (label) => {
    const { page } = await kase.open(label, { initScript: COVER + BLUR_CODE });
    page.setDefaultTimeout(30000); // no action may hang the take: a hang past the run's alarm would skip `finally`
    await page.goto(CALLER); // the only load of this seat; no zoom, each lit target is scrolled into view
    await page.evaluate(BIGGER);
    await mark(page);
    const tab = page.getByRole('tab', { name: 'Chat with us' }); // tabs exist only on narrow viewports; at 1280 both panels show
    if (await tab.isVisible()) await tab.click();
    await expect(page.getByRole('region', { name: 'Chat with us' })).toBeVisible({ timeout: 30000 });
    await page.bringToFront();
    pages.push(page);
    return page;
  };

  let call1 = '', call2 = '', ch = 0;
  const pages = [];
  try {
    await signIn(apiCtx, 'supervisor');
    const page = await open('customer');
    const n1 = narrator(kase, lines, { page, seat: 'customer', ...opts });
    const c = seat(page, n1);
    await n1.marker();

    await test.step('open', async () => {
      await card(page, { title: 'It remembers you', subtitle: 'Said once in one chat. Remembered in the next.', tag: 'Demo data' }, { n: n1, say: 'cold-1' });
      expect(await page.evaluate(() => getComputedStyle(document.getElementById('demo-caption')).fontSize), 'captions are 22 px').toBe('22px');
      await card(page, { title: 'It remembers you', subtitle: 'Synapse Bank and its customers are fictional.', tag: 'Demo data' }, { n: n1, say: 'title' });
    });

    await test.step('1 say it once', async () => {
      await chapterCard(page, n1, { num: ++ch, title: 'Say it once', subtitle: 'The customer\'s screen' }, { ms: 2400 });
      await c.pickLine('line');
      const live = await liveIds(apiCtx, CONSOLE);
      await c.ask('ask-balance', ASK);
      call1 = await newLiveCall(apiCtx, CONSOLE, live); // this chat's id, for the memory gate and the call page (never shown)
      await c.verify({ id: 'id-ask', dob: 'dob-ask', phone: 'phone', code: 'code', verified: 'verified' });
      // the specialist may answer while the status beat plays: the newest message counts once it gives the balance (the sentence; the bank seeds no accounts, so no figure is required)
      expect(await c.reply(BALANCE, 'the balance reply', (await c.bots.count()) - 1), 'the balance is given').toMatch(BALANCE);
      await kase.shot(page, '01-balance');
      await n1.point('balance-reply', c.bots.last(), { hold: 2000 });
      const b = await c.ask('ask-pref', PREF);
      await c.reply(/./, 'a reply to the preference', b);
      await c.endChat('end-chat');
      // a still end: mpdecimate drops the frames after it, so the off-camera wait below is not in the video
      await card(page, { title: 'Later', subtitle: 'The same customer, a fresh browser', tag: 'Demo data' }, { n: n1, say: 'later', keep: true });
    });

    // off camera, a gate, not narrated: chat 2 can prove recall only if chat 1 left a fact. The customer seat ends on "Chat ended"
    await test.step('the memory job for chat 1 (off camera)', async () => {
      const outcome = () => {
        const rows = memAudit(call1);
        if (rows.some((r) => ['fact_add', 'fact_update'].includes(r.action))) return 'added';
        if (rows.some((r) => r.action === 'memory.dup')) return 'dup';
        return 'wait';
      };
      const t0 = Date.now();
      await expect.poll(outcome, { message: 'the memory job wrote a fact for chat 1', timeout: JOB_WAIT_MS, intervals: [3000] }).not.toBe('wait').catch(() => {
        throw new Error(jobQueued(call1) ? 'the memory job for chat 1 is still queued: the extractor is not running (agent log: "memory extraction off")'
          : 'no fact was written for chat 1 and no job is queued: the transcript was not saved, the fence was up, or the model proposed no fact (README, "If the memory step fails")');
      });
      if (outcome() === 'dup') throw new Error(`${PERSONA} already holds this fact from an earlier take, so chat 2 would not prove chat 1. Erase ${PERSONA}, wait an hour, take again`);
      console.log(`memory job for chat 1: done after ${Math.round((Date.now() - t0) / 1000)} s (off camera)`);
    });

    await test.step('2 the next chat', async () => {
      const p2 = await open('customer2'); // a fresh browser: a new session, as a customer coming back later
      const n2 = narrator(kase, lines, { page: p2, seat: 'customer2', ...opts });
      const c2 = seat(p2, n2);
      await n2.marker();
      await chapterCard(p2, n2, { num: ++ch, title: 'The next chat', subtitle: 'The customer\'s screen' }, { ms: 2400 });
      await expect(c2.status.getByText('Not yet verified'), 'the new chat starts unverified').toBeVisible();
      await c2.pickLine('line-2');
      const live = await liveIds(apiCtx, CONSOLE);
      await c2.ask('ask-balance-2', ASK2);
      call2 = await newLiveCall(apiCtx, CONSOLE, live);
      await c2.verify({ id: 'id-2' }); // one line names all three steps
      // the balance first, as in chat 1: by then the recall pack (fetched in the background once verified) is in the record
      await c2.reply(BALANCE, 'the balance reply in chat 2', (await c2.bots.count()) - 1);
      const b = await c2.ask('ask-recall', RECALL);
      const w = await n2.say('wait-reply', { wait: false });
      const r = await c2.reply(/large print|letter/i, 'the recall reply', b);
      await w.done();
      expect(r, 'the reply names the preference from chat 1 (the question did not)').toMatch(/large print/i);
      await kase.shot(p2, '02-recall');
      await n2.point('recall-reply', c2.bots.last(), { hold: 3000 });
      await c2.endChat('end-chat-2');
    });

    await test.step('3 on the record', async () => {
      const sup = await kase.open('supervisor', { initScript: COVER + MASK_IDS });
      const s = sup.page;
      s.setDefaultTimeout(30000);
      await signIn(sup.context, 'supervisor');
      await s.goto(`${CONSOLE}/wall/${call1}`); // an ended chat: opened by its address
      const turns = s.getByTestId('call-detail-turn');
      await expect(turns.first(), 'chat 1\'s transcript is shown').toBeVisible({ timeout: 30000 });
      await mark(s);
      await s.bringToFront();
      const ns = narrator(kase, lines, { page: s, seat: 'supervisor', ...opts });
      await ns.marker();
      await chapterCard(s, ns, { num: ++ch, title: 'On the record', subtitle: 'The supervisor\'s screen' }, { ms: 2400 });
      const clean = async (what) => { // no customer id or date of birth in the transcript
        const flat = squash((await turns.allInnerTexts()).join(' '));
        for (const [k, v] of [['customer id', persona.id], ['date of birth', persona.dob]]) expect(flat, `${what}: the ${k} is not in the transcript`).not.toContain(squash(v));
      };
      await clean('chat 1');
      const asked = turns.filter({ hasText: /large print/i }).first();
      await expect(asked, 'chat 1 holds the request').toContainText('send my letters in large print');
      await asked.evaluate((el) => el.scrollIntoView({ block: 'center' }));
      await kase.shot(s, '03-chat-1');
      await ns.point('sup-first', asked, { hold: 2000 });

      await s.goto(`${CONSOLE}/wall/${call2}`); // the cover hides the page until the card
      await mark(s); // a new page load: padding and the Demo data tag again
      await card(s, { title: 'The next chat', subtitle: 'Its call page', tag: 'Demo data' }, { n: ns, say: 'sup-cut' });
      await expect(turns.first(), 'chat 2\'s transcript is shown').toBeVisible({ timeout: 30000 });
      const dt = s.locator('dt').filter({ hasText: /^Verification$/ }), dd = dt.locator('xpath=following-sibling::dd[1]');
      await expect(dd, 'chat 2 is verified').toContainText('Verified');
      await ns.point('sup-verified', dd, { hold: 1500 });
      await clean('chat 2');
      const question = turns.filter({ hasText: RECALL }).first();
      await expect(question, 'chat 2 holds the question').toBeVisible();
      expect(await question.innerText(), 'the question does not say large print').not.toMatch(/large print/i);
      await question.evaluate((el) => el.scrollIntoView({ block: 'center' }));
      await ns.point('sup-question', question, { hold: 1500 });
      const all = await turns.allInnerTexts();
      const qAt = all.findIndex((t) => t.includes(RECALL)), rAt = all.findIndex((t, i) => i > qAt && /large print/i.test(t));
      expect(rAt, 'a later turn of chat 2 names large print').toBeGreaterThan(qAt);
      const answer = turns.nth(rAt);
      await answer.evaluate((el) => el.scrollIntoView({ block: 'center' }));
      await kase.shot(s, '04-chat-2');
      await ns.point('sup-reply', answer, { hold: 2500 });
      const withheld = turns.filter({ hasText: /customer ID withheld/i }).first();
      await expect(withheld, 'the Customer ID shows as withheld').toBeVisible();
      await expect(turns.filter({ hasText: /date of birth withheld/i }).first(), 'the date of birth shows as withheld').toBeVisible();
      await withheld.evaluate((el) => el.scrollIntoView({ block: 'center' }));
      await ns.point('sup-withheld', withheld, { hold: 2000 });
      const end = { title: 'It remembers you', subtitle: 'Said once in a verified chat, recalled in the next verified chat. Try it: GUIDE.md', tag: 'Demo data' };
      await card(s, end, { n: ns, say: 'limits', keep: true }); // the video ends on it
      await pause(s, 800);
    });
  } finally {
    writeCueLog(kase.dir, log); // one cue log for the three seats
    for (const p of pages) { // a live chat left behind fails the next take's call-id lookups
      await p.evaluate(() => { const c = document.getElementById('demo-card'); if (c) c.style.pointerEvents = 'none'; }).catch(() => {});
      await endCallerChat(p);
    }
    await api.dispose();
  }
});
