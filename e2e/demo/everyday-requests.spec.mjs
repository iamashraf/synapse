// Demo everyday-requests: one customer asks three everyday things in chat, each on its own line, then a supervisor checks the answers.
// Customer seat: Branch hours and fees (Saturday hours, Sources), Loans and rates (a percentage, Sources), Balance and recent activity
// (Customer ID and date of birth in the private field, the demo phone's code, "We have confirmed it is you", then the balance).
// Supervisor seat: the Answers page, the rate answer "Grounded", its detail "Citation: Pass" and the passage marked "Cited".
// Storyboard and owner steps: demos/everyday-requests/README.md. Hand steps: demos/everyday-requests/GUIDE.md.
// Prerequisite, checked before the marker: guide-opening-hours-contact and personal-loan approved for Everyone, personal-loan with topic
// Lending (an admin API read, off camera). The spec refuses early with the owner step when either is missing.
// Live writes: three chats (model calls, call records), one verified chat for the persona (a memory job may save an episode for it).
// No bank write (the balance is read only), no document or setting change.
// Live only: the customer page has no fixture. Refuses without DEMO_CONFIRM=1.
// Run (headed, from e2e/): DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md npx playwright test -c demo/playwright.config.mjs --headed demo/everyday-requests.spec.mjs
// Mux: node scripts/demo_narrated_mux.mjs $DEMO_OUT/everyday-requests demos/everyday-requests/everyday-requests-demo.mp4 \
//   --seat customer=$DEMO_OUT/everyday-requests/customer.webm --seat supervisor=$DEMO_OUT/everyday-requests/supervisor.webm
// Persona values are read at run time from the seeded callers file and never printed; the one-time code is blurred the moment it is drawn.
import { readFileSync } from 'node:fs';
import { request } from '@playwright/test';
import { test, expect, signIn, CALLER, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, writeCueLog } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { pause, demoTag, clearPointer } from './ui.mjs';
import { liveIds, newLiveCall, getJson } from './sv-lib.mjs';

const ID = 'everyday-requests';
const REPO = new URL('../..', import.meta.url).pathname;
const CALLERS = process.env.DEMO_CALLERS ?? `${REPO}/.secrets/demo/seed-callers.env`;
// Cy Demo (C2003): not Ana Demo (C2001), whose memory it-remembers-you needs clean; not Bo Demo (C2002), whose date of birth check fails by design
const PERSONA = process.env.DEMO_PERSONA ?? 'Cy Demo';
const HOURS_Q = 'When is a branch open on Saturday?';
const RATE_Q = 'What is the lowest interest rate on a personal loan?'; // one short rate: the plain question listed every band (amounts masked), a ten thousand pound loan was not in sources
// the two bank documents the answers need (knowledge/docs/); README "Owner steps" says how an admin approves them
const NEEDED = [{ id: 'guide-opening-hours-contact', tag: null }, { id: 'personal-loan', tag: 'lending' }];
const BALANCE_Q = 'What is my balance? I can confirm who I am.'; // the plain ask got "I can't look up balances" from the line's front door (rehearsal 1)
const BALANCE = /\byour balance (is|of)\b|(£|\$|€)\s?\d/i; // the sentence, not the amount: the same reply read "[number withheld] pounds" and "zero pounds" (Cy Demo has no accounts)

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

// what is missing for the take, as owner steps; [] when both documents are searchable as needed
function missingDocs(documents, needed = NEEDED) {
  const out = [];
  for (const { id, tag } of needed) {
    const d = documents.find((x) => x.id === id);
    if (!d || d.status !== 'approved') out.push(`${id} is ${d ? d.status : 'not uploaded'}: upload knowledge/docs/${id}.md without its front matter and approve it`);
    else if (d.audience !== 'public') out.push(`${id} is for verified callers only: it must be for Everyone`);
    else if (tag && !(d.tags ?? []).includes(tag)) out.push(`${id} has no topic ${tag}: the Loans and rates line finds only tagged lending documents`);
  }
  return out;
}

