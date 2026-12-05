// node --test e2e/tests/demo-beats.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import { checkBeats } from '../demo/beats.mjs';

const cues = [{ id: 'topic', start: 0, end: 4000, shows: ['me:lost'] }, { id: 'ask', start: 5000, end: 9000, shows: ['bot:customer ID'] }];
const bot = (t, text = 'please type your customer ID') => ({ t, kind: 'bot', text });

test('a narrated beat in its window passes; a me beat may appear during its line', () => {
  assert.deepEqual(checkBeats([{ t: 2600, kind: 'me', text: 'I lost my card' }, bot(4500)], cues), []);
});
test('an unnarrated reply fails', () => {
  assert.match(checkBeats([bot(4500, 'Sure, I will put you through')], cues)[0], /^unnarrated bot/);
});
test('a line that runs ahead of its reply, or lags past the window, fails', () => {
  assert.match(checkBeats([bot(7000)], cues)[0], /out of window .* ask starts -2\.0 s/);
  assert.match(checkBeats([bot(0)], cues)[0], /out of window .* ask starts 5\.0 s/);
});
