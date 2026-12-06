// Demo failed-check-and-unlock: narrated, three seats in turn.
// Spends model calls (each chat asks one question). No bank write: the balance line is read only, and chat 2 ends at verified.
// Writes: wrong-date rows, one lock and its lift (audited). The verified chat clears C2002's failure log. Refuses without DEMO_CONFIRM=1. Live only.
import { readFileSync } from 'node:fs';
import { request } from '@playwright/test';
import { test, expect, signIn, CALLER, CONSOLE } from './lib.mjs';
import { narrator, loadLines, writeCueLog } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { pause, demoTag, clearPointer, typeSlow } from './ui.mjs';
import { endCallerChat, logWrite } from './desk-common.mjs';

const ID = 'failed-check-and-unlock';
const REPO = new URL('../..', import.meta.url).pathname;
const CALLERS = process.env.DEMO_CALLERS ?? `${REPO}/.secrets/demo/seed-callers.env`;
const PERSONA = process.env.DEMO_LOCK_PERSONA ?? 'Bo Demo (DOB check fails)';
const WRONG = '1970-01-01';
const ASK = 'What is my balance, please?';
const DOB_RETRY = "That didn't match. Please type your date of birth once more.";
const VERIFIED = 'We have confirmed it is you';

function customerId(text, name) {
  for (const line of text.split('\n')) { const [key, who, value] = line.split('\t'); if (key === 'customer-id' && who === name && value) return value.trim(); }
  throw new Error(`persona "${name}" has no customer-id in the callers file`);
}
function dateOnFile() {
  const m = readFileSync(`${REPO}/synapse/callstate/demo_seed.py`, 'utf8').match(/^DECOY_DOB = "(\d{4}-\d{2}-\d{2})"/m);
  if (!m) throw new Error('DECOY_DOB not found in synapse/callstate/demo_seed.py');
  return m[1];
}

const COVER = `document.addEventListener('DOMContentLoaded', () => { const c = document.createElement('div'); c.id = 'demo-card'; c.style.cssText = 'position:fixed;inset:0;z-index:2147483646;background:#F2F4F1'; document.body.append(c); });`;
const BLUR_CODE = `new MutationObserver(() => { for (const el of document.querySelectorAll('.phone .code')) if (el.style.filter !== 'blur(8px)') el.style.filter = 'blur(8px)'; }).observe(document, { childList: true, subtree: true });`;
const ID_RE = '\\b[0-9a-f]{8,}\\b';
const CID_RE = '\\bC(?!1234\\b)\\d{4}\\b';
const MASK_IDS = `const mask = (t) => t.replace(new RegExp(${JSON.stringify(ID_RE)}, 'g'), (m) => '••••••••' + m.slice(-4)).replace(new RegExp(${JSON.stringify(CID_RE)}, 'g'), (m) => 'C••' + m.slice(-2));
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
new MutationObserver(run).observe(document, { childList: true, subtree: true, characterData: true });
document.addEventListener('DOMContentLoaded', () => { const sh = new CSSStyleSheet(); sh.replaceSync('input[maxlength="5"] { filter: blur(6px) }'); document.adoptedStyleSheets = [...document.adoptedStyleSheets, sh]; });`;
const BIGGER = () => { const sh = new CSSStyleSheet(); sh.replaceSync('.pill{zoom:1.2}'); document.adoptedStyleSheets = [...document.adoptedStyleSheets, sh]; };

