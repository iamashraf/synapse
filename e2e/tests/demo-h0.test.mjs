// Offline checks of h0 (an edit of the recorded demos): its narration, its EDL and the cut script's pure parts.
// node --test e2e/tests/demo-h0.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { loadLines } from '../demo/narrate.mjs';
import { ID, problems, cuesOf, cutArgs, totalSeconds } from '../../scripts/demo_h0_cut.mjs';

const lines = loadLines(ID);
const edl = JSON.parse(readFileSync(new URL(`../../demos/${ID}/edl.json`, import.meta.url), 'utf8'));
const filled = { ...edl, items: edl.items.map((it, k) => (it.kind === 'clip' && it.start === null ? { ...it, start: 10 * k, end: 10 * k + 8 } : it)) };
const probe = () => 400;

test('h0 narration: lines of 20 words or fewer, short captions, plain words, about 175 words (90 s at the house pace)', () => {
  for (const l of lines) assert.ok(l.text.split(/\s+/).length <= 20, `${l.id}: ${l.text.split(/\s+/).length} words`);
  for (const l of lines) assert.ok(l.caption && l.caption.length <= 60, `${l.id}: a caption of 60 characters or fewer`);
  const text = lines.map((l) => l.text).join(' ');
  assert.doesNotMatch(JSON.stringify(lines), /—|–/, 'no dashes');
  assert.doesNotMatch(text, /\b(he|she|his|her|hers|him|man|woman|sir|madam|guys)\b/i, 'no gendered words');
  assert.doesNotMatch(text, /\b(robust|seamless|powerful|cutting-edge|leverage|smart|fast|easy|simply|basically)\b/i, 'no marketing words');
  const words = text.split(/\s+/).length;
  assert.ok(words >= 160 && words <= 185, `${words} words`);
});

test('h0 EDL: every line used once, every feature group A to H named, only placeholder problems while sources are missing', () => {
  assert.deepEqual(problems(filled, { lines, probe }), []);
  assert.deepEqual(cuesOf(edl).map((c) => c.id).sort(), lines.map((l) => l.id).sort());
  const groups = new Set(edl.items.flatMap((it) => it.features ?? []).map((f) => f[0]));
  assert.deepEqual([...groups].sort(), ['A', 'B', 'C', 'D', 'E', 'F', 'G', 'H']);
  // the committed EDL fails until the sources exist: one PLACEHOLDER per clip still without times, plus the missing MP4s
  const ps = problems(edl, { lines, probe: (s) => (s.startsWith('j7-') ? 318.348 : null) });
  assert.equal(ps.filter((p) => p.includes('PLACEHOLDER')).length, edl.items.filter((it) => it.kind === 'clip' && it.start === null).length);
  assert.ok(ps.some((p) => p.includes('no source MP4') && p.includes('record and accept j1 first')));
  assert.ok(!ps.some((p) => p.includes('j7-build')), 'j7 is recorded and its clip is inside it');
});

test('h0 check: a time past the source, a line longer than its item, a duplicate line, a caption that drifts from narration.json and a wide source caption all fail', () => {
  const one = (items) => ({ lead: 0.3, quiet: 1, items });
  const clip = { kind: 'clip', source: 's', at_line: 'x', start: 5, end: 9, band: 'top', line: 'a' };
  const L = [{ id: 'a', text: 'Hi.' }];
  assert.match(problems(one([{ ...clip, caption: 'Old' }]), { lines: [{ ...L[0], caption: 'New' }], probe })[0], /caption "Old" differs/);
  assert.deepEqual(problems(one([clip]), { lines: L, probe }), []);
  assert.match(problems(one([clip]), { lines: L, probe: () => 8 })[0], /past the source's 8.00 s/);
  assert.match(problems(one([clip]), { lines: L, probe, durations: { a: 3 } })[0], /needs 4.30 s/);
  assert.deepEqual(problems(one([clip]), { lines: L, probe, durations: { a: 2.7 } }), []);
  assert.match(problems(one([clip, clip]), { lines: L, probe })[0], /exactly one item \(used 2 times\)/);
  assert.match(problems(one([{ ...clip, band: 'middle' }]), { lines: L, probe })[0], /band/);
  assert.match(problems(one([clip]), { lines: L, probe, sourceCaptions: () => ['x'.repeat(45)] })[0], /over 44 characters/);
});

test('h0 cut: cards loop a PNG, clips trim their source, each takes a caption overlay, all joined with hard cuts and the narration mix', () => {
  const e = { lead: 0.3, items: [{ kind: 'card', title: 'T', seconds: 4, line: 'a' }, { kind: 'clip', source: 's', start: 2, end: 5.5, band: 'top', line: 'b' }] };
  assert.deepEqual(cuesOf(e), [{ id: 'a', at: 0.3 }, { id: 'b', at: 4.3 }]);
  assert.equal(totalSeconds(e), 7.5);
  const args = cutArgs({ edl: e, caps: ['/f/cap0.png', '/f/cap1.png'], cards: ['/f/card.png'], mix: '/f/mix.wav', out: '/o.mp4', file: (s) => `/src/${s}.mp4` });
  const fc = args[args.indexOf('-filter_complex') + 1];
  assert.match(fc, /\[0:v\]fps=10,trim=duration=4,.*\[c0\];\[c0\]\[1:v\]overlay=0:0\[s0\];\[2:v\]fps=10,trim=start=2:end=5.5,.*\[c1\];\[c1\]\[3:v\]overlay=0:0\[s1\];\[s0\]\[s1\]concat=n=2:v=1:a=0\[v\];\[4:a\]/);
  assert.ok(!args.includes('-ss'), 'no input seek: fps runs before trim on the variable frame rate source');
  assert.equal(args[args.indexOf('-t', args.indexOf('/f/mix.wav')) + 1], '7.500');
  assert.ok(!fc.includes('xfade'), 'hard cuts');
});
