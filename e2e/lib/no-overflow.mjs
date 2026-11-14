// Boxes size to their text: no clipped content, nothing past the viewport.
//   import { assertNoOverflow, findOverflow } from './lib/no-overflow.mjs';
//   await assertNoOverflow(page);                      // whole body
//   const bad = await findOverflow(page, '.detail');   // [{ selector, tag, className, text, ... }]
// Scroll regions are skipped via `ignore` (default: [data-scroll], [role=table], .tblwrap, .flows-canvas, plus .sr screen-reader-only spans and .tip-text tooltips, which are clipped or hidden on purpose).
export async function findOverflow(page, rootSelector = 'body', { ignore = '[data-scroll], [role=table], .tblwrap, .flows-canvas, .sr, .tip-text' } = {}) {
  return page.evaluate(
    ({ rootSelector, ignore }) => {
      const root = document.querySelector(rootSelector);
      if (!root) throw new Error(`no-overflow: root not found: ${rootSelector}`);
      const path = (el) => {
        const parts = [];
        for (let n = el; n && n !== document.documentElement; n = n.parentElement) {
          const i = n.parentElement ? [...n.parentElement.children].indexOf(n) + 1 : 1;
          parts.unshift(`${n.tagName.toLowerCase()}:nth-child(${i})`);
        }
        return parts.join(' > ');
      };
      const limit = Math.min(root.getBoundingClientRect().right, document.documentElement.clientWidth) + 1;
      const out = [];
      for (const el of [root, ...root.querySelectorAll('*')]) {
        if (ignore && el.closest(ignore)) continue;
        const cs = getComputedStyle(el);
        if (cs.display === 'none' || cs.position === 'fixed') continue;
        const clips = (v) => v === 'hidden' || v === 'clip';
        const clippedX = clips(cs.overflowX) && el.scrollWidth > el.clientWidth + 1;
        const clippedY = clips(cs.overflowY) && el.scrollHeight > el.clientHeight + 1;
        const r = el.getBoundingClientRect();
        // The .sr visually-hidden utility is 1px by design.
        const beyond = el !== root && r.width > 0 && r.right > limit && !el.classList.contains('sr');
        if (clippedX || clippedY || beyond) {
          out.push({
            selector: path(el), tag: el.tagName.toLowerCase(), className: String(el.getAttribute('class') ?? ''),
            text: (el.textContent ?? '').trim().slice(0, 40),
            scrollWidth: el.scrollWidth, clientWidth: el.clientWidth, scrollHeight: el.scrollHeight, clientHeight: el.clientHeight,
          });
        }
      }
      return out;
    },
    { rootSelector, ignore },
  );
}

export async function assertNoOverflow(page, rootSelector, options) {
  const bad = await findOverflow(page, rootSelector, options);
  if (bad.length) {
    throw new Error(`${bad.length} overflowing element(s):\n` + bad.map((b) => `  ${b.selector} "${b.text}" (${b.scrollWidth}x${b.scrollHeight} in ${b.clientWidth}x${b.clientHeight})`).join('\n'));
  }
}
