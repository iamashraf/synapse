// Offline checks of the narration kit's pure helpers: node --test e2e/tests/demo-narrate.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import { parseLines, lineSeconds, remainingMs, parseCueLog, cueSeconds, narrator } from '../demo/narrate.mjs';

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
  assert.deepEqual(caps, ['Cap']);
  assert.ok(waits[0] > 2000 && waits[0] <= 2400);
  await assert.rejects(() => n.say('nope'), /no narration line/);
});
