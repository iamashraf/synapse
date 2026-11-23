import test from 'node:test';
import assert from 'node:assert/strict';
import { gaps, coldIds, silences } from '../../scripts/check_demo_gaps.mjs';

test('gaps are per seat: next start minus start minus clip length', () => {
  const log = { cues: [{ id: 'a', start: 0, seat: 'x' }, { id: 'b', start: 3000, seat: 'x' }, { id: 'c', start: 100, seat: 'y' }] };
  assert.deepEqual(gaps(log, { a: 2.5, b: 1, c: 1 }), [{ from: 'a', to: 'b', gap: 0.5 }]);
});

test('coldIds: cues before the seat\'s first chapter; silences skip the 2 s chapter card', () => {
  const log = { cues: [{ id: 'a', start: 0, seat: 'x' }, { id: 'b', start: 3000, seat: 'x' }, { id: 'c', start: 12000, seat: 'x' }], chapters: [{ title: 'One', start: 5000, seat: 'x' }] };
  assert.deepEqual([...coldIds(log)], ['a', 'b']);
  const s = silences(log, { a: 1, b: 1, c: 1 });
  assert.deepEqual(s.map((x) => +x.free.toFixed(1)), [2, 6]); // b ends at 4 s, c starts at 12 s: 8 s minus the 2 s card
});