// the one-time code is blurred the moment it enters the DOM, so no frame shows it
const BLUR_CODE = `new MutationObserver(() => { for (const el of document.querySelectorAll('.phone .code')) if (el.style.filter !== 'blur(8px)') el.style.filter = 'blur(8px)'; }).observe(document, { childList: true, subtree: true });`;
// call ids and trace ids on the staff page are cut to dots plus their last 4 characters as they enter the DOM (j5's pattern)
const BLUR_IDS = `const mask = (t) => t.replace(/[0-9a-f]{12,}/g, (m) => '••••••••' + m.slice(-4));
const run = () => {
  if (!document.body) return;
  const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n = w.nextNode(); n; n = w.nextNode()) { const m = mask(n.nodeValue); if (m !== n.nodeValue) n.nodeValue = m; }
};
new MutationObserver(run).observe(document, { childList: true, subtree: true, characterData: true });`;
// small text a beat names is zoomed with a constructed sheet (the CSP may block a <style> tag)
const zoom = (page, css) => page.evaluate((c) => { const sh = new CSSStyleSheet(); sh.replaceSync(c); document.adoptedStyleSheets = [...document.adoptedStyleSheets, sh]; }, css);

test(`${ID} everyday requests: hours, a loan rate and a balance in chat, then the answers page`, async ({ kase }) => {
  test.setTimeout(20 * 60 * 1000);
  if (FIXTURES) throw new Error('refused: live only. The customer page has no fixture that serves lines, Sources or verification.');
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this spends model calls and starts three live chats. Set DEMO_CONFIRM=1.');
  const persona = personaFrom(readFileSync(CALLERS, 'utf8'), PERSONA);
  const lines = loadLines(ID);
  const log = { marker: 0, cues: [] };
  const opts = { dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 }; // >= 1.0 s between lines; captions in the top band

  // off camera, before any marker: the documents the answers need. An admin API session only; no page, no video, nothing written
  const adm = await request.newContext();
  try {
    await signIn({ request: adm }, 'admin');
    const r = await adm.get(`${CONSOLE}/api/documents`);
    expect(r.status(), 'the admin can list documents').toBe(200);
    const missing = missingDocs((await r.json()).documents);
    if (missing.length) throw new Error(`refused before the take: ${missing.join('; ')}. See README, Owner steps. Nothing was changed.`);
  } finally { await adm.dispose(); }

  const sup = await kase.open('supervisor', { initScript: BLUR_IDS });
  const s = sup.page;
  const { page } = await kase.open('customer', { initScript: BLUR_CODE });
  for (const p of [s, page]) p.setDefaultTimeout(30000); // no action may hang the take: a hang past the run's alarm would skip `finally`
  const mark = async (p) => { await p.evaluate(() => { document.body.style.paddingBottom = '64px'; }); await demoTag(p); }; // the Demo data tag stays for the whole video
  const nc = narrator(kase, lines, { page, seat: 'customer', ...opts });
  const ns = narrator(kase, lines, { page: s, seat: 'supervisor', ...opts });

  // the customer page's selectors and beats (j1's recorded chat and verification, j9's line picking)
  const chat = page.getByRole('region', { name: 'Chat with us' });
  const bots = page.locator('.msg.bot .b');
  const typing = page.locator('.typing');
  const composer = page.locator('#msg').locator('xpath=ancestor::*[contains(@class,"comp")][1]');
  const secretForm = page.locator('#secret').locator('xpath=ancestor::*[contains(@class,"comp")][1]');
  const status = page.getByRole('status', { name: 'Verification status' });
  let chatOpen = false;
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
  // typing is the beat's action; Enter comes after the line, so the typed text (dots for a secret) stays lit while it is spoken
  const typed = async (id, target, sel, text, o = { hold: 600 }) => {
    await nc.show(id, target, async () => { await page.locator(sel).click(); await page.locator(sel).pressSequentially(text, { delay: 60 }); }, o);
    await page.keyboard.press('Enter');
    chatOpen = true;
  };
  const field = (label) => expect(page.getByLabel(label, { exact: true }), `the ${label} field appears`).toBeVisible({ timeout: 120000 });
  const pickLine = async (id, name) => { // the line radio (LineChooser) sets the line the next chat starts on (useCaller: transport.start('chat', s.line))
    const radio = page.getByRole('radio', { name: new RegExp(`^${name}`) });
    await expect(radio, `the line "${name}" is offered`).toBeVisible({ timeout: 30000 });
    await nc.show(id, radio.locator('xpath=ancestor::label[1]'), () => radio.check(), { actAt: 1800, hold: 1000, pad: 4 });
    await expect(radio).toBeChecked();
  };
  const endChat = async () => {
    await chat.locator('header').getByRole('button', { name: 'End chat', exact: true }).click();
    await clearPointer(page); // the confirm strip opens over the chat
    await page.getByRole('alert').filter({ hasText: 'End this chat?' }).getByRole('button', { name: 'End chat' }).click();
    await expect(chat.getByText('Chat ended'), 'the chat ended').toBeVisible({ timeout: 30000 });
    chatOpen = false;
  };
  // a reply after `before` agent messages that lists Sources, typing done
  const sourced = async (before, what) => {
    const sources = page.locator('.msg.bot').last().getByRole('list', { name: 'Sources' });
    await expect.poll(async () => (await bots.count()) > before && (await sources.count()) > 0 && (await typing.count()) === 0,
      { message: `${what}: a reply that lists Sources (a reply without them fails the take; it is not retried on camera)`, timeout: 120000, intervals: [300] }).toBe(true)
      .catch(async (e) => { await kase.shot(page, `fail-${what}-no-sources`); throw e; }); // the chat as it stood, before `finally` ends it
    await settle();
    await expect(sources, `${what}: the last reply is the sourced one`).toBeVisible();
    await sources.evaluate((el) => el.scrollIntoView({ block: 'center' }));
    return { text: (await bots.last().innerText()).trim(), sources };
  };
  // ask on the current line; returns the call id of the chat it starts (for the answers check) and the agent message count before it
  const ask = async (id, text) => {
    const live = chatOpen ? null : await liveIds(sup.context, CONSOLE);
    const before = await bots.count();
    await page.evaluate(() => window.scrollTo(0, 0)); // the chat log in view while the reply arrives (a line pick lower down scrolls it away)
    await typed(id, composer, '#msg', text);
    return { before, call: live ? await newLiveCall(sup.context, CONSOLE, live) : null };
  };
  const answerOf = async (call, what) => { // the call's grounded answer record, polled off camera (written about 1 s after the chat ends)
    let hit = null;
    await expect.poll(async () => {
      hit = (await getJson(sup.context, CONSOLE, `/api/answers?call_id=${call}`)).answers.find((a) => a.status === 'cited' && a.cited.length > 0) ?? null;
      return Boolean(hit);
    }, { message: `${what}: a grounded answer record for the chat`, timeout: 60000, intervals: [2000] }).toBe(true);
    return hit;
  };

  try {
    await signIn(sup.context, 'supervisor'); // the console API for call ids, then the supervisor's seat
    await page.goto(CALLER); // no zoom: the page is read at its own size; each lit target is scrolled into view
    await zoom(page, '.pill{zoom:1.2} .msg .srcs li{zoom:1.4}'); // the status pill and Sources are 12 px at zoom 1
    await mark(page);
    const tab = page.getByRole('tab', { name: 'Chat with us' }); // tabs exist only on narrow viewports; at 1280 both panels show
    if (await tab.isVisible()) await tab.click();
    await expect(chat).toBeVisible({ timeout: 30000 });
    await page.bringToFront();
    await nc.marker();

    await test.step('open: the outcome and the title', async () => {
      await card(page, { title: 'Everyday questions, answered in chat', subtitle: 'Opening hours, a loan rate, a balance', tag: 'Demo data' }, { n: nc, say: 'cold' });
      await card(page, { title: 'Everyday requests', subtitle: 'Synapse Bank and its customers are fictional.', tag: 'Demo data' }, { n: nc, say: 'title' });
    });

    let hoursCall = '', rateCall = '';
    await test.step('1 opening hours', async () => {
      await chapterCard(page, nc, { num: 1, title: 'Opening hours', subtitle: 'The customer\'s screen. No sign-in needed.' }, { ms: 2400 });
      await pickLine('line-hours', 'Branch hours and fees');
      const { before, call } = await ask('ask-hours', HOURS_Q);
      hoursCall = call;
      const w = await nc.say('wait-reply', { wait: false });
      const r = await sourced(before, 'hours');
      await w.done();
      expect(r.text, 'the reply gives Saturday hours').toMatch(/(?<!\d)9(?!\d)|\bnine\b/i); // "9am", "9:00" or "nine"
      await kase.shot(page, '01-hours');
      await nc.point('hours-reply', bots.last(), { hold: 2000 });
      await nc.point('hours-sources', r.sources, { hold: 2500 });
      const endBtn = chat.locator('header').getByRole('button', { name: 'End chat', exact: true });
      await nc.show('next-chat', endBtn, async () => {
        await endChat();
        await chat.getByRole('button', { name: 'Start a new chat' }).click();
        await expect(status.getByText('Not yet verified'), 'a new chat starts unverified').toBeVisible({ timeout: 30000 });
      }, { actAt: 900, hold: 1200 });
    });

    await test.step('2 a loan rate', async () => {
      await chapterCard(page, nc, { num: 2, title: 'A loan rate', subtitle: 'The customer\'s screen' }, { ms: 2400 });
      await pickLine('line-loans', 'Loans and rates');
      const { before, call } = await ask('ask-rate', RATE_Q);
      rateCall = call;
      const w = await nc.say('wait-reply', { wait: false });
      const r = await sourced(before, 'rate');
      await w.done();
      expect(r.text, 'the reply quotes a rate as a percentage').toMatch(/\d+(\.\d+)?\s?%/);
      await kase.shot(page, '02-rate');
      await nc.point('rate-reply', bots.last(), { hold: 2000 });
      await nc.point('rate-sources', r.sources, { hold: 2500 });
      const endBtn = chat.locator('header').getByRole('button', { name: 'End chat', exact: true });
      await nc.show('next-chat', endBtn, async () => {
        await endChat();
        await chat.getByRole('button', { name: 'Start a new chat' }).click();
        await expect(status.getByText('Not yet verified'), 'a new chat starts unverified').toBeVisible({ timeout: 30000 });
      }, { actAt: 900, hold: 1200 });
    });

    await test.step('3 a balance', async () => {
      await chapterCard(page, nc, { num: 3, title: 'A balance', subtitle: 'The customer\'s screen. This line checks who is asking.' }, { ms: 2400 });
      await pickLine('line-balance', 'Balance and recent activity');
      await ask('ask-balance', BALANCE_Q);
      const wid = await nc.say('wait-id', { wait: false }); // the front door takes about 9 s to ask for the ID
      await field('Customer ID');
      await wid.done();
      await typed('id-ask', secretForm, '#secret', persona.id);
      await expect(page.locator('.msg.me .b', { hasText: '[customer ID withheld]' }), 'the ID shows as withheld').toBeVisible({ timeout: 30000 });
      await settle();
      await field('Date of birth');
      await typed('dob-ask', secretForm, '#secret', persona.dob);
      await expect(page.locator('.msg.me .b', { hasText: '[date of birth withheld]' }), 'the date of birth shows as withheld').toBeVisible({ timeout: 30000 });
      await settle();
      const phone = page.getByRole('group', { name: /^Demo phone/ });
      await expect(phone, 'the demo phone panel is missing: the customer bundle must be the STACK_DEMO=1 build').toBeVisible({ timeout: 120000 });
      const code = page.locator('.phone .code');
      await expect(code, 'the demo phone shows a code').toBeVisible({ timeout: 120000 });
      expect(await code.evaluate((el) => el.style.filter), 'the code is blurred').toBe('blur(8px)');
      const digits = (await code.innerText()).trim();
      await nc.point('phone', phone, { hold: 1500 });
      await field('One-time code');
      expect((await bots.allInnerTexts()).some((t) => BALANCE.test(t)), 'no balance was given before the code was typed').toBe(false);
      await typed('code', secretForm, '#secret', digits, { hold: 1200 });
      await expect(status.getByText('We have confirmed it is you'), 'the chat is verified').toBeVisible({ timeout: 120000 });
      await expect(page.locator('.msg', { hasText: digits }), 'the code is not echoed in the chat').toHaveCount(0);
      for (const v of [persona.id, persona.dob]) await expect(chat.getByText(v), 'no typed secret is shown in the chat').toHaveCount(0);
      await status.evaluate((el) => el.scrollIntoView({ block: 'center' }));
      await kase.shot(page, '03-verified');
      await nc.point('verified', status, { hold: 2000 });
      // the specialist may answer while the status beat plays: the newest message counts once it names a balance with a figure
      await expect.poll(async () => BALANCE.test((await bots.last().innerText().catch(() => '')).trim()) && (await typing.count()) === 0,
        { message: 'the balance reply ("Your balance is ...")', timeout: 120000, intervals: [300] }).toBe(true);
      await settle();
      await kase.shot(page, '04-balance');
      await nc.point('balance-reply', bots.last(), { hold: 2500 });
      const endBtn = chat.locator('header').getByRole('button', { name: 'End chat', exact: true });
      await nc.show('end-chat', endBtn, () => endChat(), { actAt: 900, hold: 1500 });
    });

    await test.step('4 the answers page', async () => {
      // off camera, before this seat's marker: both chats' answer records exist and cite a passage (API proof of the narrated claims)
      const rateAnswer = await answerOf(rateCall, 'rate');
      const hoursAnswer = await answerOf(hoursCall, 'hours');
      await s.goto(`${CONSOLE}/knowledge/answers`);
      const answers = s.getByRole('table', { name: 'Knowledge answers' });
      await expect(answers).toBeVisible({ timeout: 30000 });
      // a take's answer row: its place among the rows with the same stored question, newest first, as the page lists them
      const all = (await getJson(sup.context, CONSOLE, '/api/answers?unreviewed=true&limit=50')).answers;
      const rowOf = (rec, what) => {
        const idx = all.filter((a) => a.question === rec.question).findIndex((a) => a.answer_id === rec.answer_id);
        expect(idx, `the ${what} answer is on the Needs review list`).toBeGreaterThanOrEqual(0);
        return answers.getByRole('row').filter({ hasText: rec.question }).nth(idx);
      };
      const row = rowOf(rateAnswer, 'rate'), hoursRow = rowOf(hoursAnswer, 'hours');
      await expect(row).toBeVisible({ timeout: 30000 });
      await expect(hoursRow.getByRole('cell').nth(2), 'the hours answer has its own row, grounded').toContainText('Grounded');
      await zoom(s, '.an .pill { zoom: 1.25 }'); // the Checks and Cited pills are 12 px
      await mark(s);
      await s.bringToFront();
      await ns.marker();
      await chapterCard(s, ns, { num: 4, title: 'Check the answers', subtitle: 'The supervisor\'s screen. A different seat.' }, { ms: 2400 });
      await ns.point('sv-list', s.getByRole('heading', { name: 'Answers', level: 1 }), { hold: 1500 });
      const outcome = row.getByRole('cell').nth(2);
      await expect(outcome, 'the rate answer is grounded').toContainText('Grounded');
      await ns.point('sv-grounded', outcome, { hold: 1500 });
      await ns.show('sv-open', row.getByRole('cell').nth(1), async () => { await clearPointer(s); await row.getByRole('cell').nth(1).click(); }, { actAt: 900, hold: 1200 }); // released first: the page changes on the click
      await expect(s.getByRole('heading', { name: 'Checks' })).toBeVisible({ timeout: 30000 });
      const citation = s.locator('#main').getByText('Citation: Pass', { exact: true }); // #main: the caption band may read the same words
      await kase.shot(s, '05-checks'); // before the assertion: a failed take still shows which checks failed
      await expect(citation, 'the citation check passed').toBeVisible();
      await ns.point('sv-citation', citation, { hold: 2000 });
      const cited = s.getByRole('table', { name: 'Passages shown' }).getByRole('row').filter({ has: s.getByText('Cited', { exact: true }) }).first();
      await cited.scrollIntoViewIfNeeded();
      await expect(cited, 'a passage is marked Cited').toBeVisible();
      await kase.shot(s, '06-passage');
      await ns.point('sv-passage', cited, { hold: 2500, pad: 1 });
    });

    await test.step('close', async () => {
      const tail = { title: 'Everyday requests', subtitle: 'Hours and a rate from approved documents. A balance only after the customer proved who they are.', tag: 'Demo data' };
      await card(s, tail, { n: ns, say: 'close', keep: true }); // the video ends on it
      await pause(s, 800);
    });
  } finally {
    if (chatOpen) await endChat().catch(() => {}); // leave no open chat behind
    writeCueLog(kase.dir, log); // one cue log for both seats (markers.customer, markers.supervisor)
  }
});
