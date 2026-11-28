// Offline checks of the narration kit's pure helpers: node --test e2e/tests/demo-narrate.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { spawnSync } from 'node:child_process';
import { captionTop } from '../demo/ui.mjs';
import { parseLines, lineSeconds, remainingMs, parseCueLog, cueSeconds, narrator, fixtureRunOk } from '../demo/narrate.mjs';

test('parseLines accepts { id, text } and rejects bad or duplicate ids', () => {
  assert.equal(parseLines('[{"id":"a-1","text":"Hi."}]').length, 1);
  for (const bad of ['[]', '{}', '[{"id":"A","text":"x"}]', '[{"id":"a","text":" "}]', '[{"id":"a","text":"x"},{"id":"a","text":"y"}]']) assert.throws(() => parseLines(bad));
});

test('lineSeconds uses the clip length, else 65 ms per character', () => {
  assert.equal(lineSeconds({ id: 'a', text: 'x'.repeat(100) }, { a: 3.2 }), 3.2);
  assert.equal(lineSeconds({ id: 'a', text: 'x'.repeat(100) }, {}), 6.5);
});

test('remainingMs waits the rest of the clip plus the tail, never below 0', () => {
  assert.equal(remainingMs(3, 1000, 400), 2400);
  assert.equal(remainingMs(1, 5000), 0);
});

test('cueSeconds is relative to the marker; a cue before it is an error', () => {
  const log = parseCueLog('{"marker":1000,"cues":[{"id":"a","start":2500},{"id":"b","start":9000}]}');
  assert.deepEqual(cueSeconds(log), [{ id: 'a', at: 1.5 }, { id: 'b', at: 8 }]);
  assert.throws(() => cueSeconds({ marker: 5000, cues: [{ id: 'a', start: 4000 }] }));
  assert.throws(() => parseCueLog('{"cues":[]}'));
});

test('say logs the cue, shows the caption and waits the clip', async () => {
  const waits = [], caps = [];
  const page = { evaluate: async (_f, a) => { if (a) caps.push(a[0]); return 1000; }, waitForTimeout: async (ms) => waits.push(ms) };
  const n = narrator(page, [{ id: 'a', text: 'x'.repeat(10), caption: 'Cap' }], { dir: '/nowhere', durations: { a: 2 } });
  await assert.rejects(() => n.say('a'), /marker/);
  await n.marker();
  await n.say('a');
  assert.equal(n.log.marker, 1000);
  assert.equal(n.log.cues.length, 1);
  assert.equal(n.log.cues[0].caption, 'Cap', 'the cue logs its caption');
  assert.deepEqual(caps, ['Cap']);
  assert.ok(waits[0] > 2000 && waits[0] <= 2400);
  await assert.rejects(() => n.say('nope'), /no narration line/);
  await n.clearCaption();
  assert.equal(n.log.clears.length, 1, 'a clear is logged');
  assert.deepEqual(caps, ['Cap', ''], 'and the caption is emptied');
});

// the real layout: scripts/demo_narration.sh writes <case dir>/narration/durations.json
const caseDir = (durations) => {
  const dir = mkdtempSync(`${tmpdir()}/narr-`);
  if (durations) { mkdirSync(`${dir}/narration`); writeFileSync(`${dir}/narration/durations.json`, JSON.stringify(durations)); }
  return dir;
};
const fakePage = (waits = [], caps = []) => ({ evaluate: async (_f, a) => { if (a) caps.push(a[0]); return 1000; }, waitForTimeout: async (ms) => waits.push(ms) });
const withEnv = async (fixtures, fn) => {
  const old = process.env.DEMO_FIXTURES;
  if (fixtures) process.env.DEMO_FIXTURES = '1'; else delete process.env.DEMO_FIXTURES;
  try { return await fn(); } finally { if (old === undefined) delete process.env.DEMO_FIXTURES; else process.env.DEMO_FIXTURES = old; }
};

