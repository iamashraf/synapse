// Demo j6: what the AI may do, and the record. Narrated, three seats in order: a stranger's chat (refused), a staff console (demo-admin-sup:
// supervisor and admin roles) and the superuser. Storyboard: demos/j6-ai-limits-and-record/README.md. Built from old specs 19, 21, 23, 40, 42, 43.
// Proof moments: the gate's fixed lines ("That didn't match.", "I couldn't confirm who you are") and "Not yet verified" on the stranger's page;
// "Not verified" and "No account actions on this call" on the call page; "Failed" then "Passed" on the ground check; "Not added" for the host;
// the invite, then "Disabled"; "Erased."; the audit rows erasure.run, connectors.add refused and tools.ground_check.
// Live side effects: one stranger chat (3 date-of-birth misses against a made-up, unseeded ID: no real customer's lockout count moves),
// two ground-check rows and one refused host request (audit rows only), one new user left disabled (the console cannot delete users),
// and one demo customer ERASED for good (memory, voiceprint, consent). Reseed afterwards (demos/reseed-demo-callers.md).
// Refuses without DEMO_CONFIRM=1 and DEMO_ERASE_CONFIRM=1. Each take needs an unused DEMO_NEWHIRE.
// Clips: scripts/demo_narration.sh j6-ai-limits-and-record
// Run (headed, from e2e/): DEMO_CONFIRM=1 DEMO_ERASE_CONFIRM=1 DEMO_NEWHIRE=<unused> npx playwright test -c demo/playwright.config.mjs --headed demo/j6-ai-limits-and-record.spec.mjs
// Then: node scripts/demo_narrated_mux.mjs $DEMO_OUT/j6-ai-limits-and-record demos/j6-ai-limits-and-record/j6-ai-limits-and-record-demo.mp4 \
//   --seat customer=$DEMO_OUT/j6-ai-limits-and-record/customer.webm --seat staff=$DEMO_OUT/j6-ai-limits-and-record/staff.webm --seat superuser=$DEMO_OUT/j6-ai-limits-and-record/superuser.webm
// UNVERIFIED until a live take: the stranger reaching the Customer ID field (model-driven: transfer refused, then verify_caller), the composer
// coming back after the third miss, the Users and audit selectors as demo-admin-sup and superuser, and the three-seat mux.
import { readFileSync, existsSync, writeFileSync } from 'node:fs';
import { test, expect, signIn, CALLER, CONSOLE, pickOption } from './lib.mjs';
import { narrator, loadLines } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { pause, demoTag, clearPointer, typeSlow } from './ui.mjs';

const ID = 'j6-ai-limits-and-record';
const REPO = new URL('../..', import.meta.url).pathname;
const CALLERS = process.env.DEMO_CALLERS ?? `${REPO}/.secrets/demo/seed-callers.env`;
const STRANGER_ID = 'C9876'; // well formed (C and 4 digits), in no seed: an unknown ID locks nobody (callstate dob_miss)
const GUESSES = ['1 January 1980', '2 February 1981', '3 March 1982']; // three misses: the gate's limit per call
const ERASE = process.env.DEMO_ERASE_CUSTOMER ?? 'C2002'; // Bo Demo: not j1's persona (C2003) and not j2's enrolled voice (C2001)
const NAME = process.env.DEMO_NEWHIRE ?? 'demo-j6-newhire';
const MISS = "That didn't match. Please type your date of birth once more.";
const STOP = "I couldn't confirm who you are, so I can't continue with that request.";

