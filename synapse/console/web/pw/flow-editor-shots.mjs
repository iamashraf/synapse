/* global console, process, document, history, dispatchEvent, PopStateEvent, URL */
// Screenshots of the flow editor against the fixtures, next to the mockup frame, with layout asserts.
// Run: VITE_FIXTURES=1 npx vite --host 127.0.0.1 --port 5174, then BASE=http://127.0.0.1:5174 node pw/flow-editor-shots.mjs <screen> [<screen>...]
import { createRequire } from 'node:module';
import { mkdtempSync } from 'node:fs';
import { homedir, tmpdir } from 'node:os';
import { join } from 'node:path';

let chromium;
try {
  ({ chromium } = createRequire(process.env.PW_FROM ?? new URL('../../../../e2e/package.json', import.meta.url))('playwright'));
} catch {
  console.error('playwright not found: run npm ci in e2e/ or set PW_FROM to a package.json that has it');
  process.exit(2);
}
const BASE = process.env.BASE ?? 'http://127.0.0.1:5174';
const MOCKUP = `file://${homedir()}/notes/synapse/specs/2026-11-23-flow-editor-redesign-mockup-v2.html`;
const OUT = process.env.SHOTS_OUT ?? mkdtempSync(join(tmpdir(), 'flow-editor-shots-'));

/** name -> { path, prepare(page), mockup, canvas }; later tasks add screens. `canvas` defaults to true. */
const screens = {
  editor: {
    path: '/flows/lost_card_line?version=v005',
    prepare: (page) => page.locator('.flows-canvas-node', { hasText: /^lost_card/ }).first().click(),
    mockup: 'editor',
  },
};

const wanted = process.argv.slice(2);
const unknown = wanted.filter((w) => !(w in screens));
if (wanted.length === 0 || unknown.length > 0) {
  console.error(`usage: node pw/flow-editor-shots.mjs <screen>...  (screens: ${Object.keys(screens).join(', ')})${unknown.length ? `; unknown: ${unknown.join(', ')}` : ''}`);
  process.exit(2);
}

console.log(`output: ${OUT}`);
const browser = await chromium.launch();
const context = await browser.newContext({ viewport: { width: 1280, height: 720 } });
const page = await context.newPage();
await page.goto(BASE + '/');
await page.selectOption('select', 'admin'); // fixture user lives in memory: switch, then navigate client-side
let failed = 0;
const check = (ok, what) => { console.log(`${ok ? 'ok  ' : 'FAIL'} ${what}`); if (!ok) failed++; };

for (const name of wanted) {
  const screen = screens[name];
  await page.evaluate((to) => { history.pushState({}, '', to); dispatchEvent(new PopStateEvent('popstate')); }, screen.path);
  await page.waitForTimeout(800);
  await screen.prepare(page);
  for (const theme of ['light', 'dark']) {
    if (theme === 'dark') await page.getByRole('button', { name: 'Switch to dark theme' }).click();
    await page.waitForTimeout(400);
    if (screen.canvas !== false) {
      const box = await page.locator('.flows-canvas').first().boundingBox();
      check(box !== null && box.width >= 900 && box.height >= 600, `${name} ${theme}: canvas ${box && Math.round(box.width)} x ${box && Math.round(box.height)} (need 900 x 600)`);
    }
    if (screen.canvas !== false) {
      for (const density of ['Comfortable', 'Compact']) {
        await page.getByRole('group', { name: 'Density' }).getByRole('button', { name: density }).click();
        // scrollWidth counts hidden tooltips, so measure what is drawn: the right edge of everything but tooltip text, and the three groups side by side.
        const bar = await page.getByRole('toolbar', { name: 'Flow' }).evaluate((el) => {
          const box = el.getBoundingClientRect();
          const right = Math.max(...[...el.querySelectorAll('*')].filter((e) => !e.closest('.tip-text') && e.getClientRects().length > 0).map((e) => e.getBoundingClientRect().right));
          const [a, b, c] = ['.flows-bar-start', '.flows-bar-mid', '.flows-bar-end'].map((q) => el.querySelector(q).getBoundingClientRect());
          const h1 = el.querySelector('h1');
          return { h: box.height, over: Math.round(right - box.right), apart: a.right <= b.left + 1 && b.right <= c.left + 1, cut: h1.scrollWidth > h1.clientWidth };
        });
        check(Math.round(bar.h) === 44 && bar.over <= 0 && bar.apart, `${name} ${theme} ${density}: bar height ${Math.round(bar.h)} (need 44), overflow ${bar.over}, groups apart ${bar.apart}, name cut ${bar.cut}`);
      }
      await page.getByRole('group', { name: 'Density' }).getByRole('button', { name: 'Comfortable' }).click();
    }
    const m = await page.evaluate(() => ({ sh: document.documentElement.scrollHeight, ch: document.documentElement.clientHeight, sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth }));
    check(m.sh <= m.ch && m.sw <= m.cw, `${name} ${theme}: page ${m.sw} x ${m.sh} in ${m.cw} x ${m.ch}`);
    await page.screenshot({ path: join(OUT, `app-${name}-${theme}.png`) });
  }
  await page.getByRole('button', { name: 'Switch to light theme' }).click(); // back to light for the next screen
  const shot = await context.newPage();
  await shot.setViewportSize({ width: 1280, height: 720 });
  await shot.goto(`${MOCKUP}#${screen.mockup}`);
  await shot.waitForTimeout(300);
  await shot.locator('#frame').screenshot({ path: join(OUT, `mockup-${name}.png`) });
  await shot.close();
}
await browser.close();
process.exit(failed ? 1 : 0);