test('durations are read from <case dir>/narration/durations.json (the layout demo_narration.sh writes)', () => withEnv(false, async () => {
  const waits = [];
  const n = narrator(fakePage(waits), [{ id: 'a', text: 'x' }], { dir: caseDir({ a: 7 }) });
  await n.marker(); await n.say('a');
  assert.ok(waits[0] > 7000, `waited ${waits[0]} ms, the clip is 7 s`);
}));

test('live run without durations.json throws; a fixture run falls back to 65 ms per char', async () => {
  await withEnv(false, () => assert.throws(() => narrator(fakePage(), [{ id: 'a', text: 'x' }], { dir: caseDir() }), /durations\.json/));
  await withEnv(false, async () => {
    const n = narrator(fakePage(), [{ id: 'a', text: 'x' }], { dir: caseDir({ b: 1 }) });
    await n.marker();
    await assert.rejects(() => n.say('a'), /no duration for "a"/);
  });
  await withEnv(true, () => assert.doesNotThrow(() => narrator(fakePage(), [{ id: 'a', text: 'x' }], { dir: caseDir() })));
});

test('say waits for a pending line first, so clips never overlap', () => withEnv(true, async () => {
  const order = [];
  let release;
  const page = { evaluate: async () => 1000, waitForTimeout: (ms) => new Promise((r) => { order.push(`wait${ms > 0 ? '' : '0'}`); release = r; }) };
  const n = narrator(page, [{ id: 'a', text: 'x' }, { id: 'b', text: 'y' }], { dir: '/nowhere' });
  await n.marker();
  const first = await n.say('a', { wait: false });
  let secondStarted = false;
  const second = n.say('b').then(() => { secondStarted = true; });
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(n.log.cues.length, 1, 'b must not start while a is still playing');
  release(); await new Promise((r) => setTimeout(r, 20));
  assert.equal(n.log.cues.length, 2);
  release(); await second; await first.done();
  assert.ok(secondStarted && n.log.cues[1].start >= n.log.cues[0].start);
}));

test('a line without a caption clears the previous caption', () => withEnv(true, async () => {
  const caps = [];
  const n = narrator(fakePage([], caps), [{ id: 'a', text: 'x', caption: 'Cap' }, { id: 'b', text: 'y' }], { dir: '/nowhere' });
  await n.marker(); await n.say('a'); await n.say('b');
  assert.deepEqual(caps, ['Cap', '']);
}));

test('fixtureRunOk: only a fixture run against a local dev server skips the live guard', () => {
  assert.equal(fixtureRunOk(true, 'http://127.0.0.1:5174'), true);
  assert.equal(fixtureRunOk(true, 'http://127.0.0.1:8900'), false);
  assert.equal(fixtureRunOk(true, 'http://127.0.0.1'), false);
  assert.equal(fixtureRunOk(true, 'https://console.example.com:5174'), false);
  assert.equal(fixtureRunOk(false, 'http://127.0.0.1:5174'), false);
});

test('demo_narration.sh rejects ids that could escape the folder', () => {
  for (const id of ['../x', 'a/b', '-x', 'A']) {
    const r = spawnSync('sh', [`${import.meta.dirname}/../../scripts/demo_narration.sh`, id], { encoding: 'utf8' });
    assert.equal(r.status, 1, id);
    assert.match(r.stderr, /bad demo id/);
  }
});

test('cursorSpot puts the arrow tip on the padded bottom-right corner, flipping near the viewport edge', async () => {
  const { cursorSpot, spotPad } = await import('../demo/ui.mjs');
  const vp = { width: 1280, height: 720 };
  assert.equal(spotPad({ width: 300, height: 100 }), 8);
  assert.equal(spotPad({ width: 120, height: 100 }), 16); // small target: more padding
  assert.equal(spotPad({ width: 300, height: 30 }), 16);
  assert.deepEqual(cursorSpot({ x: 100, y: 100, width: 300, height: 100 }, vp), { x: 408, y: 208, flipX: false, flipY: false });
  const f = cursorSpot({ x: 1100, y: 650, width: 150, height: 60 }, vp);
  assert.ok(f.flipX && f.flipY && f.x < 1100 && f.y < 650);
});