test(`${ID} failed check and unlock: wrong dates lock the check with no hint, a supervisor lifts it, the customer gets through`, async ({ kase }) => {
  test.setTimeout(25 * 60 * 1000);
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this types wrong dates of birth for a demo customer, locks and unlocks it, and spends model calls. Set DEMO_CONFIRM=1.');
  const cid = customerId(readFileSync(CALLERS, 'utf8'), PERSONA);
  const onFile = dateOnFile();
  const lines = loadLines(ID);
  const log = { marker: 0, cues: [] };
  const opts = { dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 };
  const api = await request.newContext();
  const csrf = await signIn({ request: api }, 'supervisor');
  const locked = async () => {
    const r = await api.post(`${CONSOLE}/api/customers/locks`, { data: { customer_id: cid }, headers: { origin: new URL(CONSOLE).origin, 'x-csrf-token': csrf } });
    expect(r.status(), 'the lock check answers').toBe(200);
    return (await r.json()).dob_locked;
  };
  const mark = async (p) => { await p.evaluate(() => { document.body.style.paddingBottom = '64px'; }); await demoTag(p); };
  const pages = [];

  const seat = (page, n) => {
    const chat = page.getByRole('region', { name: 'Chat with us' });
    const bots = page.locator('.msg.bot .b');
    const typing = page.locator('.typing');
    const composer = page.locator('#msg').locator('xpath=ancestor::*[contains(@class,"comp")][1]');
    const secretForm = page.locator('#secret').locator('xpath=ancestor::*[contains(@class,"comp")][1]');
    const status = page.getByRole('status', { name: 'Verification status' });
    const field = (label) => expect(page.getByLabel(label, { exact: true }), `the ${label} field appears`).toBeVisible({ timeout: 120000 });
    const typed = async (id, target, sel, text, o = { hold: 600 }) => {
      await n.show(id, target, async () => { await page.locator(sel).click(); await page.locator(sel).pressSequentially(text, { delay: 60 }); }, o);
      await page.keyboard.press('Enter');
    };
    const pickLine = async (id) => {
      const radio = page.getByRole('radio', { name: /^Balance and recent activity/ });
      await expect(radio, 'the balance line is offered').toBeVisible({ timeout: 30000 });
      await n.show(id, radio.locator('xpath=ancestor::label[1]'), () => radio.check(), { actAt: 1800, hold: 1000, pad: 4 });
      await expect(radio).toBeChecked();
    };
    const ask = (id) => typed(id, composer, '#msg', ASK);
    const giveId = async (id) => {
      await field('Customer ID');
      await typed(id, secretForm, '#secret', cid);
      await expect(page.getByText('[customer ID withheld]').last()).toBeVisible({ timeout: 30000 });
      await field('Date of birth');
    };
    const retries = bots.filter({ hasText: DOB_RETRY });
    const giveDob = async (id, dob) => {
      await n.show(id, secretForm, async () => { await page.locator('#secret').click(); await page.locator('#secret').pressSequentially(dob, { delay: 60 }); }, { hold: 600 });
      const k = await retries.count();
      await page.keyboard.press('Enter');
      await expect(retries, 'the date gets the retry line').toHaveCount(k + 1, { timeout: 120000 });
      await expect(typing).toHaveCount(0, { timeout: 120000 });
      return (await bots.last().innerText()).trim();
    };
    const endChat = async (id) => {
      const endBtn = chat.locator('header').getByRole('button', { name: 'End chat', exact: true });
      await n.show(id, endBtn, async () => {
        await endBtn.click();
        await clearPointer(page);
        await page.getByRole('alert').filter({ hasText: 'End this chat?' }).getByRole('button', { name: 'End chat' }).click();
      }, { actAt: 900, hold: 1500 });
      await expect(chat.getByText('Chat ended'), 'the chat ended').toBeVisible({ timeout: 30000 });
    };
    const noSecrets = async () => { for (const v of [cid, onFile, WRONG]) await expect(chat.getByText(v), 'no typed secret is shown in the chat').toHaveCount(0); };
    return { chat, bots, status, pickLine, ask, giveId, giveDob, endChat, noSecrets };
  };

  const open = async (label) => {
    const { page } = await kase.open(label, { initScript: COVER + BLUR_CODE });
    page.setDefaultTimeout(30000);
    await page.goto(CALLER);
    await page.evaluate(BIGGER);
    await mark(page);
    const tab = page.getByRole('tab', { name: 'Chat with us' });
    if (await tab.isVisible()) await tab.click();
    await expect(page.getByRole('region', { name: 'Chat with us' })).toBeVisible({ timeout: 30000 });
    await page.bringToFront();
    pages.push(page);
    return page;
  };

  try {
    await test.step('the lock (off camera)', async () => {
      if (await locked()) { logWrite(kase.dir, 'the demo customer was already date-of-birth locked'); return; }
      for (let k = 1; k <= 3 && !(await locked()); k += 1) {
        const { page } = await kase.open(`prep-${k}`);
        page.setDefaultTimeout(30000);
        pages.push(page);
        await page.goto(CALLER);
        const tab = page.getByRole('tab', { name: 'Chat with us' });
        if (await tab.isVisible()) await tab.click();
        await page.getByRole('radio', { name: /^Balance and recent activity/ }).check();
        await page.locator('#msg').fill(ASK);
        await page.keyboard.press('Enter');
        const idField = page.getByLabel('Customer ID', { exact: true });
        if (!(await idField.waitFor({ state: 'visible', timeout: 45000 }).then(() => true, () => false))) {
          await page.locator('#msg').fill('Yes, please.');
          await page.keyboard.press('Enter');
        }
        await expect(idField, 'the assistant asks for the customer ID').toBeVisible({ timeout: 120000 });
        await page.locator('#secret').fill(cid);
        await page.keyboard.press('Enter');
        for (let t = 0; t < 3; t += 1) {
          const dob = page.getByLabel('Date of birth', { exact: true });
          if (!(await dob.waitFor({ state: 'visible', timeout: 60000 }).then(() => true, () => false))) break;
          const said = await page.locator('.msg.bot').count();
          await page.locator('#secret').fill(WRONG);
          await page.keyboard.press('Enter');
          logWrite(kase.dir, `prep chat ${k}: one wrong date of birth`);
          await expect.poll(() => page.locator('.msg.bot').count(), { message: 'the assistant answered the date', timeout: 60000 }).toBeGreaterThan(said);
          if (await locked()) break;
        }
        await endCallerChat(page);
      }
      expect(await locked(), 'the demo customer has a date-of-birth lock').toBe(true);
      logWrite(kase.dir, 'the demo customer is date-of-birth locked');
    });

    const page = await open('customer');
    const n1 = narrator(kase, lines, { page, seat: 'customer', ...opts });
    const c = seat(page, n1);
    await n1.marker();

    await test.step('open', async () => {
      await card(page, { title: 'Failed check and unlock', subtitle: 'Locked by wrong dates. Lifted by a person.', tag: 'Demo data' }, { n: n1, say: 'cold-1' });
      expect(await page.evaluate(() => getComputedStyle(document.getElementById('demo-caption')).fontSize), 'captions are 22 px').toBe('22px');
      await card(page, { title: 'Failed check and unlock', subtitle: 'Synapse Bank and its customers are fictional.', tag: 'Demo data' }, { n: n1, say: 'title' });
      await card(page, { title: 'The rule', subtitle: 'Five wrong dates of birth in a day lock the check. Staff lift it.', tag: 'Demo data' }, { n: n1, say: 'rule' });
    });

    await test.step('1 locked out', async () => {
      await chapterCard(page, n1, { num: 1, title: 'Locked out', subtitle: 'The customer\'s screen. Before this chat, off camera: wrong dates for this customer.' }, { say: 'before' });
      await expect(c.status.getByText('Not yet verified')).toBeVisible();
      await c.pickLine('line');
      await c.ask('ask');
      await c.giveId('id-ask');
      expect(await c.giveDob('dob-wrong', WRONG), 'a wrong date: the retry line is the newest message').toBe(DOB_RETRY);
      await expect(page.getByLabel('Date of birth', { exact: true }), 'the date is asked again').toBeVisible({ timeout: 30000 });
      await n1.point('dob-retry', c.bots.last(), { hold: 1500, pad: 4 });
      expect(await c.giveDob('dob-right', onFile), 'the date on file: the same line').toBe(DOB_RETRY);
      await expect(c.status.getByText('Not yet verified'), 'still not verified').toBeVisible();
      await expect(page.getByRole('group', { name: /^Demo phone/ }), 'no code was sent').toHaveCount(0);
      await expect(c.chat.getByText(/lock/i), 'the chat never says locked').toHaveCount(0);
      await c.noSecrets();
      await kase.shot(page, '01-same-reply');
      await n1.point('same-reply', c.bots.last(), { hold: 2500, pad: 4 });
      await c.endChat('end-chat');
      expect(await locked(), 'the check is still locked').toBe(true);
      await card(page, { title: 'Next: the supervisor', tag: 'Demo data' }, { ms: 1200, keep: true });
    });

    await test.step('2 lift the lock', async () => {
      const sup = await kase.open('supervisor', { initScript: COVER + MASK_IDS });
      const s = sup.page;
      s.setDefaultTimeout(30000);
      pages.push(s);
      await signIn(sup.context, 'supervisor');
      await s.goto(`${CONSOLE}/customers/locks`);
      const heading = s.getByRole('heading', { name: 'Customer locks' });
      await expect(heading).toBeVisible({ timeout: 30000 });
      await mark(s);
      await s.bringToFront();
      const ns = narrator(kase, lines, { page: s, seat: 'supervisor', ...opts });
      await ns.marker();
      await chapterCard(s, ns, { num: 2, title: 'Lift the lock', subtitle: 'The supervisor\'s screen' }, { ms: 2400 });
      await ns.point('sup-open', heading, { hold: 1200 });
      const idBox = s.getByRole('textbox', { name: 'Customer ID' });
      const check = s.getByRole('button', { name: 'Check', exact: true });
      await ns.show('sup-check', idBox, async () => { await idBox.click(); await typeSlow(s, cid); await pause(s, 500); await check.click(); }, { actAt: 1800, hold: 800 });
      const row = s.locator('.locks-rows li').filter({ hasText: 'Date of birth' });
      await expect(row).toContainText('Locked', { timeout: 15000 });
      await expect(row).not.toContainText('Not locked');
      const shown = await s.evaluate(() => document.body.innerText);
      expect(shown.match(new RegExp(CID_RE)), 'no customer id on screen').toBeNull();
      await kase.shot(s, '02-locked');
      await ns.point('sup-locked', row, { hold: 2000, pad: 4 });
      const unlock = row.getByRole('button', { name: 'Unlock' });
      await ns.show('sup-unlock', unlock, async () => { await clearPointer(s); await unlock.click(); }, { actAt: 900, hold: 600 });
      const dialog = s.getByRole('dialog', { name: /^Unlock date of birth for / }).or(s.getByRole('alertdialog', { name: /^Unlock date of birth for / }));
      await expect(dialog).toBeVisible();
      const again = dialog.getByRole('textbox', { name: 'Type the customer ID again' });
      await ns.show('sup-again', again, async () => { await again.click(); await typeSlow(s, cid); }, { actAt: 1800, hold: 600 });
      const audit = dialog.getByText('This is recorded in the audit log.', { exact: false });
      await expect(audit).toBeVisible();
      await ns.point('sup-audit', audit, { hold: 1200, pad: 4 });
      const yes = dialog.getByRole('button', { name: 'Unlock', exact: true });
      await expect(yes).not.toHaveAttribute('aria-disabled', 'true');
      await ns.show('sup-confirm', yes, async () => { await clearPointer(s); await yes.click(); }, { actAt: 900, hold: 600 });
      const done = s.getByRole('status').filter({ hasText: 'Unlocked.' });
      await expect(done).toBeVisible({ timeout: 15000 });
      expect(await locked(), 'the lock is lifted').toBe(false);
      logWrite(kase.dir, 'one date-of-birth lock lifted on the demo customer');
      await kase.shot(s, '03-unlocked');
      await ns.point('sup-done', done, { hold: 2000, pad: 4 });
      await card(s, { title: 'Next: the customer again', tag: 'Demo data' }, { ms: 1200, keep: true });
    });

    await test.step('3 through', async () => {
      const p2 = await open('customer2');
      const n2 = narrator(kase, lines, { page: p2, seat: 'customer2', ...opts });
      const c2 = seat(p2, n2);
      await n2.marker();
      await chapterCard(p2, n2, { num: 3, title: 'Through', subtitle: 'The customer\'s screen, a new chat' }, { say: 'again' });
      await expect(c2.status.getByText('Not yet verified')).toBeVisible();
      await p2.getByRole('radio', { name: /^Balance and recent activity/ }).check();
      await p2.locator('#msg').click();
      await p2.locator('#msg').pressSequentially(ASK, { delay: 60 });
      await p2.keyboard.press('Enter');
      await c2.giveId('id-2');
      await p2.locator('#secret').pressSequentially(onFile, { delay: 60 });
      await p2.keyboard.press('Enter');
      const phone = p2.getByRole('group', { name: /^Demo phone/ });
      await expect(phone, 'the demo phone panel is missing: the customer bundle must be the STACK_DEMO=1 build').toBeVisible({ timeout: 120000 });
      const code = p2.locator('.phone .code');
      let digits = '';
      await expect.poll(async () => { digits = (await code.innerText().catch(() => '')).trim(); return /^\d{6}$/.test(digits); },
        { message: 'the demo phone shows a code', timeout: 120000, intervals: [500] }).toBe(true);
      expect(await code.evaluate((el) => el.style.filter), 'the code is blurred').toBe('blur(8px)');
      await n2.point('phone', phone, { hold: 1500 });
      await expect(p2.getByLabel('One-time code', { exact: true })).toBeVisible({ timeout: 120000 });
      const secretForm = p2.locator('#secret').locator('xpath=ancestor::*[contains(@class,"comp")][1]');
      await n2.show('code', secretForm, async () => { await p2.locator('#secret').click(); await p2.locator('#secret').pressSequentially(digits, { delay: 60 }); }, { hold: 1200 });
      await p2.keyboard.press('Enter');
      await expect(c2.status.getByText(VERIFIED), 'the chat is verified').toBeVisible({ timeout: 120000 });
      await expect(p2.getByText(digits), 'the code is not echoed in the chat').toHaveCount(0);
      await c2.noSecrets();
      expect(await locked(), 'still unlocked').toBe(false);
      await kase.shot(p2, '04-verified');
      await c2.status.evaluate((el) => el.scrollIntoView({ block: 'center' }));
      await n2.point('verified', c2.status, { hold: 2500 });
      const end = { title: 'Failed check and unlock', subtitle: 'Five wrong dates a day lock the check. A supervisor lifts it. Try it: GUIDE.md', tag: 'Demo data' };
      await card(p2, end, { n: n2, say: 'limits', keep: true });
      await pause(p2, 800);
    });
  } finally {
    writeCueLog(kase.dir, log);
    for (const p of pages) {
      await p.evaluate(() => { const c = document.getElementById('demo-card'); if (c) c.style.pointerEvents = 'none'; }).catch(() => {});
      await endCallerChat(p);
    }
    await api.dispose();
  }
});
