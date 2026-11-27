/* global console, process, document, history, dispatchEvent, PopStateEvent, URL, localStorage, getComputedStyle, HTMLInputElement */
// Boots a built bundle under the exact production CSP header and fails on any violation (ADR 0084).
// The header is read from <dir>/csp-header.txt (scripts/write-csp.mjs writes exactly cspHeader there).
//   node pw/csp-boot.mjs dist                 the production build: the sign-in page must render
//   node pw/csp-boot.mjs dist-csp --fixtures  a VITE_FIXTURES=1 build (npm run test:csp): every role and route, every popup opened
// Fails on securitypolicyviolation, pageerror, a <style> element or an inline <script>.
import { createServer } from 'node:http';
import { createRequire } from 'node:module';
import { existsSync, readFileSync, statSync } from 'node:fs';
import { extname, join, resolve } from 'node:path';
import { pickFixtureUser, pickOption } from './pick.mjs';

let chromium;
try {
  ({ chromium } = createRequire(process.env.PW_FROM ?? new URL('../../../../e2e/package.json', import.meta.url))('playwright'));
} catch {
  console.error('playwright not found: run npm ci in e2e/ or set PW_FROM to a package.json that has it');
  process.exit(2);
}

const dir = resolve(process.argv[2] ?? 'dist');
const fixtures = process.argv.includes('--fixtures');
const header = readFileSync(join(dir, 'csp-header.txt'), 'utf8').trim();
const TYPES = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.woff2': 'font/woff2', '.svg': 'image/svg+xml', '.txt': 'text/plain', '.json': 'application/json' };

const server = createServer((req, res) => {
  const path = new URL(req.url ?? '/', 'http://x').pathname;
  if (path.startsWith('/api/')) { res.writeHead(401, { 'content-type': 'application/json', 'content-security-policy': header }).end('{"title":"signed out"}'); return; }
  const file = join(dir, path);
  const real = file.startsWith(dir) && existsSync(file) && statSync(file).isFile() ? file : join(dir, 'index.html'); // the SPA falls back to index.html
  res.writeHead(200, { 'content-type': TYPES[extname(real)] ?? 'application/octet-stream', 'content-security-policy': header });
  res.end(readFileSync(real));
});
await new Promise((ok) => { server.listen(0, '127.0.0.1', ok); });
const BASE = `http://127.0.0.1:${server.address().port}`;

const problems = [];
const browser = await chromium.launch();
const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 } });
const page = await ctx.newPage();
await page.addInitScript(() => {
  document.addEventListener('securitypolicyviolation', (e) => { console.error(`CSP-VIOLATION ${e.violatedDirective} ${e.blockedURI} ${e.sourceFile}:${e.lineNumber}`); });
});
page.on('console', (m) => { if (m.type() === 'error' && /CSP-VIOLATION|Content Security Policy|TrustedHTML|TrustedScript/.test(m.text())) problems.push(m.text()); });
page.on('pageerror', (e) => { problems.push(`pageerror ${e.message}`); });

const inlineCount = () => page.evaluate(() => document.querySelectorAll('style, script:not([src])').length);
const go = (to) => page.evaluate((p) => { history.pushState({}, '', p); dispatchEvent(new PopStateEvent('popstate')); }, to);
let opened = 0;

/** Opens every enabled select trigger and popup button on the page, then closes it with Escape. */
async function openEverything(where) {
  const triggers = page.locator('[role="combobox"]:not([aria-disabled="true"]):not([disabled]), button[aria-haspopup]:not([aria-disabled="true"])');
  const count = Math.min(await triggers.count(), 8);
  for (let i = 0; i < count; i++) {
    const t = triggers.nth(i);
    if (!(await t.isVisible())) continue;
    await t.click({ timeout: 2000 }).catch(() => undefined);
    await page.waitForTimeout(150);
    if (await page.locator('[role="listbox"]:visible, [role="menu"]:visible, [role="dialog"]:not(dialog):visible').count()) opened++;
    await page.keyboard.press('Escape');
    await page.waitForTimeout(100);
  }
  for (const tip of (await page.locator('[data-tip]').all()).slice(0, 4)) { // ui/Tooltip triggers
    if (await tip.isVisible()) { await tip.hover().catch(() => undefined); await page.waitForTimeout(250); }
  }
  const inline = await inlineCount();
  if (inline > 0) problems.push(`${where}: ${inline} <style> or inline <script> element(s)`);
}

