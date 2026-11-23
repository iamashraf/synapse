import test from 'node:test';
import assert from 'node:assert/strict';
import { gaps } from '../../scripts/check_demo_gaps.mjs';

test('gaps are per seat: next start minus start minus clip length', () => {
  const log = { cues: [{ id: 'a', start: 0, seat: 'x' }, { id: 'b', start: 3000, seat: 'x' }, { id: 'c', start: 100, seat: 'y' }] };
  assert.deepEqual(gaps(log, { a: 2.5, b: 1, c: 1 }), [{ from: 'a', to: 'b', gap: 0.5 }]);
});
