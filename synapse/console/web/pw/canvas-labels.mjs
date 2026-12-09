/* global console, process, document, URL */
// The flow canvas draws no box on another and cuts no text (chips, stubs, notes, card titles and summaries, attachment labels),
// on every fixture flow and on a call's Flow tab, wide and narrow, light and dark.
// jsdom cannot measure text, so this runs in a browser. The routing rules behind it are unit-tested on all real flows (routes.test.ts).
// Run: npm run dev:shots (fixtures, port 5174), then BASE=http://127.0.0.1:5174 node pw/canvas-labels.mjs
import { createRequire } from 'node:module';

let chromium;
try {
  // Playwright is installed in the repo e2e/ folder (npm ci there); PW_FROM may point at another package.json.
  ({ chromium } = createRequire(process.env.PW_FROM ?? new URL('../../../../e2e/package.json', import.meta.url))('playwright'));
} catch {
  console.error('playwright not found: run npm ci in e2e/ or set PW_FROM to a package.json that has it');
  process.exit(2);
}
const BASE = process.env.BASE ?? 'http://127.0.0.1:5174';
const flows = ['card-lost', 'branch-hours', 'lost_card_line', 'long-names', 'dispute_line', 'card_state', 'dispute-intake', 'main_line'];

/** In the page: pairs of boxes that overlap (a card's own tags and badges excepted) and labels whose text is wider or taller than their box. */
const measure = () => {
  const all = (s) => [...document.querySelectorAll(s)];
  const boxes = all('.flows-canvas-edge-label, .flows-canvas-stub, .flows-canvas-node, .flows-canvas-exit, .flows-canvas-start, .flows-canvas-badge, .flows-canvas-now, .flows-canvas-diff, .flows-canvas-note, .flows-canvas-attach, .flows-canvas-attach-label');
  const name = (e) => e.getAttribute('aria-label') ?? `${e.className.split(' ')[0]} ${e.textContent.trim().slice(0, 30)}`;
  const meet = (a, b) => {
    const p = a.getBoundingClientRect();
    const s = b.getBoundingClientRect();
    return Math.min(p.right, s.right) - Math.max(p.left, s.left) > 1 && Math.min(p.bottom, s.bottom) - Math.max(p.top, s.top) > 1;
  };
  const step = (e) => e.closest('.flows-canvas-step');
  // a card's own tags and badges sit on it, and a label hangs from its own circle
  const own = (a, b) => a.contains(b) || b.contains(a) || (step(a) !== null && step(a) === step(b) && (a.matches('.flows-canvas-node') || b.matches('.flows-canvas-node')));
  const hits = [];
  boxes.forEach((a, i) => { for (const b of boxes.slice(i + 1)) if (!own(a, b) && meet(a, b)) hits.push(`${name(a)} x ${name(b)}`); });
  const cut = all('.flows-canvas-edge-label, .flows-canvas-stub, .flows-canvas-note, .flows-canvas-title, .flows-canvas-sub, .flows-canvas-attach-label').filter((l) => l.scrollWidth > l.clientWidth + 1 || l.scrollHeight > l.clientHeight + 2).map(name);
  return { cards: all('.flows-canvas-node').length, hits, cut };
};

const browser = await chromium.launch();
let failed = 0;
for (const [width, height] of [[1440, 900], [768, 1000]]) {
  for (const colorScheme of ['light', 'dark']) {
    const ctx = await browser.newContext({ viewport: { width, height }, colorScheme });
    const page = await ctx.newPage();
    for (const flow of [...flows, 'call a210']) {
      if (flow === 'call a210') {
        await page.goto(`${BASE}/wall/a210?as=admin%2Bsupervisor`);
        // narrow screens show the call's panels as tabs; wide ones show the flow beside the rest
        await page.waitForTimeout(1500);
        const tab = page.locator('[role=tab]').filter({ hasText: /^Flow$/ });
        if (await tab.count() > 0) await tab.first().click();
      } else await page.goto(`${BASE}/flows/${flow}?as=superuser`);
      await page.locator('.flows-canvas-node').first().waitFor({ timeout: 15000 });
      await page.waitForTimeout(600);
      const r = await page.evaluate(measure);
      const ok = r.cards > 0 && r.hits.length === 0 && r.cut.length === 0;
      console.log(`${String(width)} ${colorScheme} ${flow}: ${String(r.cards)} cards, ${String(r.hits.length)} overlaps, ${String(r.cut.length)} cut ${ok ? 'ok' : 'FAIL'}`);
      for (const line of [...r.hits, ...r.cut.map((c) => `cut: ${c}`)]) console.log(`  ${line}`);
      if (!ok) failed++;
    }
    await ctx.close();
  }
}
await browser.close();
process.exit(failed > 0 ? 1 : 0);
