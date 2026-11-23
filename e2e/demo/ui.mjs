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
// A highlight ring plus a pointer dot that glides to the target. Styled through element.style (CSSOM), like the caption, so a strict CSP is fine.
export async function pointAt(page, target, { glide = 700 } = {}) {
  await target.scrollIntoViewIfNeeded();
  const b = await target.boundingBox();
  if (!b) return;
  await page.evaluate(([b, g]) => {
    const mk = (id, css) => {
      let el = document.getElementById(id);
      if (!el) { el = document.createElement('div'); el.id = id; el.style.cssText = `position:fixed;pointer-events:none;z-index:99998;${css}`; document.body.append(el); }
      return el;
    };
    const ring = mk('demo-ring', 'border:3px solid #f5a623;border-radius:8px;box-shadow:0 0 0 4px rgba(245,166,35,.35);left:0;top:0;width:0;height:0');
    const dot = mk('demo-dot', 'width:18px;height:18px;margin:-9px 0 0 -9px;border-radius:50%;background:#f5a623;border:2px solid #fff;left:40vw;top:90vh');
    ring.style.transition = dot.style.transition = `all ${g}ms ease-in-out`;
    ring.style.left = `${b.x - 4}px`; ring.style.top = `${b.y - 4}px`; ring.style.width = `${b.width + 8}px`; ring.style.height = `${b.height + 8}px`;
    dot.style.left = `${b.x + Math.min(b.width / 2, 120)}px`; dot.style.top = `${b.y + Math.min(b.height / 2, 24)}px`;
  }, [b, glide]);
  await page.waitForTimeout(glide);
}
export const clearPointer = (page) => page.evaluate(() => { document.getElementById('demo-ring')?.remove(); document.getElementById('demo-dot')?.remove(); });
