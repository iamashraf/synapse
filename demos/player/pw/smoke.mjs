/* global console, process, document, window, getComputedStyle */
// Smoke test of the committed page from file://, no server: node pw/smoke.mjs [screenshot dir]
// It needs at least one demos/<name>.mp4. With none tracked, build a page in a temporary demos folder (build-manifest.ts <dir>) and set PLAYER_PAGE.
// Uses e2e/'s Playwright (npm ci in e2e/, or PW_FROM=<a package.json that has playwright>).
// PW_CHANNEL=chrome uses installed Chrome; Playwright's own Chromium may lack H.264.
import { createRequire } from 'node:module';
import { mkdirSync } from 'node:fs';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

let chromium;
try {
  ({ chromium } = createRequire(process.env.PW_FROM ?? new URL('../../../e2e/package.json', import.meta.url))('playwright'));
} catch {
  console.error('playwright not found: run npm ci in e2e/ or set PW_FROM to a package.json that has it');
  process.exit(2);
}

// PLAYER_PAGE=dist/index.html checks the publish build instead of the committed page.
const page0 = pathToFileURL(resolve(process.env.PLAYER_PAGE ?? resolve(import.meta.dirname, '../../index.html'))).href;
const shots = process.argv[2] ? resolve(process.argv[2]) : null;
if (shots) mkdirSync(shots, { recursive: true });
const fails = [];
const check = (ok, what) => { console.log(`${ok ? 'ok  ' : 'FAIL'} ${what}`); if (!ok) fails.push(what); };

const browser = await chromium.launch(process.env.PW_CHANNEL ? { channel: process.env.PW_CHANNEL } : {});
const ctx = await browser.newContext({ viewport: { width: 1280, height: 900 }, colorScheme: 'light' });
const page = await ctx.newPage();
const errors = [];
page.on('pageerror', (e) => errors.push(String(e)));
page.on('console', (m) => { if (m.type() === 'error') errors.push(m.text()); });
const shot = async (name, full = true) => { if (shots) await page.screenshot({ path: `${shots}/${name}.png`, fullPage: full }); };

await page.goto(page0);
const manifest = await page.evaluate(() => window.DEMO_MANIFEST);
check(Boolean(manifest), 'manifest embedded as window.DEMO_MANIFEST');
check(await page.locator('.card').count() === manifest.demos.length, `library shows ${manifest.demos.length} demos`);
const slugOf = (file) => file.split('/').at(-1).replace(/\.mp4$/, '');
const [A, B = A] = manifest.demos.map((d) => slugOf(d.file));
if (!A) { console.error('no recorded demo to smoke test'); process.exit(2); }
await shot('library-light');
check(await page.getByRole('button', { name: /Approve|Reject|Publish/ }).count() === 0 && !(await page.evaluate(() => window.DEMO_REVIEW)), 'public page has no review controls');

const codec = await page.evaluate(() => document.createElement('video').canPlayType('video/mp4; codecs="avc1.42E01E, opus"'));
check(codec !== '', `browser can play H.264 + Opus MP4 (canPlayType: "${codec}")`);

async function playChecks(slug) {
  await page.goto(`${page0}#/demo/${slug}`);
  await page.waitForFunction(() => document.querySelector('video')?.readyState >= 1, null, { timeout: 15000 });
  await page.keyboard.press('m');
  await page.getByRole('button', { name: /^Play/ }).click();
  await page.waitForFunction(() => document.querySelector('video').currentTime > 1.5, null, { timeout: 15000 });
  check(true, `${slug}: video plays (currentTime advances)`);
  await page.keyboard.press('k');
  check(await page.evaluate(() => document.querySelector('video').paused), `${slug}: k pauses`);

  await page.goto(`${page0}#/demo/${slug}?t=2`);
  await page.waitForFunction(() => Math.abs(document.querySelector('video')?.currentTime - 2) < 1, null, { timeout: 15000 });
  check(true, `${slug}: deep link ?t=2 seeks to 2 s`);
}

await playChecks(A);
await shot('player-light', false);
await playChecks(B);

await page.emulateMedia({ colorScheme: 'dark' });
await page.waitForTimeout(400);
const bg = await page.evaluate(() => getComputedStyle(document.body).backgroundColor);
check(bg === 'rgb(16, 19, 18)', `dark theme background (${bg})`);
await shot('player-dark', false);
await page.goto(page0);
await shot('library-dark');

await page.emulateMedia({ colorScheme: 'light' });
await page.setViewportSize({ width: 390, height: 844 });
await page.goto(page0);
const overflow = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);
check(!overflow, 'no horizontal scroll at 390 px (library)');
await shot('library-390');
await playChecks(A);
check(!(await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth)), 'no horizontal scroll at 390 px (player)');
await shot('player-390');


check(errors.length === 0, `no page errors${errors.length ? `: ${errors.join(' | ')}` : ''}`);
await browser.close();
console.log(fails.length ? `${fails.length} failed` : 'all passed');
process.exit(fails.length ? 1 : 0);