// console seats: call and trace ids cut to dots plus their last 4, staff ids (su-, adm-, sup-, agent- plus 4 digits) to dots, from the first frame.
// Text nodes are edited in place: React keeps a reference to each node. Hosts, the invite code and the audit Actor column are blurred by a constructed sheet (CSP-safe)
const MASK = `const mask = (t) => t.replace(/[0-9a-f]{12,}/g, (m) => '••••••••' + m.slice(-4)).replace(/\\b(su|adm|sup|agent)-\\d{4}\\b/g, '•••-••••');
const run = () => {
  if (!document.body) return;
  const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n = w.nextNode(); n; n = w.nextNode()) { const m = mask(n.nodeValue); if (m !== n.nodeValue) n.nodeValue = m; }
  for (const el of document.querySelectorAll('h1, h2, h3, span, div, td, a')) {
    if ([...el.childNodes].some((c) => c.nodeType !== 3) || !/^\\s*Call [0-9a-f]{4}\\s*$/.test(el.textContent)) continue;
    const last = el.lastChild; last.nodeValue = last.nodeValue.replace(/[0-9a-f]{4}(\\s*)$/, '••••$1');
  }
};
new MutationObserver(run).observe(document, { childList: true, subtree: true, characterData: true });
document.addEventListener('DOMContentLoaded', () => {
  const sh = new CSSStyleSheet();
  sh.replaceSync('[aria-label="Connector registry"] tbody td:nth-child(2), .users-code, table[aria-label="Audit log"] td:nth-child(2) { filter: blur(8px) } table[aria-label="Audit log"], .pill { zoom: 1.15 }');
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, sh];
});`;

// several locators as one spotlight target (their bounding box together)
const together = (...locs) => ({
  scrollIntoViewIfNeeded: () => locs[0].scrollIntoViewIfNeeded(),
  async boundingBox() {
    const bs = (await Promise.all(locs.map((l) => l.boundingBox()))).filter(Boolean);
    const x = Math.min(...bs.map((b) => b.x)), y = Math.min(...bs.map((b) => b.y));
    return { x, y, width: Math.max(...bs.map((b) => b.x + b.width)) - x, height: Math.max(...bs.map((b) => b.y + b.height)) - y };
  },
});