await page.goto(`${BASE}/`);
await page.waitForTimeout(800);
if (!fixtures) {
  if ((await page.locator('form').count()) === 0) problems.push('the sign-in form did not render');
  await openEverything('sign-in');
  // Remembered usernames make the field a combobox that loads lazily (ui/LazyAutocomplete): it must keep focus and arrive styled.
  await page.evaluate(() => { localStorage.setItem('synapse.recent-usernames', JSON.stringify(['ari', 'bea'])); });
  await page.reload();
  // Untouched: the field autofocuses; the lazy swap must keep focus and must not mark it touched (no blur, no error).
  await page.getByRole('combobox', { name: 'Username' }).waitFor({ timeout: 5000 });
  await page.waitForTimeout(300);
  const untouched = await page.evaluate(() => { const a = document.activeElement; return { role: a?.getAttribute('role'), invalid: a?.getAttribute('aria-invalid'), errors: document.querySelectorAll('form .err').length }; });
  if (untouched.role !== 'combobox' || untouched.invalid !== null || untouched.errors !== 0) problems.push(`sign-in: the untouched field lost focus or shows an error after the lazy swap (${JSON.stringify(untouched)})`);
  const field = page.getByLabel('Username');
  await field.focus();
  await page.keyboard.type('a'); // may land in the plain fallback input before the chunk arrives
  await page.getByRole('combobox', { name: 'Username' }).waitFor({ timeout: 5000 });
  await page.keyboard.type('r');
  const list = page.locator('[role="listbox"]:visible');
  await list.waitFor({ timeout: 5000 }).catch(() => { problems.push('sign-in: the recent-usernames list did not open'); });
  const state = await page.evaluate(() => {
    const a = document.activeElement;
    const pop = document.querySelector('.pop');
    const css = pop ? getComputedStyle(pop) : null;
    return { role: a?.getAttribute('role'), value: a instanceof HTMLInputElement ? a.value : null, border: css?.borderTopWidth, radius: css?.borderTopLeftRadius, bg: css?.backgroundColor };
  });
  if (state.role !== 'combobox' || state.value !== 'ar') problems.push(`sign-in: focus or text lost across the lazy swap (${JSON.stringify(state)})`);
  if (state.border !== '1px' || state.radius !== '6px' || state.bg === 'rgba(0, 0, 0, 0)') problems.push(`sign-in: the lazy list arrived unstyled (${JSON.stringify(state)})`);
  await page.keyboard.press('Escape');
} else {
  const paths = ['/', '/wall', '/desk', '/desk/calls', '/desk/call/x', '/desk/wrapup/x', '/states', '/overview', '/agents', '/tools', '/cost', '/policies', '/knowledge/answers', '/knowledge/documents', '/flows', '/flows/lost_card_line', '/lines', '/users', '/admin/privacy', '/audit', '/settings', '/simulator', '/team', '/queue', '/alerts', '/quality', '/customers/locks'];
  for (const role of ['agent', 'supervisor', 'admin', 'superuser']) {
    await go('/');
    await page.waitForTimeout(400);
    await pickFixtureUser(page, role);
    for (const p of paths) {
      await go(p);
      await page.waitForTimeout(500);
      await openEverything(`${role} ${p}`);
    }
  }
  // A Select inside a modal <dialog> must open above it and take a pick (the page outside is inert under showModal).
  await go('/');
  await pickFixtureUser(page, 'admin');
  await go('/lines');
  await page.waitForTimeout(600);
  const bind = page.getByRole('button', { name: /^Change the version that / }).first();
  if (await bind.count()) {
    await bind.click();
    const version = page.locator('dialog[open]').getByRole('combobox', { name: 'Version' });
    await version.click();
    await page.locator('[role="listbox"]:visible').waitFor();
    const values = await page.locator('[role="listbox"]:visible [role="option"]:not([aria-selected="true"])').evaluateAll((os) => os.map((o) => o.getAttribute('data-value')));
    await page.keyboard.press('Escape');
    if ((await page.locator('dialog[open]').count()) !== 1) problems.push('Escape on an open Select closed the dialog around it');
    const target = values.find(Boolean);
    if (target) {
      await pickOption(page, version, target);
      if ((await page.locator('dialog[open]').count()) !== 1) problems.push('picking an option closed the dialog');
    } else problems.push('the Version select in the bind dialog showed no options');
  } else problems.push('no bind dialog found on /lines');
  console.log(`opened ${opened} popups`);
  if (opened < 10) problems.push(`only ${opened} popups opened: the walk found too few triggers`);
}

await browser.close();
server.close();
if (problems.length > 0) {
  console.error(`csp-boot: ${problems.length} problem(s)\n${[...new Set(problems)].join('\n')}`);
  process.exit(1);
}
console.log(`csp-boot: ${fixtures ? 'fixture' : 'production'} bundle in ${dir} ran under "${header}" with no violation`);
