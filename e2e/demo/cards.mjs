// Full-viewport title, cold-open and end cards, and a small chip, drawn in the page in the console's light look (tokens.css).
// Styled through element.style only, so a strict CSP is fine. A card is narratable: pass { say: '<line id>' } and the card stays up while n.say plays.
// A chapter shows no card: chapterCard() only records it in cues.json (chapters: [{ title, start, seat? }]) through n.chapter(); the muxer prints the times.
import { pause, caption } from './ui.mjs';

export const CARD_MS = 2000;
// light-theme values of synapse/console/web/src/styles/tokens.css
export const LOOK = { bg: '#F2F4F1', surface: '#FFFFFF', text: '#151A19', muted: '#4B5552', accent: '#1F5BC4', accentBg: '#E4ECFA', border: '#D5DAD4', font: '"IBM Plex Sans", system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif' };

// what a card shows: { title, subtitle?, kicker?, tag?, diagram? }; `num` is ignored (no "Chapter N" kicker anywhere)
// diagram: a left-to-right chain [{ label, beside?: [label] }]; the beside labels sit as chips under that step (concept cards)
export function cardModel({ title, subtitle, kicker, tag, diagram }) {
  if (!title) throw new Error('a card needs a title');
  return { kicker: kicker ?? '', title, subtitle: subtitle ?? '', tag: tag ?? '', diagram: diagram ?? [] };
}

async function draw(page, m) {
  await page.evaluate(([m, L]) => {
    document.getElementById('demo-card')?.remove();
    const mk = (parent, css, text) => { const e = document.createElement('div'); e.style.cssText = css; if (text) e.textContent = text; parent.append(e); return e; };
    const root = document.createElement('div'); root.id = 'demo-card';
    root.style.cssText = `position:fixed;inset:0;z-index:2147483646;background:${L.bg};color:${L.text};font-family:${L.font};display:flex;align-items:center;justify-content:center;`;
    const box = mk(root, `background:${L.surface};border:1px solid ${L.border};border-radius:12px;box-shadow:0 8px 24px rgba(21,26,25,.16);padding:48px 64px;max-width:${m.diagram.length ? 1500 : 860}px;text-align:left;border-left:6px solid ${L.accent};`);
    if (m.kicker) mk(box, `color:${L.accent};font-weight:600;font-size:18px;letter-spacing:.06em;text-transform:uppercase;margin-bottom:12px;`, m.kicker);
    mk(box, 'font-weight:600;font-size:44px;line-height:1.15;', m.title);
    if (m.subtitle) mk(box, `color:${L.muted};font-size:22px;line-height:1.4;margin-top:16px;`, m.subtitle);
    if (m.diagram.length) {
      const row = mk(box, 'display:flex;align-items:flex-start;gap:20px;margin-top:40px;');
      m.diagram.forEach((step, i) => {
        if (i) mk(row, `color:${L.accent};font-size:32px;font-weight:600;padding-top:14px;`, '\u2192');
        const col = mk(row, 'display:flex;flex-direction:column;align-items:center;gap:12px;');
        mk(col, `background:${L.accentBg};color:${L.accent};border:2px solid ${L.accent};border-radius:10px;padding:14px 26px;font-weight:600;font-size:26px;`, step.label);
        if (step.beside?.length) mk(col, `color:${L.muted};font-size:20px;`, '\u2195 beside it');
        for (const b of step.beside ?? []) mk(col, `background:${L.surface};color:${L.text};border:1.5px dashed ${L.accent};border-radius:999px;padding:6px 20px;font-size:22px;`, b);
      });
    }
    if (m.tag) mk(box, `display:inline-block;margin-top:28px;background:${L.accentBg};color:${L.accent};font-weight:600;font-size:15px;padding:4px 12px;border-radius:999px;`, m.tag);
    document.body.append(root);
  }, [m, LOOK]);
}
const erase = (page) => page.evaluate(() => document.getElementById('demo-card')?.remove());

// Shows a card. With { say } (a line id or a list of ids) and a narrator `n` the card stays while those lines play, each with its own caption;
// otherwise it shows alone for `ms`, with the caption cleared. { keep: true } leaves the card up (the last card of a video).
export async function card(page, spec, { n, say, ms = CARD_MS, keep = false } = {}) {
  await draw(page, cardModel(spec));
  await page.evaluate(() => new Promise((r) => {
    setTimeout(() => { const b = globalThis.document?.getElementById('demo-card')?.firstChild; if (b?.style) b.style.boxShadow = '0 8px 24px rgba(21,26,25,.17)'; }, 300);
    setTimeout(r, 1000);
    if (globalThis.requestAnimationFrame) requestAnimationFrame(() => requestAnimationFrame(() => r())); else r();
  }));
  if (say) for (const id of [].concat(say)) await n.say(id);
  else { await caption(page, ''); await pause(page, ms); }
  if (!keep) await erase(page);
}

// A chapter: records its start (cues.json) and shows NO card. With { say } (a line id or a list) the lines play over the live screen, as a card's did.
// It still removes #demo-card: a seat's COVER init script hides the page behind one until the first card or chapter.
export async function chapterCard(page, n, spec, { say } = {}) {
  n.chapter(cardModel(spec).title);
  await erase(page);
  if (say) for (const id of [].concat(say)) await n.say(id);
  else await n.clearCaption();
}

// Small chip, top-left; empty text removes it (no spec uses it now)
export async function chip(page, text) {
  await page.evaluate(([t, L]) => {
    let el = document.getElementById('demo-chip');
    if (!t) { el?.remove(); return; }
    if (!el) {
      el = document.createElement('div'); el.id = 'demo-chip';
      el.style.cssText = `position:fixed;top:8px;left:8px;z-index:2147483645;background:${L.accentBg};color:${L.accent};border:1px solid ${L.border};font:600 13px ${L.font};padding:4px 10px;border-radius:999px;pointer-events:none;`;
      document.body.append(el);
    }
    el.textContent = t;
  }, [text, LOOK]);
}
