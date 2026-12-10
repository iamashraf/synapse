import { LOOK } from './cards.mjs'; // a cycle (cards imports ui), safe: LOOK is read only when demoTag runs
export const pause = (page, ms) => page.waitForTimeout(ms);
export const THINK = 2500;
export async function typeSlow(page, text) {
  await page.keyboard.type(text, { delay: 70 });
}
export async function caption(page, text, { bottom = 12, top } = {}) { // top: place the band at the top instead (for pages whose bottom holds content)
  await page.evaluate(([t, b, tp]) => {
    let el = document.getElementById('demo-caption');
    if (!t) { el?.remove(); return; }
    if (!el) {
      el = document.createElement('div'); el.id = 'demo-caption';
      el.style.cssText = 'position:fixed;left:50%;right:auto;margin:0;border:0;overflow:visible;box-sizing:border-box;transform:translateX(-50%);z-index:2147483647;background:#111;color:#fff;font:600 22px system-ui;padding:8px 16px;border-radius:8px;max-width:90vw;opacity:.92';
      document.body.append(el);
      let over = null;
      const place = () => {
        const c = document.getElementById('demo-caption'), d = document.querySelector('dialog:modal');
        if (!c || d === over) return;
        over = d;
        const room = d?.getBoundingClientRect().left;
        c.style.left = d ? `${room / 2}px` : '50%';
        c.style.maxWidth = d ? `${room - 16}px` : '90vw';
        if (d) { c.popover = 'manual'; c.showPopover(); } else c.removeAttribute('popover');
      };
      new MutationObserver(place).observe(document, { subtree: true, childList: true, attributes: true, attributeFilter: ['open'] });
      queueMicrotask(place);
    }
    el.style.bottom = tp === undefined ? `${b}px` : 'auto';
    el.style.top = tp === undefined ? 'auto' : `${tp}px`;
    el.textContent = t;
  }, [text, bottom, top]);
}
export const FADE_MS = 400;
export const SMALL = { w: 160, h: 40 };
export const spotPad = (b) => (b.width < SMALL.w || b.height < SMALL.h ? 16 : 8);
// Where the arrow tip lands: the bottom-right corner of the padded cut-out, so the arrow body hangs outside it, never over the text.
// Near the right/bottom viewport edge it flips to the left/top corner. Pure, for node --test.
export function cursorSpot(b, vp, pad = spotPad(b), arrow = { w: 22, h: 30 }) {
  const right = b.x + b.width + pad, bottom = b.y + b.height + pad;
  return { x: right + arrow.w > vp.width ? b.x - pad : right, y: bottom + arrow.h > vp.height ? b.y - pad : bottom, flipX: right + arrow.w > vp.width, flipY: bottom + arrow.h > vp.height };
}
// Shrinks the pad so the cut-out and its ring stay 2 px inside the viewport (a dock field at the right edge was cut off). Pure, for node --test.
export const fitPad = (b, vp, pad) => Math.max(0, Math.min(pad, b.x - 2, b.y - 2, vp.width - 2 - b.x - b.width, vp.height - 2 - b.y - b.height));
// The caption covers no lit target: when its band overlaps the cut-out it moves to the other edge (returns the new top in px), else null. Pure, for node --test.
export function captionTop(cap, cut, vp, edge = 12) {
  const hit = (r) => r.x < cut.x + cut.width && cut.x < r.x + r.width && r.y < cut.y + cut.height && cut.y < r.y + r.height;
  if (!cap || !hit(cap)) return null;
  const top = cap.y < vp.height / 2 ? vp.height - cap.height - edge : edge;
  return hit({ ...cap, y: top }) ? null : top;
}
// small "Demo data" tag in the bottom-left corner for the whole video. It sits in a 40 px strip it keeps free at the
// bottom, so it never covers content: the console shell (.app, 100vh, its own scroll areas) is made that much shorter,
// and a page that scrolls itself gets that much end padding.
export const demoTag = (page, text = 'Demo data') => page.evaluate(([t, look]) => {
  if (document.getElementById('demo-tag')) return;
  const strip = new CSSStyleSheet(); strip.replaceSync('body{padding-bottom:40px}.app{height:calc(100vh - 40px)!important}');
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, strip];
  const el = document.createElement('div'); el.id = 'demo-tag'; el.textContent = t;
  el.style.cssText = `position:fixed;left:8px;bottom:8px;z-index:2147483647;pointer-events:none;background:${look.accentBg};color:${look.accent};border:1px solid ${look.border};font:600 13px system-ui;padding:3px 10px;border-radius:999px`;
  document.body.append(el);
}, [text, LOOK]);
// Where the lit target ended up against the cut-out the spotlight drew: { target, cut, off } in px (off: the largest edge gap beyond the pad), or null.
const spotMisfit = async (page, target, pad) => {
  const t = await target.boundingBox(), c = await page.evaluate(() => { const r = document.getElementById('demo-spot')?.getBoundingClientRect(); return r && { x: r.x, y: r.y, width: r.width, height: r.height }; });
  if (!t || !c) return null;
  return { target: t, cut: c, off: Math.max(Math.abs(c.x - (t.x - pad)), Math.abs(c.y - (t.y - pad)), Math.abs(c.width - (t.width + 2 * pad)), Math.abs(c.height - (t.height + 2 * pad))) };
};
// pad: px around the target (default spotPad); a small one keeps the cut-out off neighbouring rows.
// Returns the alignment check { target, cut, off, redraws } after the glide. A target that moved meanwhile (a late layout shift, a scroll still settling) is redrawn.
export async function pointAt(page, target, opts = {}, tries = 3) {
  const { glide = 700, pad: padOpt } = opts;
  await target.scrollIntoViewIfNeeded();
  let b = await target.boundingBox();
  if (!b) return null;
  const vp = page.viewportSize?.() ?? { width: 1280, height: 720 };
  // scrollIntoViewIfNeeded leaves a target at the very edge, under the sticky save bar or the caption: centre it
  if (target.evaluate && b.height < vp.height * 0.7 && (b.y < 60 || b.y + b.height > vp.height - 120)) {
    await target.evaluate((e) => e.scrollIntoView({ block: 'center', behavior: 'instant' }));
    await page.waitForTimeout(200);
    b = await target.boundingBox();
    if (!b) return null;
  }
  const pad = fitPad(b, vp, padOpt ?? spotPad(b)), tip = cursorSpot(b, vp, pad);
  const cap = await page.evaluate(() => { const e = document.getElementById('demo-caption'); if (!e) return null; const r = e.getBoundingClientRect(); return { x: r.x, y: r.y, width: r.width, height: r.height }; });
  const top = captionTop(cap, { x: b.x - pad, y: b.y - pad, width: b.width + 2 * pad, height: b.height + 2 * pad }, vp);
  if (typeof top === 'number') await page.evaluate((t) => { const e = document.getElementById('demo-caption'); if (e) { e.style.top = `${t}px`; e.style.bottom = 'auto'; } }, top);
  await page.evaluate(([b, pad, tip, g, fade]) => {
    const dark = matchMedia('(prefers-color-scheme: dark)').matches;
    const accent = getComputedStyle(document.documentElement).getPropertyValue('--accent').trim() || (dark ? '#7FA8FF' : '#1F5BC4');
    const mk = (id, css, svg) => {
      let el = document.getElementById(id);
      if (!el) {
        el = svg ? document.createElementNS('http://www.w3.org/2000/svg', 'svg') : document.createElement('div');
        el.id = id; el.style.cssText = `position:fixed;pointer-events:none;z-index:2147483646;opacity:0;${css}`; document.body.append(el);
        void el.offsetWidth;
      }
      return el;
    };
    const spot = mk('demo-spot', 'box-sizing:border-box;border-radius:8px;box-shadow:0 0 0 9999px rgba(0,0,0,.45);left:0;top:0;width:0;height:0');
    const cur = mk('demo-cursor', 'left:40vw;top:90vh;width:22px;height:30px;overflow:visible', true);
    if (!cur.firstChild) {
      cur.setAttribute('viewBox', '0 0 22 30');
      const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
      path.setAttribute('d', 'M1 1 L1 22 L6.5 17 L10.5 26.5 L14 25 L10 15.8 L17.5 15.8 Z');
      path.setAttribute('fill', '#111'); path.setAttribute('stroke', '#fff'); path.setAttribute('stroke-width', '1.6'); path.setAttribute('stroke-linejoin', 'round');
      cur.append(path);
    }
    if (document.querySelector('dialog:modal')) {
      if (!spot.matches(':popover-open')) {
        spot.popover = 'manual';
        Object.assign(spot.style, { margin: '0', padding: '0', right: 'auto', bottom: 'auto', overflow: 'visible', background: 'transparent' });
        spot.showPopover(); void spot.offsetWidth;
        const c = document.getElementById('demo-caption');
        if (c?.matches(':popover-open')) { c.hidePopover(); c.showPopover(); }
      }
    } else spot.removeAttribute('popover');
    const first = spot.style.opacity !== '1';
    spot.style.border = `2px solid ${accent}`;
    spot.style.transition = first ? `opacity ${fade}ms ease` : `all ${fade}ms ease-in-out`;
    cur.style.transition = `left ${g}ms ease-in-out, top ${g}ms ease-in-out, opacity ${fade}ms ease`;
    if (first) { spot.style.left = `${b.x - pad}px`; spot.style.top = `${b.y - pad}px`; spot.style.width = `${b.width + 2 * pad}px`; spot.style.height = `${b.height + 2 * pad}px`; void spot.offsetWidth; spot.style.transition = `all ${fade}ms ease-in-out`; }
    spot.style.opacity = cur.style.opacity = '1';
    spot.style.left = `${b.x - pad}px`; spot.style.top = `${b.y - pad}px`; spot.style.width = `${b.width + 2 * pad}px`; spot.style.height = `${b.height + 2 * pad}px`;
    cur.style.left = `${tip.x - (tip.flipX ? 22 : 0)}px`; cur.style.top = `${tip.y - (tip.flipY ? 30 : 0)}px`;
    cur.style.transform = `scale(${tip.flipX ? -1 : 1},${tip.flipY ? -1 : 1})`;
    window.__demoTip = tip;
  }, [b, pad, tip, glide, FADE_MS]);
  await page.waitForTimeout(Math.max(glide, FADE_MS));
  const fit = await spotMisfit(page, target, pad);
  if (fit && fit.off > 2 && tries > 1) return pointAt(page, target, { ...opts, glide: 200 }, tries - 1).then((r) => r && { ...r, redraws: (r.redraws ?? 0) + 1 });
  return fit && { ...fit, pad, redraws: 0 };
}
export const clickRipple = (page) => page.evaluate(() => {
  const t = window.__demoTip; if (!t) return;
  const r = document.createElement('div');
  r.style.cssText = `position:fixed;pointer-events:none;z-index:2147483646;left:${t.x - 14}px;top:${t.y - 14}px;width:28px;height:28px;box-sizing:border-box;border-radius:50%;border:3px solid #fff;box-shadow:0 0 0 2px #111`;
  document.body.append(r);
  r.animate([{ transform: 'scale(.3)', opacity: 1 }, { transform: 'scale(1.6)', opacity: 0 }], { duration: 450, easing: 'ease-out' }).finished.then(() => r.remove());
});
// fade out at the end of a beat; the elements stay (invisible) so the next beat slides in from here. remove: true on teardown.
export const clearPointer = (page, { remove = false } = {}) => page.evaluate(([rm, fade]) => new Promise((res) => {
  const els = ['demo-spot', 'demo-cursor'].map((i) => document.getElementById(i)).filter(Boolean);
  els.forEach((e) => { e.style.opacity = '0'; });
  setTimeout(() => { if (rm) els.forEach((e) => e.remove()); res(); }, fade);
}), [remove, FADE_MS]);