test('show: ripple only when there is an action; the spotlight fades out before the gap', () => withEnv(true, async () => {
  const evals = [];
  const page = { evaluate: async (f, a) => { evals.push(String(f).includes('animate') ? 'ripple' : 'other'); return 1000; }, waitForTimeout: async () => {}, viewportSize: () => ({ width: 1280, height: 720 }) };
  const target = { scrollIntoViewIfNeeded: async () => {}, boundingBox: async () => ({ x: 10, y: 10, width: 100, height: 30 }) };
  const n = narrator(page, [{ id: 'a', text: 'x' }], { dir: '/nowhere', durations: {} });
  await n.marker();
  await n.point('a', target);
  assert.equal(evals.filter((e) => e === 'ripple').length, 0);
  let acted = 0;
  await n.show('a', target, async () => { acted++; });
  assert.equal(acted, 1);
  assert.equal(evals.filter((e) => e === 'ripple').length, 1);
}));

test('show: actAt delays the action until the name is spoken, and gap sets the quiet after the beat', () => withEnv(true, async () => {
  const waits = [];
  const page = { evaluate: async () => 1000, waitForTimeout: async (ms) => { waits.push(ms); }, viewportSize: () => ({ width: 1280, height: 720 }) };
  const target = { scrollIntoViewIfNeeded: async () => {}, boundingBox: async () => ({ x: 10, y: 10, width: 100, height: 30 }) };
  const n = narrator(page, [{ id: 'a', text: 'x' }], { dir: '/nowhere', durations: { a: 0.1 }, tailMs: 0 });
  await n.marker();
  let when = -1;
  await n.show('a', target, async () => { when = waits.length; }, { actAt: 1500, gap: 0, hold: 0 });
  assert.ok(waits.slice(0, when).some((ms) => ms > 1000 && ms <= 1500), 'waited for actAt before acting');
  assert.equal(waits.at(-1), 0, 'gap 0');
}));

test('captionTop moves the caption to the other edge only when it overlaps the lit cut-out', () => {
  const vp = { width: 1280, height: 720 }, cap = { x: 500, y: 12, width: 280, height: 42 };
  assert.equal(captionTop(cap, { x: 100, y: 300, width: 200, height: 100 }, vp), null);
  assert.equal(captionTop(cap, { x: 600, y: 20, width: 100, height: 50 }, vp), 666);
  assert.equal(captionTop({ ...cap, y: 666 }, { x: 600, y: 650, width: 100, height: 50 }, vp), 12);
  assert.equal(captionTop(cap, { x: 600, y: 0, width: 100, height: 720 }, vp), null, 'both edges overlap: leave it');
});

