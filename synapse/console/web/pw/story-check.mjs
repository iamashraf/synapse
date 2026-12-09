/* global console, process, history, dispatchEvent, PopStateEvent, document, URL */
// The call story on the call page: .main scrolls, the page never scrolls sideways, and picking the last step brings its heading on screen.
// Run: npm run dev:shots, then node pw/story-check.mjs [shots-dir]   (BASE, PW_FROM as in shell-360.mjs)
import { mkdirSync } from 'node:fs';
import { createRequire } from 'node:module';
import { pickFixtureUser } from './pick.mjs';

const { chromium } = createRequire(process.env.PW_FROM ?? new URL('../../../../e2e/package.json', import.meta.url))('playwright');
const BASE = process.env.BASE ?? 'http://127.0.0.1:5174';
const shots = process.argv[2];
if (shots) mkdirSync(shots, { recursive: true });

const browser = await chromium.launch();
let failed = 0;
for (const [width, height] of [[1440, 800], [1280, 720], [1920, 1080], [390, 844]]) {
  for (const colorScheme of ['light', 'dark']) {
    const ctx = await browser.newContext({ viewport: { width, height }, colorScheme, reducedMotion: 'reduce' });
    const page = await ctx.newPage();
    await page.goto(BASE + '/');
    await pickFixtureUser(page, 'supervisor');
    await page.evaluate(() => { history.pushState({}, '', '/wall/story-angry'); dispatchEvent(new PopStateEvent('popstate')); });
    await page.getByTestId('story-board-step').first().waitFor();
    await page.waitForTimeout(1000);
    const name = `${width}x${height}-${colorScheme}`;
    if (shots) await page.screenshot({ path: `${shots}/${name}-top.png` });

    const scroll = await page.evaluate(() => {
      const main = document.querySelector('.main');
      const taller = main.scrollHeight > main.clientHeight;
      main.scrollTop = main.scrollHeight;
      const moved = main.scrollTop > 0;
      main.scrollTop = 0;
      const root = document.documentElement;
      return { scrolls: !taller || moved, taller, sideways: main.scrollWidth > main.clientWidth || root.scrollWidth > root.clientWidth };
    });
    await page.getByTestId('story-board-step').last().click();
    const heading = page.getByRole('heading', { level: 2, name: /^Step \d+ of/ });
    const box = await heading.boundingBox();
    const seen = box !== null && box.y >= 0 && box.y + box.height <= height && box.x >= 0 && box.x + box.width <= width;
    const focused = await heading.evaluate((el) => el === document.activeElement);
    if (shots) await page.screenshot({ path: `${shots}/${name}-last-step.png` });

    const ok = scroll.scrolls && !scroll.sideways && seen && focused;
    console.log(`${name}: taller ${scroll.taller}, scrolls ${scroll.scrolls}, sideways ${scroll.sideways}, heading in view ${seen} (y ${box && Math.round(box.y)}), focused ${focused} ${ok ? 'ok' : 'FAIL'}`);
    if (!ok) failed++;
    await ctx.close();
  }
}
await browser.close();
process.exit(failed ? 1 : 0);
