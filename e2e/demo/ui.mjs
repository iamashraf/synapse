// Pacing and caption helpers for the demo specs (same as the ones inside 01-lost-card-chat.spec.mjs).
export const pause = (page, ms) => page.waitForTimeout(ms);
export const THINK = 2500; // a viewer's beat after each agent reply
// slow, deterministic typing: 55..95 ms per key, no randomness
export async function typeSlow(page, text) {
  for (const [i, ch] of [...text].entries()) await page.keyboard.type(ch, { delay: 55 + ((i * 37) % 41) });
}
export async function caption(page, text, { bottom = 12 } = {}) {
  await page.evaluate(([t, b]) => {
    let el = document.getElementById('demo-caption');
    if (!t) { el?.remove(); return; } // empty text clears the caption
    if (!el) {
      el = document.createElement('div'); el.id = 'demo-caption';
      el.style.cssText = 'position:fixed;left:50%;transform:translateX(-50%);z-index:99999;background:#111;color:#fff;font:600 16px system-ui;padding:8px 16px;border-radius:8px;max-width:90vw;opacity:.92';
      document.body.append(el);
    }
    el.style.bottom = `${b}px`;
    el.textContent = t;
  }, [text, bottom]);
}