for (const id of ['j3-person-takes-over', 'j4-supervisor-shift', 'j5-answers-from-documents', 'j6-ai-limits-and-record', 'j7-build-and-publish-a-flow', 'j8-trace-one-call', 'j9-everyday-requests']) {
  test(`${id.split('-')[0]} narration: every line is 20 words or fewer, and every line the spec speaks exists and is used`, async () => {
    const { readFileSync } = await import('node:fs');
    const { loadLines } = await import('../demo/narrate.mjs');
    const lines = loadLines(id);
    // j4 queue-empty: 22 words, 7.2 s, a wait line the recorded take says (inside the kit's "about 8 s"); any other line keeps 20
    const cap = (l) => (id === 'j4-supervisor-shift' && l.id === 'queue-empty' ? 22 : 20);
    for (const l of lines) assert.ok(l.text.split(/\s+/).length <= cap(l), `${l.id}: ${l.text.split(/\s+/).length} words`);
    const spec = readFileSync(new URL(`../demo/${id}.spec.mjs`, import.meta.url), 'utf8');
    // ids reach the narrator directly (n.say/show/point, any narrator name), through a card's `say`, or as an argument of a spec helper that speaks it
    const spoken = new Set([
      ...spec.matchAll(/\bn[a-z0-9]*\.(?:say|show|point)\('([a-z0-9-]+)'/g),
      ...spec.matchAll(/\b(?:go|waitUnder|settle|waitOffer|switchTo|pickLine|ask|endChat)\((?:'[^']*', |[^'(),]+, )*'([a-z0-9-]+)'/g),
      ...spec.matchAll(/say: (?:'([a-z0-9-]+)'|\[([^\]]+)\])/g),
      ...spec.matchAll(/\bverify\(\[([^\]]+)\]/g), // j9: the private-field check's lines, in order
    ].flatMap((m) => (m[2] ?? m[1]).split(',').map((s) => s.trim().replace(/'/g, ''))));
    assert.deepEqual([...spoken].filter((x) => !lines.some((l) => l.id === x)), [], 'spoken ids missing from narration.json');
    assert.deepEqual(lines.map((l) => l.id).filter((x) => !spoken.has(x)), [], 'narration lines the spec never speaks');
  });
}

for (const id of ['j1-lost-card-chat', 'j2-lost-card-call']) {
  test(`${id} narration: lines of 20 words or fewer with a short caption, and every line the spec speaks exists and is used`, async () => {
    const { readFileSync } = await import('node:fs');
    const { loadLines } = await import('../demo/narrate.mjs');
    const lines = loadLines(id);
    for (const l of lines) assert.ok(l.text.split(/\s+/).length <= 20, `${l.id}: ${l.text.split(/\s+/).length} words`);
    for (const l of lines) assert.ok(l.caption && l.caption.length <= 60, `${l.id}: a caption of 60 characters or fewer`);
    assert.doesNotMatch(JSON.stringify(lines), /—|–/, 'no dashes');
    assert.doesNotMatch(lines.map((l) => l.text).join(' '), /\b(he|she|his|her|hers|him|man|woman|sir|madam|guys)\b/i, 'no gendered words');
    const spec = readFileSync(new URL(`../demo/${id}.spec.mjs`, import.meta.url), 'utf8');
    // nc.say / ns.show / call.point ..., typed(nc, 'id', ...), card(..., { say: 'id' | ['a', 'b'] }), and the voice tries list
    const ids = (m) => (m[2] ?? m[1]).split(',').map((s) => s.trim().replace(/'/g, ''));
    const spoken = new Set([
      ...[...spec.matchAll(/\.(?:say|show|point)\('([a-z0-9-]+)'/g)].flatMap(ids),
      ...[...spec.matchAll(/typed\(\w+, '([a-z0-9-]+)'/g)].flatMap(ids),
      ...[...spec.matchAll(/say: (?:'([a-z0-9-]+)'|\[([^\]]+)\])/g)].flatMap(ids),
      ...[...spec.matchAll(/const tries = \[([^\]]+)\]/g)].flatMap(ids),
    ]);
    assert.deepEqual([...spoken].filter((s) => !lines.some((l) => l.id === s)), [], 'spoken ids missing from narration.json');
    assert.deepEqual(lines.map((l) => l.id).filter((s) => !spoken.has(s)), [], 'narration lines the spec never speaks');
  });
}

test('fitPad keeps the cut-out inside the viewport', async () => {
  const { fitPad } = await import('../demo/ui.mjs');
  const vp = { width: 1280, height: 720 };
  assert.equal(fitPad({ x: 100, y: 100, width: 300, height: 100 }, vp, 8), 8);
  assert.equal(fitPad({ x: 1130, y: 100, width: 144, height: 30 }, vp, 16), 4);
  assert.equal(fitPad({ x: 1000, y: 100, width: 280, height: 30 }, vp, 8), 0);
});
