// Shared by the CX voice demo specs (lost-card-by-voice, pin-on-the-keypad, quiet-caller). Area-owned: the shared kit is not touched.
// Copied from chat-becomes-a-call.spec.mjs (recorded take 1), where these ran live: the page cover, the test-device relabel, the console id mask,
// the quiet-window gate for narration during a call, and the transcript reads through the console API as supervisor.
import { waitAgentTurn } from './audio-mixer.mjs';
import { expect, CONSOLE } from './lib.mjs';
import { getJson } from './sv-lib.mjs';

// the page-load cover: the mixer's black marker is drawn when its recorder starts; the cover under it hides the bare page until the first card
export const COVER = `document.addEventListener('DOMContentLoaded', () => { const c = document.createElement('div'); c.id = 'demo-card'; c.style.cssText = 'position:fixed;inset:0;z-index:2147483646;background:#F2F4F1'; document.body.append(c); });`;
// the call panel lists the browser's virtual test devices: shown as "Test microphone" / "Test speaker"
export const RELABEL = `const fix = () => { if (!document.body) return; const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT); for (let n = w.nextNode(); n; n = w.nextNode()) { const v = n.nodeValue.replace('Fake Default Audio Input', 'Test microphone').replace('Fake Default Audio Output', 'Test speaker'); if (v !== n.nodeValue) n.nodeValue = v; } }; new MutationObserver(fix).observe(document, { childList: true, subtree: true, characterData: true });`;
// console pages: call ids cut to dots plus 4 characters, customer ids to C, dots and 2 digits, as they enter the DOM
const ID_RE = '\\b[0-9a-f]{8,}\\b';
const SHORT_RE = '\\bCall ref [0-9A-Za-z]{4}\\b|\\bCall (?=[0-9A-Za-z]*\\d)[0-9A-Za-z]{4}\\b';
const CID_RE = '\\bC(?!1234\\b)\\d{4}\\b';
export const MASK_IDS = `const mask = (t) => t.replace(new RegExp(${JSON.stringify(ID_RE)}, 'g'), (m) => '••••••••' + m.slice(-4)).replace(new RegExp(${JSON.stringify(SHORT_RE)}, 'g'), (m) => (m.startsWith('Call ref') ? 'Call ref' : 'Call') + ' ••••').replace(new RegExp(${JSON.stringify(CID_RE)}, 'g'), (m) => 'C••' + m.slice(-2));
const run = () => {
  if (!document.body) return;
  const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n = w.nextNode(); n; n = w.nextNode()) { const m = mask(n.nodeValue); if (m !== n.nodeValue) n.nodeValue = m; }
  for (const el of document.body.querySelectorAll('*')) {
    const kids = [...el.childNodes];
    if (kids.length < 2 || kids.some((c) => c.nodeType !== 3)) continue;
    const all = kids.map((c) => c.nodeValue).join(''), m = mask(all);
    if (m !== all) { kids[0].nodeValue = m; for (const c of kids.slice(1)) c.nodeValue = ''; }
  }
};
new MutationObserver(run).observe(document, { childList: true, subtree: true, characterData: true });`;
export const BIG_PILL = () => { const sh = new CSSStyleSheet(); sh.replaceSync('.pill{zoom:1.2}'); document.adoptedStyleSheets = [...document.adoptedStyleSheets, sh]; }; // CSP blocks <style>
export const squash = (s) => s.toLowerCase().replace(/[^a-z0-9]/g, '');

// several locators as one spotlight target (their bounding box together)
export const together = (...locs) => ({
  scrollIntoViewIfNeeded: () => locs[0].scrollIntoViewIfNeeded(),
  async boundingBox() {
    const bs = (await Promise.all(locs.map((l) => l.boundingBox()))).filter(Boolean);
    const x = Math.min(...bs.map((b) => b.x)), y = Math.min(...bs.map((b) => b.y));
    return { x, y, width: Math.max(...bs.map((b) => b.x + b.width)) - x, height: Math.max(...bs.map((b) => b.y + b.height)) - y };
  },
});

// a <dt>label</dt><dd>value</dd> pair on the console call page
export const fact = (s, label) => { const dt = s.locator('dt').filter({ hasText: new RegExp(`^${label}$`) }); return { dt, dd: dt.locator('xpath=following-sibling::dd[1]') }; };

// The call's record through the console API (supervisor), and narration that waits for a quiet window in the call.
// idleMs: a narrated line starts only if it ends before that much quiet (as chat-becomes-a-call; the idle prompt there is a spec constant, not in source).
export function voiceCall(page, apiCtx, nc, dur, { idleMs = 25000 } = {}) {
  const c = { id: '' };
  const room = (id, extra = 1800) => page.waitForFunction(([needMs, idle]) => { const q = window.__mix.quietMs(); return q === -1 || (q >= 1500 && (q + needMs <= idle || q > idle + 5000 || needMs > idle - 1500)); }, [dur[id] * 1000 + extra, idleMs], { polling: 150, timeout: 180000 });
  c.point = async (id, ...a) => { await room(id); return nc.point(id, ...a); };
  c.say = async (id, o) => { await room(id, 600); return nc.say(id, o); };
  c.record = () => getJson(apiCtx, CONSOLE, `/api/calls/${c.id}`);
  c.actions = async () => (await getJson(apiCtx, CONSOLE, `/api/calls/${c.id}/actions`)).items;
  c.transcript = async () => (await c.record()).transcript;
  c.agentText = (t, from) => t.slice(from).filter((x) => x.who === 'agent').map((x) => x.text).join(' ');
  c.said = async (re, from, what, timeout = 60000) => { // the assistant's words after turn `from` match `re`
    await expect.poll(async () => re.test(c.agentText(await c.transcript(), from)), { message: what, timeout, intervals: [1500] }).toBe(true);
  };
  c.listen = async (end, label) => { // the assistant's reply starts after `end` and finishes (1.5 s quiet)
    await page.waitForFunction((since) => window.__mix.lastLoud > since, end, { timeout: 120000, polling: 150 });
    await waitAgentTurn(page, end);
    console.log(`${label}: the assistant answered`);
  };
  return c;
}
