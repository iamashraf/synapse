// D11 pages: 10 console pages x 3 demo roles x (1280, 360). Records render (heading, "not available" gate), console errors, 4xx/5xx API responses, horizontal scroll at 360. No writes, no model, $0.
// Roles come from ROLES (admin, supervisor, agent, superuser; superuser credentials only via DEMO_ROSTER). Each row also carries `expect` and `ok`, derived from nav-by-roles.json:
// listed for the role -> must render (not gated); listed only for other roles -> must be gated; the role's sidebar links must equal its nav paths.
import { test, CONSOLE, ROLES, signIn } from './lib.mjs';
import { expectation, navPaths } from './roles.mjs';
import { writeFileSync } from 'node:fs';

const PAGES = ['/audit', '/team', '/queue', '/alerts', '/quality', '/simulator', '/agents', '/knowledge/answers', '/knowledge/documents', '/admin/privacy'];
test('D11-pages console page sweep', async ({ kase }) => {
  const rows = [];
  for (const role of Object.keys(ROLES)) {
    const { context, page } = await kase.open(role); page.setDefaultTimeout(15000);
    await signIn(context, role);
    let errs = [], bad = [];
    page.on('console', (m) => { if (m.type() === 'error') errs.push(m.text().slice(0, 160)); });
    page.on('pageerror', (e) => errs.push(`pageerror ${String(e.message).slice(0, 160)}`));
    page.on('response', (r) => { if (r.status() >= 400 && r.url().startsWith(CONSOLE)) bad.push(`${r.status()} ${new URL(r.url()).pathname}`); });
    await page.goto(`${CONSOLE}/`); await page.waitForLoadState('networkidle').catch(() => {});
    const links = await page.$$eval('nav[aria-label="Main"] a[href]', (as) => as.map((a) => new URL(a.href).pathname));
    const want = navPaths(role);
    rows.push({ role, page: 'nav', expect: 'nav', ok: want.every((x) => links.includes(x)) && links.every((x) => want.includes(x)), links });
    for (const p of PAGES) for (const w of [1280, 360]) {
      errs = []; bad = [];
      await page.setViewportSize({ width: w, height: w === 360 ? 740 : 720 });
      const nav = await page.goto(`${CONSOLE}${p}`); await page.waitForLoadState('networkidle').catch(() => {}); await page.waitForTimeout(800);
      const info = await page.evaluate(() => ({ h: (document.querySelector('h1,h2')?.textContent ?? '').trim().slice(0, 60), gated: /not available|forbidden|no access|not allowed/i.test(document.body.innerText),
        hscroll: document.documentElement.scrollWidth > document.documentElement.clientWidth + 1, len: document.body.innerText.length }));
      await kase.shot(page, `${role}${p.replace(/\//g, '-')}-${w}`);
      const expect = expectation(role, p), ok = expect === null || (expect === 'gated') === info.gated;
      rows.push({ role, page: p, width: w, nav: nav?.status(), ...info, expect, ok, consoleErrors: [...errs], badResponses: [...bad] });
      writeFileSync(`${kase.dir}/results.json`, JSON.stringify(rows, null, 2));
    }
  }
  console.table(rows.map((r) => ({ role: r.role, page: r.page, w: r.width, h: r.h, gated: r.gated, hscroll: r.hscroll, ce: r.consoleErrors.length, bad: r.badResponses.join(',') })));
});
