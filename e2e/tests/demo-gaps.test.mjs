import test from 'node:test';
import assert from 'node:assert/strict';
import { gaps, coldIds, silences, captionSpans } from '../../scripts/check_demo_gaps.mjs';

test('gaps are per seat: next start minus start minus clip length', () => {
  const log = { cues: [{ id: 'a', start: 0, seat: 'x' }, { id: 'b', start: 3000, seat: 'x' }, { id: 'c', start: 100, seat: 'y' }] };
  assert.deepEqual(gaps(log, { a: 2.5, b: 1, c: 1 }), [{ from: 'a', to: 'b', gap: 0.5 }]);
});

test('coldIds: cues before the seat\'s first chapter; silences count every second, a chapter shows no card', () => {
  const log = { cues: [{ id: 'a', start: 0, seat: 'x' }, { id: 'b', start: 3000, seat: 'x' }, { id: 'c', start: 12000, seat: 'x' }], chapters: [{ title: 'One', start: 5000, seat: 'x' }] };
  assert.deepEqual([...coldIds(log)], ['a', 'b']);
  const s = silences(log, { a: 1, b: 1, c: 1 });
  assert.deepEqual(s.map((x) => +x.free.toFixed(1)), [2, 8]); // b ends at 4 s, c starts at 12 s: 8 s, no card discounted
});

test('captionSpans: a caption lasts until the next cue or chapter start of its seat; cues without one are skipped', () => {
  const log = { cues: [{ id: 'a', start: 0, seat: 'x', caption: 'A' }, { id: 'b', start: 12000, seat: 'x', caption: 'B' }, { id: 'c', start: 30000, seat: 'x' }, { id: 'd', start: 1000, seat: 'y', caption: 'D' }],
    chapters: [{ title: 'Two', start: 20000, seat: 'x' }] };
  assert.deepEqual(captionSpans(log), [{ id: 'a', caption: 'A', on: 12 }, { id: 'b', caption: 'B', on: 8 }]);
});

test('captionSpans: a logged clear ends the caption early', () => {
  const log = { cues: [{ id: 'a', start: 0, seat: 'x', caption: 'A' }, { id: 'b', start: 15000, seat: 'x' }], clears: [{ start: 4000, seat: 'x' }, { start: 2000, seat: 'y' }] };
  assert.deepEqual(captionSpans(log), [{ id: 'a', caption: 'A', on: 4 }]);
});
