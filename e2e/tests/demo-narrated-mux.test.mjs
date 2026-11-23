// Offline checks of the narrated mux's pure parts: node --test e2e/tests/demo-narrated-mux.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import { layout, mixFilter, mixArgs } from '../../scripts/demo_narrated_mux.mjs';
import { muxArgs } from '../demo/mux.mjs';

const cues = [{ id: 'a', at: 1.5 }, { id: 'b', at: 4 }];
const dur = { a: 2, b: 1 };

test('layout delays each clip to its cue and merges the duck ranges (padded 0.2 s)', () => {
  const { clips, duck } = layout(cues, dur, '/w');
  assert.deepEqual(clips.map((c) => [c.file, c.ms]), [['/w/a.wav', 1500], ['/w/b.wav', 4000]]);
  assert.deepEqual(duck, [[1.3, 3.7], [3.8, 5.2]]);
  assert.throws(() => layout(cues, { a: 1 }, '/w'), /no duration for "b"/);
});

test('mixFilter: adelay per clip, call audio ducked in the ranges, one amix', () => {
  const { clips, duck } = layout(cues, dur, '/w');
  const f = mixFilter(clips, duck, true);
  assert.match(f, /\[0:a\].*volume=0\.5:enable='between\(t,1\.3,3\.7\)'.*\[call\]/);
  assert.match(f, /\[1:a\].*adelay=1500:all=1\[c1\]/);
  assert.match(f, /\[2:a\].*adelay=4000:all=1\[c2\]/);
  assert.match(f, /\[call\]\[c1\]\[c2\]amix=inputs=3:normalize=0/);
  const g = mixFilter(clips, duck, false);
  assert.match(g, /\[0:a\].*adelay=1500/);
  assert.doesNotMatch(g, /volume/);
});

test('mixArgs inputs: call first, then the clips', () => {
  const { clips, duck } = layout(cues, dur, '/w');
  const a = mixArgs({ clips, duck, call: 'c.webm', out: 'o.wav' });
  assert.deepEqual(a.filter((x, i) => a[i - 1] === '-i'), ['c.webm', '/w/a.wav', '/w/b.wav']);
});

test('muxArgs keeps its defaults and takes crf, abr and fps', () => {
  const base = muxArgs({ video: 'v', audio: 'a', out: 'o', offset: 1 });
  assert.ok(base.includes('26') && base.includes('32k') && base.includes('mpdecimate'));
  const n = muxArgs({ video: 'v', audio: 'a', out: 'o', offset: 1, crf: 30, abr: '16k', fps: 10 });
  assert.ok(n.includes('30') && n.includes('16k') && n.includes('fps=10,mpdecimate'));
});
