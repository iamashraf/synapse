// Demo prove-the-record: erase a customer, read the record, verify the chain. Narrated, two seats in order: a staff console (demo-admin-sup:
// supervisor and admin roles, not superuser) that is refused the Privacy page, then the owner (the only superuser, signed in by hand) who erases
// a demo customer (id typed twice), reads erasure.run in the Audit log, presses Verify chain and finds a tools.call row. Storyboard: demos/prove-the-record/README.md.
// Chapters 8 to 10 and the chain setup of the old j6 spec (git show 85d2e387:e2e/demo/j6-ai-limits-and-record.spec.mjs), cut to this one function.
// The owner seat: the spec never reads or types a superuser password. Before that seat's marker it opens the console and waits
// (DEMO_OWNER_WAIT_S, default 300) for the owner to sign in by hand; only the superuser's nav has Privacy, so that link is the proof.
// Live side effects: one demo customer ERASED for good (memory, voiceprint, consent, call tries); reseed afterwards (demos/reseed-demo-callers.md).
// Only when the chain is empty before the take: one setup chat (model calls) through a demo_crm connector tool, its canary share at 100 for that
// chat and put back in finally (writes.json says each step). A chain that already verifies with rows is used as it is.
// Refuses without DEMO_CONFIRM=1 and DEMO_ERASE_CONFIRM=1. Record it LAST in a set: it erases data.
// Dry run offline: DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 (fixture users; no chain setup; the fixture audit log's first row stands in).
// Clips: scripts/demo_narration.sh prove-the-record    Mux: see the README (two seats: staff, superuser).
// UNVERIFIED until a live take: see the README.
import { writeFileSync } from 'node:fs';
import { test, expect, signIn, useRole, CALLER, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { pause, demoTag, clearPointer, typeSlow } from './ui.mjs';

const ID = 'prove-the-record';
const ERASE = process.env.DEMO_ERASE_CUSTOMER ?? 'C2002'; // a demo persona only
const CHAIN_TOOL = 'branch_lookup', CONNECTOR = 'demo_crm'; // deploy/demo-connectors.json: GET /branch/{code}, min_tier unverified
const ORDER = ['draft', 'approved', 'canary', 'active'];
const OWNER_WAIT_MS = Number(process.env.DEMO_OWNER_WAIT_S ?? 300) * 1000;

// console seats: call and trace ids cut to dots plus their last 4, staff ids to dots, from the first frame. The audit Actor column is blurred
// and the table zoomed by a constructed sheet (CSP-safe). From j6
const MASK = `const mask = (t) => t.replace(/[0-9a-f]{12,}/g, (m) => '••••••••' + m.slice(-4)).replace(/\\b(su|adm|sup|agent)-\\d{4}\\b/g, '•••-••••');
const run = () => {
  if (!document.body) return;
  const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n = w.nextNode(); n; n = w.nextNode()) { const m = mask(n.nodeValue); if (m !== n.nodeValue) n.nodeValue = m; }
};
new MutationObserver(run).observe(document, { childList: true, subtree: true, characterData: true });
document.addEventListener('DOMContentLoaded', () => {
  const sh = new CSSStyleSheet();
  sh.replaceSync('table[aria-label="Audit log"] td:nth-child(2) { filter: blur(8px) } table[aria-label="Audit log"], .pill { zoom: 1.15 }');
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, sh];
});`;

test(`${ID} erase a customer, read the audit rows, verify the chain`, async ({ kase }) => {
  test.setTimeout(20 * 60 * 1000);
  if (!fixtureRunOk(FIXTURES, CONSOLE) && (process.env.DEMO_CONFIRM !== '1' || process.env.DEMO_ERASE_CONFIRM !== '1')) throw new Error('refused: this ERASES a demo customer for good, and may run one setup chat (model calls). Set DEMO_CONFIRM=1 and DEMO_ERASE_CONFIRM=1.');
  if (!/^C200[1-3]$/.test(ERASE)) throw new Error('DEMO_ERASE_CUSTOMER must be a demo persona: C2001, C2002 or C2003');
  const lines = loadLines(ID);
  const log = { marker: 0, cues: [] };
  const writes = [];
  const logWrite = (what) => { writes.push({ at: new Date().toISOString(), what }); writeFileSync(`${kase.dir}/writes.json`, JSON.stringify(writes, null, 2)); };

  const staff = await kase.open('staff', { initScript: MASK });
  const sup = await kase.open('superuser', { initScript: MASK });
  const s = staff.page, u = sup.page;
  for (const p of [s, u]) p.setDefaultTimeout(30000); // no action may hang the take: a hang past the run's alarm would skip `finally`
  const opts = { dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 }; // >= 1.0 s between lines; captions in the top band
  const ns = narrator(kase, lines, { page: s, seat: 'staff', ...opts });
  const nu = narrator(kase, lines, { page: u, seat: 'superuser', ...opts });
  const mark = async (p) => { await p.evaluate(() => { document.body.style.paddingBottom = '64px'; }); await demoTag(p); };
  const nav = (p, name) => p.getByRole('navigation', { name: 'Main' }).getByRole('link', { name }).click(); // in-app click keeps the page and its marker

  let hdr = null, author = null, authorHdr = null, chainRows = 0;
  const api = (method, path, data) => staff.context.request.fetch(`${CONSOLE}/api${path}`, { method, headers: hdr, ...(data ? { data } : {}) });
  const authorApi = (method, path, data) => author.context.request.fetch(`${CONSOLE}/api${path}`, { method, headers: authorHdr, ...(data ? { data } : {}) });
  const verifyNow = async () => (await (await api('GET', '/audit/verify')).json());

  // one real connector tool call before the marker, only when the chain is empty. Ported from j6; returns the chain's row count after it
  const chainSetup = async (v0) => {
    author = await kase.open('author'); // its own window: not muxed. A tool's author cannot move it (ADR 0140)
    authorHdr = { 'x-csrf-token': await signIn(author.context, 'admin'), origin: new URL(CONSOLE).origin };
    const tools = (await (await api('GET', '/tools')).json()).items;
    let t = tools.find((x) => x.connector === CONNECTOR && ['canary', 'active'].includes(x.state)) ?? tools.find((x) => x.name === CHAIN_TOOL);
    if (!t) {
      const r = await authorApi('POST', '/tools', { name: CHAIN_TOOL, title: 'Branch lookup', connector: CONNECTOR });
      if (r.status() === 403) throw new Error(`refused: ${CONNECTOR} is not registered. Install the owner's connector file first (README prerequisites).`);
      expect(r.status(), `create ${CHAIN_TOOL}`).toBe(201);
      logWrite(`chain setup: create tool ${CHAIN_TOOL} on ${CONNECTOR} (draft, author seat)`);
      t = { name: CHAIN_TOOL, connector: CONNECTOR, state: 'draft', yours: false };
    }
    if (t.connector !== CONNECTOR) throw new Error(`refused: the tool ${t.name} is not on ${CONNECTOR}. The chain setup changed nothing.`);
    const mover = t.yours ? authorApi : api; // `yours` is the staff seat's view: never the author's own step or canary share
    for (const [verb, to] of [['approve', 'approved'], ['canary', 'canary']]) {
      if (ORDER.indexOf(t.state) >= ORDER.indexOf(to)) continue;
      expect((await mover('POST', `/tools/${t.name}/${verb}`)).status(), `${t.name}: ${verb}`).toBe(200);
      logWrite(`chain setup: ${t.name} ${verb} (${t.yours ? 'author' : 'staff'} seat)`); t.state = to;
    }
    let restore = null, p = null;
    const noLiveCalls = async (when) => {
      const r = await api('GET', '/calls?state=live');
      expect(r.status(), 'read the live calls').toBe(200);
      const n = (await r.json()).items.length;
      if (n) throw new Error(`refused ${when}: ${n} call(s) are live on the stack. The chain setup offers a tool to every new call for a minute; wait until none is live. The canary share is ${restore ? 'being put back' : 'unchanged'}; earlier steps are in writes.json.`);
    };
    const putBack = async () => {
      const r = await mover('PUT', `/tools/${t.name}/canary`, restore).catch(() => null);
      const now = await api('GET', `/tools/${t.name}/canary`).then((x) => (x.status() === 200 ? x.json() : null), () => null);
      const ok = r?.status() === 200 && now?.share === restore.share && JSON.stringify(now?.calls) === JSON.stringify(restore.calls);
      logWrite(`chain setup: ${t.name} canary share back to ${restore.share}: ${ok ? 'done, read back' : 'FAILED'}`);
      if (!ok) {
        console.error(`[${ID}] the canary share of ${t.name} is NOT back to ${restore.share}. Set it on Tools > ${t.name} > Details (README: chain setup recovery).`);
        throw new Error(`the canary share of ${t.name} could not be put back to ${restore.share} (README: chain setup recovery)`);
      }
    };
    try { // the share is put back in finally, whatever fails after it is raised
      if (t.state === 'canary') {
        const got = await api('GET', `/tools/${t.name}/canary`);
        expect(got.status(), `read the canary setting of ${t.name}`).toBe(200);
        const old = await got.json();
        expect(Number.isInteger(old.share) && Array.isArray(old.calls), 'a canary setting to put back').toBe(true);
        await noLiveCalls('before the share is raised');
        restore = { share: old.share, calls: old.calls };
        expect((await mover('PUT', `/tools/${t.name}/canary`, { share: 100, calls: restore.calls })).status(), 'canary share 100').toBe(200);
        logWrite(`chain setup: ${t.name} canary share 100 (was ${restore.share})`);
      } else await noLiveCalls('before the setup chat'); // an active tool: the share is not touched
      ({ page: p } = await kase.open('setup')); // its own window: not muxed
      await noLiveCalls('at the start of the setup chat');
      await p.goto(CALLER);
      const tab = p.getByRole('tab', { name: 'Chat with us' });
      if (await tab.count()) await tab.click();
      await expect(p.locator('#msg')).toBeVisible({ timeout: 30000 });
      await p.locator('#msg').fill(`Please use the ${t.name} tool to look up branch code ABC and tell me what it says.`);
      await p.keyboard.press('Enter');
      logWrite('chain setup: one chat asking for a branch lookup (model calls)');
      await expect.poll(async () => (await verifyNow()).rows, { message: 'the setup chat made a connector tool call that reached the chain', timeout: 120000, intervals: [3000] }).toBeGreaterThan(v0.rows);
      const v1 = await verifyNow();
      expect(v1.status, 'the chain verifies after the setup call').toBe('verified');
      const rows = (await (await api('GET', '/audit?action=tools.call')).json()).items;
      expect(rows.some((r) => `${r.outcome} ${r.reason}`.includes('tool_ok')), 'the setup call left a tools.call row with tool_ok').toBe(true);
      return v1.rows;
    } finally {
      if (p) await p.getByRole('button', { name: 'End chat', exact: true }).first().click({ timeout: 3000 }).catch(() => {});
      if (p) await p.getByRole('alert').filter({ hasText: 'End this chat?' }).getByRole('button', { name: 'End chat' }).click({ timeout: 3000 }).catch(() => {});
      if (restore) await putBack(); // last: a failure to put it back throws, after the chat is closed
    }
  };

  try {
    // off camera: the staff seat signs in from the roster; the chain must verify, with at least one row, before any marker
    if (!FIXTURES) {
      hdr = { 'x-csrf-token': await signIn(staff.context, 'demo-admin-sup'), origin: new URL(CONSOLE).origin };
      const v0 = await verifyNow();
      // chapter 3 shows a tools.call row with tool_ok: checked here, before the erase that cannot be undone
      const calls = await api('GET', '/audit?action=tools.call');
      expect(calls.status(), 'read the tools.call audit rows').toBe(200);
      const hasCall = (await calls.json()).items.some((r) => `${r.outcome} ${r.reason}`.includes('tool_ok'));
      if (v0.status === 'verified' && v0.rows > 0 && hasCall) chainRows = v0.rows;
      else if (['verified', 'empty'].includes(v0.status)) chainRows = await chainSetup(v0);
      else throw new Error(`refused: Verify chain reads "${v0.status}" before the take. Nothing was changed.`);
      logWrite(`chain before the take: ${chainRows} rows, verified`);
    }
    await s.goto(`${CONSOLE}/audit`);
    await useRole(s, 'demo-admin-sup');
    await mark(s);
    await s.bringToFront();
    await ns.marker();

    await test.step('open: the outcome, the title', async () => {
      await card(s, { title: 'A customer erased, on record', subtitle: 'Who did it, and a chain that checks out', tag: 'Demo data' }, { n: ns, say: ['cold-1', 'cold-2'] });
      await card(s, { title: 'Prove the record', subtitle: 'Synapse Bank and its customers are fictional.', tag: 'Demo data' }, { n: ns, say: 'title' });
    });

    await test.step('1 only the owner erases', async () => {
      await chapterCard(s, ns, { num: 1, title: 'Only the owner erases', subtitle: 'A staff console: supervisor and admin roles' }, { say: 's-roles' });
      const lock = s.getByRole('status').filter({ hasText: 'Not available' });
      await ns.show('s-try', s.locator('#main'), async () => { await clearPointer(s); await s.goto(`${CONSOLE}/admin/privacy`); await useRole(s, 'demo-admin-sup'); await mark(s); await expect(lock).toBeVisible({ timeout: 30000 }); }, { actAt: 3200, hold: 800 }); // not in this account's nav: the address is typed
      await expect(lock, 'the gate names the role it needs').toContainText(/needs .*superuser/i);
      await kase.shot(s, '01-privacy-denied');
      await ns.point('s-denied', lock, { hold: 3000 });
    });

    // the owner's seat: signed in by hand, off camera, before this seat's marker. No requests are sent while the owner signs in
    await u.goto(`${CONSOLE}/`);
    if (FIXTURES) await useRole(u, 'superuser');
    else {
      await u.bringToFront();
      console.log(`[${ID}] OWNER: sign in as the superuser in the browser window now showing the console sign-in page. Waiting up to ${OWNER_WAIT_MS / 1000} s.`);
    }
    await expect(u.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'Privacy' }), 'the owner signs in as the superuser in the owner window').toBeVisible({ timeout: FIXTURES ? 30000 : OWNER_WAIT_MS });
    await mark(u);
    await u.bringToFront();
    await nu.marker();

    await test.step('2 erase a customer', async () => {
      await chapterCard(u, nu, { num: 2, title: 'Erase a customer', subtitle: 'The owner\'s screen' }, { say: 'e-seat' });
      await nav(u, 'Privacy');
      await expect(u.getByRole('heading', { level: 1, name: 'Privacy' })).toBeVisible();
      const idBox = u.getByLabel('Customer id');
      await idBox.evaluate((el) => { el.style.webkitTextSecurity = 'disc'; }); // typed as dots: no id on screen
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
      const done = u.locator('#main').getByText('Erased.', { exact: true }); // #main: the caption band reads the same word
      await expect(done).toBeVisible(); // "Only partly erased." fails the take
      await expect(u.getByText(`C**${ERASE.slice(-2)} is erased.`, { exact: false })).toBeVisible();
      await expect(u.getByText(ERASE), 'the id is never shown in full').toHaveCount(0);
      await kase.shot(u, '02-erased');
      await nu.point('e-done', done.locator('xpath=..'), { hold: 2500 });
    });

    await test.step('3 the record', async () => {
      await chapterCard(u, nu, { num: 3, title: 'The record', subtitle: 'The owner\'s screen' }, { ms: 2400 });
      await nav(u, 'Audit log');
      const heading = u.getByRole('heading', { level: 1, name: 'Audit log' });
      await expect(heading).toBeVisible();
      const table = u.getByRole('table', { name: 'Audit log' });
      await expect(table).toBeVisible();
      await nu.point('l-page', heading, { hold: 1200 });
      const rowsWith = (...texts) => (FIXTURES ? table.getByRole('row').nth(1) : texts.reduce((r, t) => r.filter({ hasText: t }), table.getByRole('row'))); // fixture: the first row stands in
      const erased = rowsWith('erasure.run', 'success').first();
      if (!FIXTURES) await expect(erased).toContainText(`C**${ERASE.slice(-2)}`); // the product's own mask
      await nu.point('l-erase', erased, { hold: 2500, pad: 2 });
      const verify = u.getByRole('button', { name: 'Verify chain' });
      await nu.show('l-verify', verify, () => verify.click(), { actAt: 3000, hold: 800 });
      const ok = u.locator('#main').getByText('Chain verified.', { exact: true }); // #main: the caption band reads the same words
      await expect(ok, 'Verify chain reads "Chain verified."').toBeVisible({ timeout: 30000 });
      if (!FIXTURES) expect((await verifyNow()).rows, 'the chain holds at least the rows seen before the take').toBeGreaterThanOrEqual(chainRows);
      await kase.shot(u, '03-chain');
      await nu.point('l-chain', ok.locator('xpath=..'), { hold: 3000 });
      const filters = u.getByRole('search', { name: 'Filter the audit log' });
      await nu.show('l-call', filters, async () => {
        await filters.getByLabel('Action').click(); await typeSlow(u, 'tools.call');
        await filters.getByRole('button', { name: 'Apply filters' }).click();
      }, { hold: 1200 });
      const call = rowsWith('tools.call', 'tool_ok').first();
      await expect(call, 'a tool call on the chain is in the log').toBeVisible({ timeout: 15000 });
      await kase.shot(u, '04-tool-call');
      await nu.point('l-call-row', call, { hold: 3000, pad: 2 });
      const tail = { title: 'Prove the record', subtitle: 'What this does not show: what else an erase leaves (checked by host tests), Forget my voice on the customer page, the audit verify command line, a real bank.', tag: 'Demo data' };
      await card(u, tail, { n: nu, say: ['limits', 'next'], keep: true }); // one end card; the video ends on it
      await pause(u, 800);
    });
  } finally {
    ns.write(); // one shared cue log for both seats
    writeFileSync(`${kase.dir}/writes.json`, JSON.stringify(writes, null, 2));
  }
});