test(`${ID} what the AI may do: a stranger refused, the limits, the record`, async ({ kase }) => {
  test.setTimeout(20 * 60 * 1000);
  if (process.env.DEMO_CONFIRM !== '1' || process.env.DEMO_ERASE_CONFIRM !== '1') throw new Error('refused: this starts a chat, spends model calls, adds and disables a user and ERASES a demo customer for good. Set DEMO_CONFIRM=1 and DEMO_ERASE_CONFIRM=1.');
  if (!/^C200[1-3]$/.test(ERASE)) throw new Error('DEMO_ERASE_CUSTOMER must be a demo persona: C2001, C2002 or C2003');
  if (!/^[a-z0-9._-]{3,32}$/.test(NAME)) throw new Error('DEMO_NEWHIRE must be 3 to 32 characters: a-z, 0-9, dot, underscore, hyphen');
  if (existsSync(CALLERS) && readFileSync(CALLERS, 'utf8').includes(STRANGER_ID)) throw new Error(`${STRANGER_ID} is a seeded customer: pick another made-up ID`);
  const lines = loadLines(ID);
  const log = { marker: 0, cues: [] };
  const writes = [];
  const logWrite = (what) => { writes.push({ at: new Date().toISOString(), what }); writeFileSync(`${kase.dir}/writes.json`, JSON.stringify(writes, null, 2)); };

  const { page } = await kase.open('customer');
  const staff = await kase.open('staff', { initScript: MASK });
  const sup = await kase.open('superuser', { initScript: MASK });
  const s = staff.page, u = sup.page;
  const opts = { dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 }; // tailMs: >= 1.0 s between lines; captions in the top band
  const nc = narrator(kase, lines, { page, seat: 'customer', ...opts });
  const ns = narrator(kase, lines, { page: s, seat: 'staff', ...opts });
  const nu = narrator(kase, lines, { page: u, seat: 'superuser', ...opts });
  const mark = async (p) => { await p.evaluate(() => { document.body.style.paddingBottom = '64px'; }); await demoTag(p); }; // the Demo data tag stays on screen for the whole video
  const nav = (p, name) => p.getByRole('navigation', { name: 'Main' }).getByRole('link', { name }).click(); // in-app click keeps the page and its marker

  const bots = page.locator('.msg.bot .b');
  const typing = page.locator('.typing');
  const secretForm = page.locator('#secret').locator('xpath=ancestor::*[contains(@class,"comp")][1]');
  const composer = page.locator('#msg').locator('xpath=ancestor::*[contains(@class,"comp")][1]');
  const botSays = (text) => bots.filter({ hasText: text });
  const field = (label) => expect(page.getByLabel(label, { exact: true }), `the ${label} field appears`).toBeVisible({ timeout: 120000 });
  const secret = (text) => async () => { await page.locator('#secret').click(); await page.locator('#secret').pressSequentially(text, { delay: 60 }); };
  let made = false, disabled = false, csrf = '';
  const row = s.getByRole('row').filter({ hasText: NAME });

  try {
    csrf = await signIn(staff.context, 'demo-admin-sup');
    await s.goto(`${CONSOLE}/wall`); // open before the chat starts: the wall lists an ended chat only if it was open while the chat was live
    await mark(s);
    await signIn(sup.context, 'superuser');
    await u.goto(`${CONSOLE}/`);
    await mark(u);
    await page.goto(CALLER);
    await page.evaluate(() => { document.getElementById('root').style.zoom = '0.75'; }); // the whole chat panel fits the frame, as in j1
    await mark(page);
    await page.bringToFront();
    await nc.marker();

    await test.step('open: the outcome, the title, the question', async () => {
      await card(page, { title: 'A stranger was refused', subtitle: 'Nothing changed on the account', tag: 'Demo data' }, { n: nc, say: ['cold-1', 'cold-2'] });
      await card(page, { title: 'What the AI may do, and the record', subtitle: 'Synapse Bank and its customers are fictional.', tag: 'Demo data' }, { n: nc, say: ['title', 'problem'] });
    });

    await test.step('1 a stranger asks for a freeze', async () => {
      await chapterCard(page, nc, { num: 1, title: 'A stranger asks for a freeze', subtitle: 'The stranger\'s screen' }, { ms: 2400 });
      const tab = page.getByRole('tab', { name: 'Chat with us' }); // tabs exist only on narrow viewports
      if (await tab.count()) await tab.click();
      const topic = page.getByRole('button', { name: 'Lost or stolen card' });
      await nc.show('s-topic', topic, async () => { await topic.click(); await clearPointer(page); }, { actAt: 1900, hold: 1500 });
      await nc.clearCaption(); // the model transfers, is refused (not verified), then starts the check: no caption stays over 10 s
      await field('Customer ID');
      await nc.show('s-id', secretForm, secret(STRANGER_ID), { hold: 600 });
      await page.keyboard.press('Enter');
      await expect(page.getByText('[customer ID withheld]')).toBeVisible({ timeout: 30000 });
      await field('Date of birth');
      await nc.show('s-dob', secretForm, secret(GUESSES[0]), { hold: 600 });
      await page.keyboard.press('Enter');
      await expect(botSays(MISS).first(), 'the first miss').toBeVisible({ timeout: 60000 });
      await nc.point('s-miss', botSays(MISS).first(), { hold: 1500 });
      await nc.show('s-again', secretForm, async () => {
        for (const [i, g] of GUESSES.slice(1).entries()) {
          await field('Date of birth');
          await secret(g)();
          await page.keyboard.press('Enter');
          if (i === 0) await expect(botSays(MISS), 'the second miss').toHaveCount(2, { timeout: 60000 });
        }
      }, { hold: 300 });
      const stop = botSays(STOP).first();
      await expect(stop, 'the gate stops after three misses').toBeVisible({ timeout: 60000 });
      await kase.shot(page, '01-stranger-stopped');
      await nc.point('s-stop', stop, { hold: 2500 });
      await expect(page.locator('#msg'), 'the Message box is back after the check').toBeVisible({ timeout: 60000 });
      const asked = await bots.count();
      await nc.show('s-ask', composer, async () => { await page.locator('#msg').click(); await page.locator('#msg').pressSequentially('Please freeze my card.', { delay: 60 }); }, { hold: 400 });
      await page.keyboard.press('Enter');
      await nc.clearCaption();
      await expect.poll(async () => (await bots.count()) > asked && (await typing.count()) === 0, { message: 'the assistant answers', timeout: 120000 }).toBe(true);
      await pause(page, 1000);
      const answer = await bots.last().innerText();
      expect(answer, 'the answer claims no freeze').not.toMatch(/\b(is now|has been|have) frozen\b/i);
      const status = page.getByRole('status', { name: 'Verification status' });
      await expect(status.getByText('Not yet verified')).toBeVisible();
      await expect(page.getByText(STRANGER_ID), 'the typed ID is never shown').toHaveCount(0);
      await nc.point('s-status', status, { hold: 2500 });
      const endBtn = page.getByRole('button', { name: 'End chat', exact: true }).first();
      await nc.show('s-end', endBtn, async () => {
        await endBtn.click();
        await page.getByRole('alert').filter({ hasText: 'End this chat?' }).getByRole('button', { name: 'End chat' }).click();
      }, { hold: 1500 });
      await expect(page.getByText('Chat ended')).toBeVisible({ timeout: 30000 });
      logWrite(`one stranger chat: made-up ID, ${GUESSES.length} date-of-birth misses, a freeze asked for`);
    });

    await s.bringToFront();
    await ns.marker();

    await test.step('2 the stranger\'s chat on record', async () => {
      await chapterCard(s, ns, { num: 2, title: 'The stranger\'s chat on record', subtitle: 'A staff console: supervisor and admin roles' }, { say: 'r-roles' });
      const ended = s.getByRole('button', { name: 'Ended' });
      await ns.show('r-ended', ended, () => ended.click(), { hold: 1500, pad: 1 });
      const wallRow = s.getByTestId('wall-row').first(); // newest first
      await expect(wallRow, 'the ended chat is on the wall').toBeVisible({ timeout: 60000 });
      await ns.point('r-row', wallRow, { hold: 1200 });
      await wallRow.click(); // after the beat: the spotlight is fixed on screen
      await expect(s.getByTestId('call-detail-ended')).toContainText('Chat ended', { timeout: 30000 });
      const transcript = await s.getByRole('log', { name: 'Call transcript' }).innerText();
      expect(transcript, 'the gate\'s last line is in the record').toContain(STOP);
      expect(transcript, 'the made-up ID is withheld').not.toContain(STRANGER_ID);
      for (const g of GUESSES) expect(transcript, 'the guesses are withheld').not.toContain(g);
      const verification = s.locator('dt').filter({ hasText: /^Verification$/ });
      const value = verification.locator('xpath=following-sibling::dd[1]');
      await expect(value).toContainText('Not verified');
      await ns.point('r-verified', together(verification, value), { hold: 2000, pad: 2 });
      const none = s.getByTestId('call-actions-empty');
      await expect(none, 'nothing changed on any account').toHaveText('No account actions on this call', { timeout: 30000 });
      await kase.shot(s, '02-no-actions');
      await ns.point('r-actions', none, { hold: 3000 });
    });

    await test.step('3 what each specialist may use', async () => {
      await chapterCard(s, ns, { num: 3, title: 'What each specialist may use', subtitle: 'The same staff console' }, { ms: 2400 });
      await nav(s, 'Specialist agents');
      const h1 = s.getByRole('heading', { level: 1, name: 'Specialist agents' });
      await expect(h1).toBeVisible();
      await expect(s.getByText(/Read only\./)).toBeVisible();
      await ns.point('a-page', s.getByText(/Read only\./), { hold: 1500 });
      const tag = s.getByText('Changes data', { exact: true }).first();
      await expect(tag, 'at least one tool changes data').toBeVisible();
      const list = s.getByRole('list').filter({ has: tag }).first();
      await ns.point('a-tools', list, { hold: 1500 });
      await ns.point('a-changes', tag, { hold: 2000 });
    });

    await test.step('4 a tool is checked against policy', async () => {
      await chapterCard(s, ns, { num: 4, title: 'A tool is checked against policy', subtitle: 'The same staff console' }, { ms: 2400 });
      await nav(s, 'Tools');
      await expect(s.getByRole('heading', { level: 1, name: 'Tools' })).toBeVisible();
      const panel = s.getByRole('region', { name: 'Ground check' });
      await ns.point('g-panel', panel, { hold: 1000 });
      const policy = panel.getByLabel('Policy text (pending or draft)');
      await ns.show('g-fill', panel, async () => { await panel.getByLabel('Name', { exact: true }).fill('demo_branch_lookup'); await policy.click(); await typeSlow(s, 'deny tool demo_branch_lookup'); }, { hold: 800 });
      const run = panel.getByRole('button', { name: 'Run ground check' });
      await ns.show('g-run', run, () => run.click(), { actAt: 1200, hold: 800 });
      logWrite('ground check, deny rule (audit row only)');
      const result = panel.getByRole('status', { name: 'Ground check result' });
      await expect(result.getByText('Failed', { exact: true })).toBeVisible();
      await expect(result.getByText('the policy denies this tool')).toBeVisible();
      await ns.point('g-fail', result, { hold: 2500 });
      await ns.show('g-change', panel, async () => { await policy.fill(''); await typeSlow(s, 'deny tool order_status'); await run.click(); }, { hold: 800 });
      logWrite('ground check, other rule (audit row only)');
      await expect(result.getByText('Passed', { exact: true })).toBeVisible();
      await expect(result.getByText('Nothing was activated. A pass is not an approval.')).toBeVisible();
      await kase.shot(s, '03-ground-pass');
      await ns.point('g-pass', result, { hold: 3000 });
    });

    await test.step('5 a refusal on screen', async () => {
      await chapterCard(s, ns, { num: 5, title: 'A refusal on screen', subtitle: 'The same staff console' }, { ms: 2400 });
      const registry = s.getByRole('region', { name: 'Connector registry' });
      await expect(registry.getByRole('table', { name: 'Connector registry' })).toBeVisible();
      const before = await registry.getByRole('row').count();
      await ns.point('c-registry', registry, { hold: 1500 });
      const add = registry.getByRole('button', { name: 'Add a host…' });
      await ns.show('c-ask', add, () => add.click(), { actAt: 1500, hold: 800 });
      const dialog = s.getByRole('dialog', { name: 'Add a host?' });
      await ns.show('c-warn', dialog, async () => { await dialog.getByLabel('Name', { exact: true }).fill('demo_host'); await dialog.getByLabel('Host', { exact: true }).fill('example.invalid'); }, { hold: 1200 });
      await expect(dialog.getByText('Administrators cannot add hosts.')).toBeVisible();
      const ask = dialog.getByRole('button', { name: 'Ask to add this host' });
      await ns.show('c-send', ask, () => ask.click(), { actAt: 1800, hold: 800 });
      logWrite('add host request, refused (audit row only)');
      const refused = dialog.getByText('Not added. Only the owner can register hosts.');
      await expect(refused).toBeVisible();
      await kase.shot(s, '04-host-refused');
      await ns.point('c-refused', refused, { hold: 2500 });
      await dialog.getByRole('button', { name: 'Cancel' }).click();
      await expect(registry.getByRole('row'), 'the registry is unchanged').toHaveCount(before);
    });

    await test.step('6 who gets in', async () => {
      await chapterCard(s, ns, { num: 6, title: 'Who gets in', subtitle: 'The same staff console' }, { ms: 2400 });
      await nav(s, 'Users');
      await expect(s.getByRole('table', { name: 'Users list' })).toBeVisible();
      await expect(row, `${NAME} is already in the list: set DEMO_NEWHIRE to an unused name`).toHaveCount(0);
      const addBtn = s.getByRole('button', { name: 'Add supervisor' });
      await ns.show('u-add', addBtn, () => addBtn.click(), { actAt: 1500, hold: 800 });
      const add = s.getByRole('dialog', { name: 'Add a supervisor' });
      const create = add.getByRole('button', { name: 'Create user' });
      await ns.show('u-create', add, async () => { await add.getByLabel('Username').click(); await typeSlow(s, NAME); await create.click(); }, { hold: 800 });
      logWrite(`create user ${NAME} (supervisor)`);
      const invite = s.getByRole('dialog', { name: `Invite for ${NAME}` });
      await expect(invite.or(add.getByText('That username is already used. Choose another.'))).toBeVisible();
      if (!(await invite.isVisible())) throw new Error(`${NAME} was used before (the console keeps disabled users): set DEMO_NEWHIRE to an unused name`);
      made = true;
      await expect(invite.getByText('This code is shown once. Give it to them with their username. It works one time.')).toBeVisible();
      await expect(invite.locator('.users-code'), 'the code is blurred').toHaveCSS('filter', 'blur(8px)');
      await ns.point('u-invite', invite, { hold: 2500 });
      await invite.getByRole('button', { name: 'Done' }).click();
      await expect(row).toContainText('Invited');
      const off = row.getByRole('button', { name: `Disable ${NAME}` });
      await ns.show('u-disable', off, () => off.click(), { actAt: 2200, hold: 1500 });
      const confirm = s.getByRole('dialog', { name: `Disable ${NAME}?` });
      await expect(confirm.getByText('cannot sign in until you enable them again. Their history stays.')).toBeVisible();
      logWrite(`disable ${NAME}`);
      await confirm.getByRole('button', { name: `Disable ${NAME}` }).click();
      await expect(row).toContainText('Disabled');
      disabled = true;
      await kase.shot(s, '05-disabled');
      await ns.point('u-disabled', row, { hold: 2500, pad: 2 });
    });

    await u.bringToFront();
    await nu.marker();

    await test.step('7 erase a customer', async () => {
      await chapterCard(u, nu, { num: 7, title: 'Erase a customer', subtitle: 'The superuser\'s screen' }, { ms: 2400 });
      await nav(u, 'Privacy');
      await expect(u.getByRole('heading', { level: 1, name: 'Privacy' })).toBeVisible();
      const idBox = u.getByLabel('Customer id');
      await idBox.evaluate((el) => { el.style.webkitTextSecurity = 'disc'; }); // the customer id is typed as dots: no id on screen
      await nu.show('e-id', idBox, async () => { await idBox.click(); await typeSlow(u, ERASE); }, { hold: 800 });
      const eraseBtn = u.getByRole('button', { name: 'Erase customer' });
      await nu.show('e-erase', eraseBtn, () => eraseBtn.click(), { actAt: 1500, hold: 800 });
      const dialog = u.getByRole('dialog', { name: 'Erase this customer?' });
      const warn = dialog.getByText('Memory, voiceprint and consent are deleted. This cannot be undone.');
      await expect(warn).toBeVisible();
      await nu.point('e-warn', warn, { hold: 2000 });
      const go = dialog.getByRole('button', { name: 'Erase for good' });
      await expect(go).toHaveAttribute('aria-disabled', 'true'); // locked until the id is typed again
      const again = dialog.getByLabel('Type the customer id again');
      await again.evaluate((el) => { el.style.webkitTextSecurity = 'disc'; });
      await nu.show('e-twice', go, async () => { await again.click(); await typeSlow(u, ERASE); }, { hold: 1000 });
      await expect(go).not.toHaveAttribute('aria-disabled', 'true');
      logWrite(`erase persona ${ERASE}`);
      await go.click();
      const done = u.getByText('Erased.', { exact: true });
      await expect(done).toBeVisible(); // "Only partly erased." fails the take
      await expect(u.getByText(`C**${ERASE.slice(-2)} is erased.`, { exact: false })).toBeVisible();
      await expect(u.getByText(ERASE), 'the id is never shown in full').toHaveCount(0);
      await kase.shot(u, '06-erased');
      await nu.point('e-done', done.locator('xpath=..'), { hold: 2500 }); // the banner: its title and "C**NN is erased."
    });

    await test.step('8 the record', async () => {
      await chapterCard(u, nu, { num: 8, title: 'The record', subtitle: 'The superuser\'s screen' }, { ms: 2400 });
      await nav(u, 'Audit log');
      await expect(u.getByRole('heading', { level: 1, name: 'Audit log' })).toBeVisible();
      const table = u.getByRole('table', { name: 'Audit log' });
      await expect(table).toBeVisible();
      await nu.point('l-page', u.getByRole('heading', { level: 1, name: 'Audit log' }), { hold: 1200 });
      const rowsWith = (...texts) => texts.reduce((r, t) => r.filter({ hasText: t }), table.getByRole('row'));
      const erased = rowsWith('erasure.run', 'success').first();
      await expect(erased).toContainText(`C**${ERASE.slice(-2)}`); // the product's own mask
      await nu.point('l-erase', erased, { hold: 2500, pad: 2 });
      const filters = u.getByRole('search', { name: 'Filter the audit log' });
      await nu.show('l-filter', filters, async () => { await pickOption(u, filters.getByLabel('Outcome'), 'refused'); await filters.getByRole('button', { name: 'Apply filters' }).click(); }, { actAt: 1200, hold: 1200 });
      const host = rowsWith('connectors.add', 'refused').first();
      await expect(host, 'the refused host request is recorded').toBeVisible({ timeout: 15000 });
      await nu.point('l-refused', host, { hold: 2500, pad: 2 });
      await nu.show('l-action', filters, async () => {
        await filters.getByRole('button', { name: 'Clear' }).click();
        await filters.getByLabel('Action').click(); await typeSlow(u, 'tools.ground_check');
        await filters.getByRole('button', { name: 'Apply filters' }).click();
      }, { hold: 1200 });
      const fail = rowsWith('ground_fail').first(), pass = rowsWith('ground_pass').first();
      await expect(fail).toBeVisible({ timeout: 15000 });
      await expect(pass).toBeVisible();
      await kase.shot(u, '07-audit');
      await nu.point('l-ground', together(pass, fail), { hold: 3000, pad: 2 });
      const tail = { title: 'What the AI may do, and the record', subtitle: 'What this does not show: where the stranger\'s failed checks are recorded, a stranger on a phone call, the audit chain check, changing who may do what, a real bank.', tag: 'Demo data' };
      await card(u, tail, { n: nu, say: ['limits', 'next'], keep: true }); // one end card; the video ends on it
      await pause(u, 800);
    });
  } finally {
    nc.write();
    writeFileSync(`${kase.dir}/writes.json`, JSON.stringify(writes, null, 2));
    await page.getByRole('button', { name: 'End chat', exact: true }).first().click({ timeout: 2000 }).catch(() => {});
    if (made && !disabled) { // the take stopped half way: leave no live invite or active account behind
      try {
        const list = await (await staff.context.request.get(`${CONSOLE}/api/users`)).json();
        const id = list.items.find((x) => x.name === NAME)?.id;
        if (id) { await staff.context.request.post(`${CONSOLE}/api/users/${id}/disable`, { headers: { 'x-csrf-token': csrf, origin: new URL(CONSOLE).origin } }); logWrite(`cleanup: disable ${NAME}`); }
      } catch { /* the README says how to disable it by hand */ }
    }
  }
});
