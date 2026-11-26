/* global console, process, history, dispatchEvent, PopStateEvent, document, URL */
// The page never scrolls sideways at 360 px: scrollWidth <= clientWidth on the shell, for each fixture role and a few routes.
// Run: npm run dev:shots (fixtures, pinned "now", port 5174), then BASE=http://127.0.0.1:5174 node pw/shell-360.mjs
import { createRequire } from 'node:module';
import { pickFixtureUser } from './pick.mjs';

let chromium;
try {
  // Playwright is installed in the repo e2e/ folder (npm ci there); PW_FROM may point at another package.json.
  ({ chromium } = createRequire(process.env.PW_FROM ?? new URL('../../../../e2e/package.json', import.meta.url))('playwright'));
} catch {
  console.error('playwright not found: run npm ci in e2e/ or set PW_FROM to a package.json that has it');
  process.exit(2);
}
// The page clock is frozen at the same time `npm run dev:shots` pins as the fixture "now", so timers and dates repeat run to run.
const NOW = new Date(process.env.FIXTURE_NOW ?? '2026-11-13T14:02:11Z');
const BASE = process.env.BASE ?? 'http://127.0.0.1:5174';
const paths = ['/', '/wall', '/desk', '/desk/calls', '/desk/call/x', '/desk/wrapup/x', '/states', '/overview', '/agents', '/knowledge/answers', '/knowledge/answers/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa2', '/admin/privacy', '/knowledge/documents', '/knowledge/documents/wire-fees', '/flows/lost_card_line'];

const browser = await chromium.launch();
let failed = 0;
for (const role of ['agent', 'supervisor', 'admin', 'superuser']) {
  const ctx = await browser.newContext({ viewport: { width: 360, height: 740 } });
  await ctx.clock.setFixedTime(NOW);
  const page = await ctx.newPage();
  await page.goto(BASE + '/');
  await pickFixtureUser(page, role); // fixture user lives in memory: switch, then navigate client-side
  for (const p of paths) {
    await page.evaluate((to) => { history.pushState({}, '', to); dispatchEvent(new PopStateEvent('popstate')); }, p);
    await page.waitForTimeout(800);
    const { sw, cw } = await page.evaluate(() => ({ sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth }));
    console.log(`${role} ${p}: scrollWidth ${sw} clientWidth ${cw} ${sw <= cw ? 'ok' : 'FAIL'}`);
    if (sw > cw) failed++;
    for (const tip of await page.locator('.top [data-tip]').all()) { // every top-bar tooltip, shown, fits in the viewport
      if (!(await tip.isVisible())) continue;
      await tip.hover();
      await page.locator('.tip-pop').last().waitFor({ state: 'visible', timeout: 2000 }).catch(() => undefined);
      const box = await page.locator('.tip-pop').last().boundingBox();
      const fits = box !== null && box.x >= 0 && box.x + box.width <= cw;
      console.log(`  tooltip x ${box && Math.round(box.x)}..${box && Math.round(box.x + box.width)} ${fits ? 'ok' : 'FAIL'}`);
      if (!fits) failed++;
    }
  }
}
await browser.close();
process.exit(failed ? 1 : 0);
