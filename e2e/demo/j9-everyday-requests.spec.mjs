// Demo j9: everyday requests and memory, narrated, the customer's screen only. One customer chats on four lines in turn: Branch hours and fees
// (a cited answer), Loans and rates (a cited rate), Dispute a charge (handed to a person: the queue), Balance and recent activity (verified
// in the private field, balance, recent payments, and a preference: letters in large print). After that chat the post-call memory job writes
// a fact (memory audit log, read-only on the host). A second balance chat, verified again, is asked about letters and answers "large print".
// Two seats: `customer` (chats 1 to 4) and `customer2` (a fresh browser, chat 5). The memory job runs between them, off camera (README).
// Proof moments: Sources under the hours and rate replies, "Waiting for a person", "We have confirmed it is you", the balance and activity
// replies, the memory audit row for chat 4 (fact_add or fact_update), and "large print" in chat 5's reply. Storyboard: demos/j9-everyday-requests/README.md.
// Spends model calls. Changes: five chat records, one queued and abandoned chat, memory facts for the persona. No bank write (balance is read-only).
// Refuses without DEMO_CONFIRM=1, and before the marker when the persona's memory fence (1 hour after an erasure) is still up.
// Run (headed, from e2e/): DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md npx playwright test -c demo/playwright.config.mjs --headed demo/j9-everyday-requests.spec.mjs
// Then: node scripts/demo_narrated_mux.mjs $DEMO_OUT/j9-everyday-requests demos/j9-everyday-requests/j9-everyday-requests-demo.mp4 --seat customer=$DEMO_OUT/j9-everyday-requests/customer.webm --seat customer2=$DEMO_OUT/j9-everyday-requests/customer2.webm
// Live only: the caller page has no fixture that serves several lines, Sources or memory. Persona values are read at run time from the seeded
// callers file and never printed; the one-time code is blurred the moment it is drawn.
import { readFileSync, existsSync } from 'node:fs';
import { execFileSync } from 'node:child_process';
import { request } from '@playwright/test';
import { test, expect, signIn, CALLER, CONSOLE } from './lib.mjs';
import { narrator, loadLines, writeCueLog } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { pause, demoTag, clearPointer } from './ui.mjs';
import { liveIds, newLiveCall } from './sv-lib.mjs';

const ID = 'j9-everyday-requests';
const REPO = new URL('../..', import.meta.url).pathname;
const CALLERS = process.env.DEMO_CALLERS ?? `${REPO}/.secrets/demo/seed-callers.env`;
const PERSONA = process.env.DEMO_PERSONA ?? 'Ana Demo'; // C2001, the enrolled demo caller (demo.md A12); balance is read-only, so no reseed is needed
const STACK = process.env.DEMO_STACK_DIR ?? `${REPO}/results/stack`; // the live stack's bind mounts (memory/memory.db, memory/audit.jsonl), read only
const FENCE_MS = 60 * 60 * 1000; // synapse/memory/app.py FORGET_FENCE: an erased customer's memory writes are refused for 1 hour
const JOB_WAIT_MS = Number(process.env.DEMO_JOB_WAIT_MS ?? 300000); // the extractor claims a job within 30 s idle, then one model call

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

// read-only queries of the memory service's database on the host; rows as JSON, nothing printed
const memRows = (sql) => JSON.parse(execFileSync('sqlite3', ['-readonly', '-json', `${STACK}/memory/memory.db`, sql], { encoding: 'utf8' }) || '[]');
// when the 1-hour fence of an erasure lifts for this customer (0: no fence). The id is compared here, never put in the query or a log
const fenceLifts = (customerId) => {
  const row = memRows('SELECT customer_id, ts FROM forgotten').find((r) => r.customer_id === customerId);
  const until = row ? Date.parse(row.ts) + FENCE_MS : 0;
  return until > Date.now() ? until : 0;
};
const BALANCE = /balance[^.?!]*\d|(£|\$|€)\s?\d/i;
const HEX = /^[0-9a-f]{32}$/; // call ids are token_hex(16): checked before one goes into a query
const jobQueued = (callId) => HEX.test(callId) && memRows(`SELECT count(*) AS n FROM jobs WHERE call_id='${callId}'`)[0].n > 0;
// the memory audit rows of one call: actions, call and fact ids, counts; never text or customer ids (ADR 0100)
const memAudit = (callId) => {
  const f = `${STACK}/memory/audit.jsonl`;
  if (!existsSync(f)) return [];
  return readFileSync(f, 'utf8').split('\n').filter(Boolean).map((l) => { try { return JSON.parse(l); } catch { return {}; } }).filter((r) => r.call_id === callId);
};

