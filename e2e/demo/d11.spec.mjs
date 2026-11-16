// D11 pages: 10 console pages x 3 demo roles x (1280, 360). Records render (heading, "not available" gate), console errors, 4xx/5xx API responses, horizontal scroll at 360. No writes, no model, $0.
// No superuser key in the harness ROLES: /audit is visited with the three existing roles and the superuser-only check is skipped.
import { test, CONSOLE, signIn } from './lib.mjs';
import { writeFileSync } from 'node:fs';

const PAGES = ['/audit', '/team', '/queue', '/alerts', '/quality', '/simulator', '/agents', '/knowledge/answers', '/knowledge/documents', '/admin/privacy'];
test('D11-pages console page sweep', async ({ kase }) => {
  const rows = [];
  for (const role of ['admin', 'supervisor', 'agent']) {
    const { context, page } = await kase.open(role); page.setDefaultTimeout(15000);
    await signIn(context, role);
    let errs = [], bad = [];
    page.on('console', (m) => { if (m.type() === 'error') errs.push(m.text().slice(0, 160)); });
    page.on('pageerror', (e) => errs.push(`pageerror ${String(e.message).slice(0, 160)}`));
    page.on('response', (r) => { if (r.status() >= 400 && r.url().startsWith(CONSOLE)) bad.push(`${r.status()} ${new URL(r.url()).pathname}`); });
    for (const p of PAGES) for (const w of [1280, 360]) {
      errs = []; bad = [];
      await page.setViewportSize({ width: w, height: w === 360 ? 740 : 720 });
      const nav = await page.goto(`${CONSOLE}${p}`); await page.waitForLoadState('networkidle').catch(() => {}); await page.waitForTimeout(800);
      const info = await page.evaluate(() => ({ h: (document.querySelector('h1,h2')?.textContent ?? '').trim().slice(0, 60), gated: /not available|forbidden|no access|not allowed/i.test(document.body.innerText),
        hscroll: document.documentElement.scrollWidth > document.documentElement.clientWidth + 1, len: document.body.innerText.length }));
      await kase.shot(page, `${role}${p.replace(/\//g, '-')}-${w}`);
      rows.push({ role, page: p, width: w, nav: nav?.status(), ...info, consoleErrors: [...errs], badResponses: [...bad] });
      writeFileSync(`${kase.dir}/results.json`, JSON.stringify(rows, null, 2));
    }
  }
  console.table(rows.map((r) => ({ role: r.role, page: r.page, w: r.width, h: r.h, gated: r.gated, hscroll: r.hscroll, ce: r.consoleErrors.length, bad: r.badResponses.join(',') })));
});
