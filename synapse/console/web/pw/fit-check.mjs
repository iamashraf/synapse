/* global console, process, history, dispatchEvent, PopStateEvent, URL */
// No clipped text or overflow on the wall and call detail at 1024/1280/1440 and 200% zoom (512x450).
// Run: npm run dev:shots (fixtures, pinned "now", port 5174), then node pw/fit-check.mjs
import { createRequire } from 'node:module';
import { pickFixtureUser } from './pick.mjs';
import { findOverflow } from '../../../../e2e/lib/no-overflow.mjs';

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
const sizes = [[1024, 768], [1280, 720], [1440, 900], [1920, 984], [512, 450]]; // 1920x984: the demo recorder's page viewport (1080 minus the browser frame bar)
const paths = ['/wall', '/wall/long-text-1', '/wall/long-text-2', '/wall/a210'];

const browser = await chromium.launch();
let failed = 0;
for (const [width, height] of sizes) {
  const ctx = await browser.newContext({ viewport: { width, height } });
  await ctx.clock.setFixedTime(NOW);
  const page = await ctx.newPage();
  await page.goto(BASE + '/');
  await pickFixtureUser(page, 'supervisor'); // fixture user lives in memory: switch, then navigate client-side
  for (const p of paths) {
    await page.evaluate((to) => { history.pushState({}, '', to); dispatchEvent(new PopStateEvent('popstate')); }, p);
    await page.waitForTimeout(800);
    const text = (await page.innerText('main')).replace(/\s+/g, ' ');
    if (/needs a supervisor|Not available/.test(text)) throw new Error(`${p}: not rendered as supervisor: ${text.slice(0, 80)}`);
    const bad = await findOverflow(page, 'body');
    console.log(`${width}x${height} ${p}: ${bad.length ? bad.length + ' overflow' : 'ok'}`);
    for (const b of bad) console.log(`   ${b.selector} '${b.text}' ${b.scrollWidth}x${b.scrollHeight} in ${b.clientWidth}x${b.clientHeight}`);
    failed += bad.length;
  }
  await ctx.close();
}
await browser.close();
process.exit(failed ? 1 : 0);