// Recording layout for the customer page: one big chat column that fills the frame and never scrolls the page, so the latest message, the
// verification form and the composer are always on screen. Only the page's heading, footer and call panel are left out (the product's own
// narrow layout shows the chat alone too). For chat-only demos: it hides #call, so never use it on a call. `topPx` stays clear for the caption band.
export const callerSheet = ({ zoom = 1.15, topPx = 56 } = {}) => `
  body{padding-bottom:0!important}
  .skip,.hd,.hero,.ft,.priv,.tabs,#call{display:none!important}
  #root{zoom:${zoom}}
  .wrap{box-sizing:border-box;height:${720 / zoom}px;max-width:880px;padding:${topPx / zoom}px 16px 8px!important;display:flex;flex-direction:column;overflow:hidden}
  .strip{margin-top:0}
  .panels{flex:1 1 0;min-height:0;grid-template-columns:minmax(0,1fr)!important;grid-template-rows:minmax(0,1fr);align-items:stretch!important;margin-top:8px}
  #chat{max-height:none!important;min-height:0;overflow:hidden}
  #chat .lt{flex:1 1 0!important;display:flex;flex-direction:column;min-height:64px!important}
  #chat .log{flex:1 1 0!important;height:auto!important;min-height:64px!important;padding-block:8px;gap:6px}
  #chat>header,#chat .steps{padding-block:6px}
  #chat .comp{padding-block:6px 8px;gap:4px}
  #chat .phone{padding-block:2px;line-height:1.3}
  #chat .phone p{margin:0}
`;
export const callerView = (page, opts) => page.evaluate((css) => {
  const sh = new CSSStyleSheet(); sh.replaceSync(css); document.adoptedStyleSheets = [...document.adoptedStyleSheets, sh];
}, callerSheet(opts));