// the one-time code is blurred the moment it enters the DOM, so no frame shows it
const BLUR_CODE = `new MutationObserver(() => { for (const el of document.querySelectorAll('.phone .code')) if (el.style.filter !== 'blur(8px)') el.style.filter = 'blur(8px)'; }).observe(document, { childList: true, subtree: true });`;
// the status pill and Sources are 12 px at zoom 1. A constructed sheet: the customer page's CSP blocks a <style> tag
const BIGGER = () => { const sh = new CSSStyleSheet(); sh.replaceSync('.pill{zoom:1.2} .msg .srcs li{zoom:1.4}'); document.adoptedStyleSheets = [...document.adoptedStyleSheets, sh]; };

test(`${ID} everyday requests and memory: hours, a rate, a dispute, a balance, then a chat that remembers`, async ({ kase }) => {
  test.setTimeout(30 * 60 * 1000);
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this spends model calls and writes memory for a demo caller. Set DEMO_CONFIRM=1.');
  const persona = personaFrom(readFileSync(CALLERS, 'utf8'), PERSONA);
  const lifts = fenceLifts(persona.id);
  if (lifts) throw new Error(`refused: ${PERSONA} was erased less than an hour ago, so memory writes are fenced until ${new Date(lifts).toLocaleTimeString()}. Start the take after that (README, take order).`);
  const held = memRows('SELECT customer_id FROM fact_map').filter((r) => r.customer_id === persona.id).length; // a count only, never the text
  if (held) throw new Error(`refused: ${PERSONA} already holds ${held} memory fact(s), so chat 6 could not prove it remembers chat 4. Erase ${PERSONA} on the Privacy page, wait an hour, take again (README, take order)`);
  const lines = loadLines(ID);
  const log = { marker: 0, cues: [] };
  const opts = { dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 }; // >= 1.0 s between lines; captions in the top band
  const sup = await request.newContext(); // the console API only (call ids for the memory log); no page, no video
  const api = { request: sup };

  // everything on one customer page: the selectors, waits and beats of a chat (j1's pattern)
  const seat = (page, n) => {
    const chat = page.getByRole('region', { name: 'Chat with us' });
    const bots = page.locator('.msg.bot .b');
    const typing = page.locator('.typing');
    const composer = page.locator('#msg').locator('xpath=ancestor::*[contains(@class,"comp")][1]');
    const secretForm = page.locator('#secret').locator('xpath=ancestor::*[contains(@class,"comp")][1]');
    const status = page.getByRole('status', { name: 'Verification status' });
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
    // the agent's latest message once there are more than `after` and it matches `re`, typing done
    const reply = async (re, what, after, timeout = 120000) => {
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
    const pickLine = async (id, name) => { // the line radio in the Call us panel also sets the chat's line (useCaller: start('chat', s.line))
      const radio = page.getByRole('radio', { name: new RegExp(`^${name}`) });
      await expect(radio, `the line "${name}" is offered`).toBeVisible({ timeout: 30000 });
      await n.show(id, page.locator('label', { has: radio }), () => radio.check(), { actAt: 1800, hold: 1000, pad: 4 });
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
    const fresh = async () => {
      const again = chat.getByRole('button', { name: 'Start a new chat' });
      await n.show('new-chat', again, async () => { await clearPointer(page); await again.click(); }, { actAt: 1800, hold: 800 });
      await expect(status.getByText('Not yet verified'), 'a new chat starts unverified').toBeVisible({ timeout: 30000 });
    };
    // the reply with Sources, after `before` agent messages
    const sourced = async (before, what) => {
      const last = page.locator('.msg.bot').last(), sources = last.getByRole('list', { name: 'Sources' });
      await expect.poll(async () => (await bots.count()) > before && (await sources.count()) > 0 && (await typing.count()) === 0,
        { message: `${what}: a reply that lists Sources (a reply without them fails the take; it is not retried on camera)`, timeout: 120000, intervals: [300] }).toBe(true);
      await settle();
      await expect(page.locator('.msg.bot').last().getByRole('list', { name: 'Sources' }), `${what}: the last reply is the sourced one`).toBeVisible();
      return { text: (await bots.last().innerText()).trim(), sources: page.locator('.msg.bot').last().getByRole('list', { name: 'Sources' }) };
    };
    // the private-field verification of j1: Customer ID, Date of birth, the demo phone's code (blurred), then the status
    let lastCode = '';
    const verify = async (said) => { // line ids in order: id, dob, [phone], code, verified
      const ids = said.length === 5 ? { id: said[0], dob: said[1], phone: said[2], code: said[3], verified: said[4] } : { id: said[0], dob: said[1], code: said[2], verified: said[3] };
      await field('Customer ID');
      await typed(ids.id, secretForm, '#secret', persona.id);
      await expect(page.getByText('[customer ID withheld]').last()).toBeVisible({ timeout: 30000 });
      await settle();
      await field('Date of birth');
      await typed(ids.dob, secretForm, '#secret', persona.dob);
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
      await typed(ids.code, secretForm, '#secret', digits, { hold: 1200 });
      await expect(status.getByText('We have confirmed it is you'), 'the chat is verified').toBeVisible({ timeout: 120000 });
      await expect(page.getByText(digits), 'the code is not echoed in the chat').toHaveCount(0);
      for (const v of [persona.id, persona.dob]) await expect(chat.getByText(v), 'no typed secret is shown in the chat').toHaveCount(0);
      await status.evaluate((el) => el.scrollIntoView({ block: 'center' }));
      await n.point(ids.verified, status, { hold: 2500 });
    };
    return { chat, bots, composer, status, settle, reply, pickLine, ask, endChat, fresh, sourced, verify };
  };

  const open = async (label) => {
    const { page } = await kase.open(label, { initScript: BLUR_CODE });
    page.setDefaultTimeout(30000); // no action may hang the take: a hang past the run's alarm would skip `finally`
    await page.goto(CALLER); // no zoom: the page is read at its own size; each lit target is scrolled into view
    await page.evaluate(BIGGER);
    await page.evaluate(() => { document.body.style.paddingBottom = '64px'; });
    await demoTag(page); // the Demo data tag stays on screen for the whole video
    const tab = page.getByRole('tab', { name: 'Chat with us' }); // tabs exist only on narrow viewports; at 1280 both panels show
    if (await tab.isVisible()) await tab.click();
    await expect(page.getByRole('region', { name: 'Chat with us' })).toBeVisible({ timeout: 30000 });
    await page.bringToFront();
    return page;
  };

  try {
    await signIn(api, 'supervisor');
    const page = await open('customer');
    const n1 = narrator(kase, lines, { page, seat: 'customer', ...opts });
    const c = seat(page, n1);
    await n1.marker();

    await test.step('open: the outcome, the title, the problem', async () => {
      await card(page, { title: 'Everyday questions, answered in chat', subtitle: 'And the next chat remembers the last one', tag: 'Demo data' }, { n: n1, say: ['cold-1', 'cold-2'] });
      const px = await page.evaluate(() => getComputedStyle(document.getElementById('demo-caption')).fontSize);
      expect(px, 'captions are 22 px').toBe('22px');
      await card(page, { title: 'Everyday requests and memory', subtitle: 'Synapse Bank and its customers are fictional.', tag: 'Demo data' }, { n: n1, say: 'title' });
      await n1.say('problem');
      await n1.point('scope', page.getByRole('group', { name: 'What is your call about?' }), { hold: 1500 }); // the line chooser (LineChooser.tsx)
    });

    await test.step('1 opening hours', async () => {
      await chapterCard(page, n1, { num: 1, title: 'Opening hours', subtitle: 'The customer\'s screen. No sign-in needed.' }, { ms: 2400 });
      await c.pickLine('line-hours', 'Branch hours and fees');
      const before = await c.ask('ask-hours', 'When is a branch open on Saturday?');
      const w = await n1.say('wait-reply', { wait: false });
      const r = await c.sourced(before, 'hours');
      await w.done();
      expect(r.text, 'the reply gives Saturday hours').toMatch(/(?<!\d)9(?!\d)|\bnine\b/i); // "9am", "9:00" or "nine"
      await kase.shot(page, '01-hours');
      await n1.point('hours-reply', c.bots.last(), { hold: 2000 });
      await n1.point('hours-sources', r.sources, { hold: 3000 });
      await c.endChat('end-chat');
    });

    await test.step('2 a rate', async () => {
      await chapterCard(page, n1, { num: 2, title: 'A loan rate', subtitle: 'The customer\'s screen' }, { ms: 2400 });
      await c.fresh();
      await c.pickLine('line-loans', 'Loans and rates');
      const before = await c.ask('ask-rate', 'What is the interest rate on a personal loan?');
      const w = await n1.say('wait-reply', { wait: false });
      const r = await c.sourced(before, 'rate');
      await w.done();
      expect(r.text, 'the reply quotes a rate as a percentage').toMatch(/\d+(\.\d+)?\s?%/);
      await kase.shot(page, '02-rate');
      await n1.point('rate-reply', c.bots.last(), { hold: 2000 });
      await n1.point('rate-sources', r.sources, { hold: 3000 });
      await c.endChat('end-chat');
    });

    await test.step('3 a dispute goes to a person', async () => {
      await chapterCard(page, n1, { num: 3, title: 'Dispute a charge', subtitle: 'The customer\'s screen' }, { ms: 2400 });
      await c.fresh();
      await c.pickLine('line-dispute', 'Dispute a charge');
      await c.ask('ask-dispute', 'A card payment on my account looks wrong. I want to dispute it.');
      const w = await n1.say('dispute-wait', { wait: false });
      const queued = c.chat.getByText('Waiting for a person');
      await expect(queued, 'the chat is queued for a person (an agent Ready on the desk would take it: keep the desk empty)').toBeVisible({ timeout: 120000 });
      await w.done();
      await kase.shot(page, '03-queued');
      await n1.point('dispute-queue', queued.locator('xpath=ancestor::*[@role="status"][1]').or(queued).first(), { hold: 3000 });
      await c.endChat('dispute-end');
    });

    let call1 = '';
    await test.step('4 a balance, and a preference', async () => {
      await chapterCard(page, n1, { num: 4, title: 'A balance', subtitle: 'The customer\'s screen. This line checks who is asking.' }, { ms: 2400 });
      await c.fresh();
      await c.pickLine('line-balance', 'Balance and recent activity');
      const live = await liveIds(api, CONSOLE);
      await c.ask('ask-balance', 'What is my balance, please?');
      call1 = await newLiveCall(api, CONSOLE, live); // this chat's id, for the memory log (never shown)
      await c.verify(['id-ask', 'dob-ask', 'phone', 'code', 'verified']);
      // the specialist may answer while the status beat plays: the newest message counts once it names a balance with a figure (a hand-off line has none)
      const bal = await c.reply(BALANCE, 'the balance reply with a figure (an amount shown as withheld is a defect: report it)', (await c.bots.count()) - 1);
      expect(bal, 'the balance is given').toMatch(BALANCE);
      await kase.shot(page, '04-balance');
      await n1.point('balance-reply', c.bots.last(), { hold: 2500 });
      const b2 = await c.ask('ask-activity', 'Can you list my recent payments?');
      const act = await c.reply(/payment|transaction|paid|spent|activity/i, 'the recent activity reply', b2);
      expect(act).toMatch(/payment|transaction|paid|spent|activity/i);
      await n1.point('activity-reply', c.bots.last(), { hold: 2500 });
      const b3 = await c.ask('ask-pref', 'One more thing: please send my letters in large print from now on.');
      await c.reply(/./, 'a reply to the preference', b3);
      await n1.point('pref-reply', c.bots.last(), { hold: 2000 });
      await c.endChat('end-chat');
      await chapterCard(page, n1, { num: 5, title: 'Between chats', subtitle: 'Off the customer\'s screen: the memory service', tag: 'Demo data' }, { say: ['job-1', 'job-2', 'job-wait'], keep: true }); // the seat ends on this still card
    });

    // off camera: the post-call job for chat 4. The customer seat ends here; the next seat starts when the job has written
    let added = 0;
    await test.step('the memory job for chat 4 (off camera)', async () => {
      const outcome = () => {
        const rows = memAudit(call1);
        if (rows.some((r) => ['fact_add', 'fact_update'].includes(r.action))) return 'added';
        if (rows.some((r) => r.action === 'memory.dup')) return 'dup';
        return 'wait';
      };
      const t0 = Date.now();
      await expect.poll(outcome, { message: 'the memory job wrote a fact for chat 4', timeout: JOB_WAIT_MS, intervals: [3000] }).not.toBe('wait').catch(() => {
        throw new Error(jobQueued(call1) ? 'the memory job for chat 4 is still queued: the extractor is not running (agent log: "memory extraction off")'
          : 'no fact was written for chat 4 and no job is queued: the transcript was not saved, the fence was up, or the model proposed no fact. Read the README, "If the memory step fails"');
      });
      if (outcome() === 'dup') throw new Error(`${PERSONA} already holds this fact from an earlier take, so chat 5 would not prove chat 4. Erase ${PERSONA}, wait an hour, take again`);
      added = memAudit(call1).filter((r) => ['fact_add', 'fact_update'].includes(r.action)).length;
      console.log(`memory job for chat 4: ${added} fact row(s) after ${Math.round((Date.now() - t0) / 1000)} s (trimmed: off camera)`);
    });

    await test.step('6 the next chat remembers', async () => {
      const p2 = await open('customer2'); // a fresh browser: a new session, as a customer coming back later
      const n2 = narrator(kase, lines, { page: p2, seat: 'customer2', ...opts });
      const c2 = seat(p2, n2);
      await n2.marker();
      await card(p2, { title: `${added === 1 ? 'A fact' : `${added} facts`} added after chat 4`, subtitle: 'From the memory service\'s audit log. Each row holds ids and counts, never the fact\'s text.', tag: 'Demo data' }, { n: n2, say: 'job-done' });
      await chapterCard(p2, n2, { num: 6, title: 'The next chat remembers', subtitle: 'The customer\'s screen, later' }, { ms: 2400 });
      await c2.pickLine('line-balance-2', 'Balance and recent activity');
      await c2.ask('ask-balance-2', 'Hello again. What is my balance, please?');
      await c2.verify(['id-2', 'dob-2', 'code-2', 'verified-2']);
      // the balance first, as in chat 4: by then the recall pack (fetched in the background once verified, RECALL_WAIT 5 s) is in the record
      await c2.reply(BALANCE, 'the balance reply in chat 6', (await c2.bots.count()) - 1);
      await n2.point('balance-reply-2', c2.bots.last(), { hold: 2000 });
      const b = await c2.ask('ask-recall', 'Do you have a note of how I like my letters sent?');
      const w = await n2.say('wait-reply', { wait: false });
      const r = await c2.reply(/large print|letter/i, 'the recall reply', b);
      await w.done();
      expect(r, 'the reply names the preference from chat 4 (the question did not)').toMatch(/large print/i);
      await kase.shot(p2, '06-recall');
      await n2.point('recall-reply', c2.bots.last(), { hold: 3500 });
      await c2.endChat('end-chat');
      const tail = { title: 'Everyday requests and memory', subtitle: 'What this does not show: a person taking the dispute (j3), a replacement card (j1), a voice call, memory being erased (j6), the memory job on a staff screen (there is none), a real bank.', tag: 'Demo data' };
      await card(p2, tail, { n: n2, say: ['limits', 'next'], keep: true }); // the video ends on it
      await pause(p2, 800);
    });
  } finally {
    writeCueLog(kase.dir, log); // one cue log for both seats (markers.customer, markers.customer2)
    await sup.dispose();
  }
});
