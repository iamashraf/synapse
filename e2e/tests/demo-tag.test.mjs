// Real-browser check of the Demo data tag: node --test e2e/tests/demo-tag.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';

test('the Demo data tag covers no page content: the console shell and a page that scrolls itself', async () => {
  const { demoTag } = await import('../demo/ui.mjs');
  const { chromium } = await import('playwright');
  const browser = await chromium.launch();
  try {
    for (const [width, height] of [[1280, 720], [360, 740]]) {
      const page = await browser.newPage({ viewport: { width, height } });
      const pages = {
        // the console: a 100vh shell whose own area scrolls, its last line at the bottom of the viewport
        shell: '<style>body{margin:0}.app{height:100vh;display:flex;flex-direction:column}.main{flex:1;overflow:auto;padding:0 8px}</style><div class="app"><div class="main"><div style="height:2000px"></div><p id="last">Roll back makes a new draft</p></div></div>',
        // a customer page: the body scrolls
        body: '<style>body{margin:0}</style><div style="height:2000px"></div><p id="last" style="margin:0">Roll back makes a new draft</p>',
      };
      for (const [kind, html] of Object.entries(pages)) {
        await page.setContent(html);
        await demoTag(page);
        await page.evaluate(() => { document.querySelector('.main')?.scrollTo(0, 1e6); window.scrollTo(0, 1e6); });
        const [tag, last] = await Promise.all(['#demo-tag', '#last'].map((s) => page.locator(s).boundingBox()));
        const hit = tag.x < last.x + last.width && last.x < tag.x + tag.width && tag.y < last.y + last.height && last.y < tag.y + tag.height;
        assert.ok(!hit, `${kind} at ${width}: tag ${JSON.stringify(tag)} covers ${JSON.stringify(last)}`);
        assert.ok(last.y + last.height <= height && tag.y + tag.height <= height, `${kind} at ${width}: both on screen`);
      }
      await page.close();
    }
  } finally {
    await browser.close();
  }
});
