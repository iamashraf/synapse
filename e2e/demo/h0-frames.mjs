// Still frames for the h0 edit (scripts/demo_h0_cut.mjs): full cards drawn by cards.mjs, and caption overlays (transparent PNG)
// that cover the source demo's own burned-in caption. Lives under e2e/ so @playwright/test resolves from e2e/node_modules.
import { readFileSync } from 'node:fs';
import { chromium } from '@playwright/test';
import { card } from './cards.mjs';

// the console's own IBM Plex files, inlined: a bare page has no font-src, and the cards must match the cards filmed in the console
const FONTS = new URL('../../synapse/console/web/fonts/IBM-Plex/', import.meta.url);
const plex = (w, f) => `@font-face{font-family:"IBM Plex Sans";font-weight:${w};src:url(data:font/woff2;base64,${readFileSync(new URL(f, FONTS)).toString('base64')}) format("woff2")}`;

// The source caption (ui.mjs caption: 22 px, 8 px padding, top or bottom 12 px, about 43 px high) sits inside this box.
// 560 px wide covers a source caption of up to 44 characters; scripts/demo_h0_cut.mjs checks the sources stay under that.
export const COVER = { width: 560, edge: 6, height: 54 };
export const VIEW = { width: 1280, height: 720 };

// specs: [{ file, card: { title, subtitle?, kicker?, tag? } } | { file, caption: { text, band: 'top' | 'bottom' } }]
export async function renderFrames(specs) {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({ viewport: VIEW });
    for (const s of specs) {
      await page.setContent('<!doctype html><html><body style="margin:0;background:transparent"></body></html>');
      if (s.card) {
        await page.addStyleTag({ content: plex(400, 'IBMPlexSans-Regular.woff2') + plex(600, 'IBMPlexSans-SemiBold.woff2') });
        await card(page, s.card, { ms: 0, keep: true });
        await page.evaluate(() => document.fonts.ready);
        await page.screenshot({ path: s.file });
        continue;
      }
      await page.evaluate(([t, band, c]) => {
        const e = document.createElement('div');
        e.textContent = t;
        e.style.cssText = `position:fixed;left:50%;transform:translateX(-50%);${band}:${c.edge}px;box-sizing:border-box;min-width:${c.width}px;max-width:90vw;height:${c.height}px;display:flex;align-items:center;justify-content:center;padding:0 16px;background:#111;color:#fff;font:600 22px system-ui;border-radius:8px;white-space:nowrap`;
        document.body.append(e);
      }, [s.caption.text, s.caption.band, COVER]);
      await page.screenshot({ path: s.file, omitBackground: true });
    }
  } finally {
    await browser.close();
  }
}
