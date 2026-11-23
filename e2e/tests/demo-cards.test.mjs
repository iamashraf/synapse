// Offline checks of the title/chapter cards: node --test e2e/tests/demo-cards.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { card, chapterCard, chip, cardModel, LOOK } from '../demo/cards.mjs';
import { narrator } from '../demo/narrate.mjs';
import { caption } from '../demo/ui.mjs';

// a page that runs the evaluate callbacks against a tiny fake DOM
function fakePage() {
  const nodes = [], byId = {};
  const el = () => ({ style: { cssText: '' }, children: [], textContent: '', append(c) { this.children.push(c); }, remove() { delete byId[this.id]; } });
  const document = { getElementById: (i) => byId[i], createElement: el, body: { append(e) { byId[e.id] = e; nodes.push(e); } } };
  return { nodes, byId, waited: [], evaluate: async (fn, arg) => { globalThis.document = document; globalThis.window = { __mix: { t0: 1000 } }; try { return await fn(arg); } finally { delete globalThis.document; delete globalThis.window; } }, waitForTimeout(ms) { this.waited.push(ms); return Promise.resolve(); } };
}

test('cardModel: chapter kicker, title required', () => {
  assert.deepEqual(cardModel({ num: 2, title: 'Prove who you are', subtitle: "The customer's screen" }), { kicker: 'Chapter 2', title: 'Prove who you are', subtitle: "The customer's screen", tag: '' });
  assert.throws(() => cardModel({}), /needs a title/);
});

test('a silent card shows full viewport in the console look for CARD_MS, then goes', async () => {
  const p = fakePage();
  let seen;
  const orig = p.waitForTimeout.bind(p);
  p.waitForTimeout = (ms) => { seen = p.byId['demo-card']; return orig(ms); };
  await card(p, { num: 1, title: 'Ask for help', tag: 'Demo data' });
  assert.equal(p.waited[0], 2000);
  assert.match(seen.style.cssText, /position:fixed;inset:0/);
  assert.ok(seen.style.cssText.includes(LOOK.bg));
  const texts = seen.children[0].children.map((c) => c.textContent);
  assert.deepEqual(texts, ['CHAPTER 1'.replace('CHAPTER', 'Chapter'), 'Ask for help', 'Demo data']);
  assert.equal(p.byId['demo-card'], undefined, 'removed afterwards');
});

test('chapterCard logs the chapter with its seat and a narrated card stays while the line plays', async () => {
  const p = fakePage(), shared = { marker: 0, cues: [] };
  const n = narrator(p, [{ id: 'c1', text: 'hello' }], { page: p, dir: '.', durations: { c1: 1 }, captions: false, seat: 'customer', log: shared });
  await n.marker();
  await chapterCard(p, n, { num: 1, title: 'Ask for help' }, { say: 'c1' });
  assert.deepEqual(shared.chapters.map((c) => [c.title, c.seat]), [['Ask for help', 'customer']]);
  assert.equal(shared.cues[0].id, 'c1');
  assert.ok(p.waited.some((ms) => ms >= 1000), 'waited for the clip');
});

test('a silent card clears the caption; a narrated card with several lines plays them all and keep leaves it up', async () => {
  const p = fakePage();
  await caption(p, 'old caption');
  assert.equal(p.byId['demo-caption'].textContent, 'old caption');
  await card(p, { title: 'Chapter' });
  assert.equal(p.byId['demo-caption'], undefined, 'no caption on a silent card');
  const shared = { marker: 0, cues: [] };
  const n = narrator(p, [{ id: 'a', text: 'x', caption: 'A' }, { id: 'b', text: 'y', caption: 'B' }], { page: p, dir: '.', durations: { a: 1, b: 1 }, seat: 's', log: shared });
  await n.marker();
  await card(p, { title: 'End' }, { n, say: ['a', 'b'], keep: true });
  assert.deepEqual(shared.cues.map((c) => c.id), ['a', 'b']);
  assert.equal(p.byId['demo-caption'].textContent, 'B');
  assert.ok(p.byId['demo-card'], 'the end card stays');
});

test('chip sets and clears', async () => {
  const p = fakePage();
  await chip(p, 'Chapter 2 of 5');
  assert.equal(p.byId['demo-chip'].textContent, 'Chapter 2 of 5');
  await chip(p, '');
  assert.equal(p.byId['demo-chip'], undefined);
});

test('CSP-safe: no innerHTML, style tags or setAttribute("style")', () => {
  const src = readFileSync(new URL('../demo/cards.mjs', import.meta.url), 'utf8');
  assert.doesNotMatch(src, /innerHTML|<style|setAttribute\(\s*['"]style|insertAdjacentHTML/);
});
