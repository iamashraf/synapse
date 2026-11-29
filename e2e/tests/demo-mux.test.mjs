// Offline checks of the demo mux helper (no ffmpeg run, no stack): node --test e2e/tests/demo-mux.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import { parseBlack, parseRange, rangesFromMeta, normalizeRanges, muteFilter, muxArgs, main, holdFilter, parseHold } from '../demo/mux.mjs';

test('parseBlack picks the first 0.5..0.8 s black run, not a long one', () => {
  const err = 'x black_start:0 black_end:3.2 black_duration:3.2\n[blackdetect] black_start:0 black_end:0.32 black_duration:0.32\n[blackdetect] black_start:4.04 black_end:4.64 black_duration:0.6\n';
  assert.deepEqual(parseBlack(err), { start: 4.04, end: 4.64 });
  assert.equal(parseBlack('black_start:0 black_end:3.2 black_duration:3.2'), null);
});

test('parseRange accepts A-B and rejects the rest', () => {
  assert.deepEqual(parseRange('12.5-20'), [12.5, 20]);
  for (const bad of ['5-5', '9-2', 'a-b', '3']) assert.throws(() => parseRange(bad));
});

test('rangesFromMeta turns epoch ms into seconds from t0 for one tag', () => {
  const meta = { t0: 1000, says: [{ tag: 'id', start: 11000, end: 14500 }, { tag: '', start: 20000, end: 21000 }] };
  assert.deepEqual(rangesFromMeta(meta, 'id'), [[10, 13.5]]);
});

test('normalizeRanges pads, clamps at 0, and merges overlaps', () => {
  assert.deepEqual(normalizeRanges([[0.1, 1]], 0.3), [[0, 1.3]]);
  assert.deepEqual(normalizeRanges([[10, 12], [12.4, 14]], 0.3), [[9.7, 14.3]]);
  assert.deepEqual(normalizeRanges([[30, 31], [10, 11]], 0), [[10, 11], [30, 31]]);
});

test('muteFilter shifts ranges by the itsoffset', () => {
  assert.equal(muteFilter([[10, 13.5]], 2), "volume=0:enable='between(t,12,15.5)'");
  assert.equal(muteFilter([[1, 2], [5, 6]]), "volume=0:enable='between(t,1,2)',volume=0:enable='between(t,5,6)'");
});

test('muxArgs: offset input order, trim as output option, mute only when asked, aac fallback', () => {
  const a = muxArgs({ video: 'v.webm', audio: 'a.webm', out: 'o.mp4', offset: 1.5, trim: 1.8, mutes: [[10, 12]] });
  assert.deepEqual(a.slice(0, 8), ['-y', '-hide_banner', '-i', 'v.webm', '-itsoffset', '1.5', '-i', 'a.webm']);
  assert.ok(a.join(' ').includes("-af volume=0:enable='between(t,11.5,13.5)'"));
  assert.ok(a.join(' ').includes('-ss 1.8 -c:v libx264'));
  assert.ok(a.join(' ').includes('-c:a libopus -b:a 64k -application audio -ar 48000 -ac 1'), 'the lock encode');
  assert.ok(!muxArgs({ video: 'v', audio: 'a', out: 'o', offset: 0 }).includes('-af'));
  assert.ok(muxArgs({ video: 'v', audio: 'a', out: 'o', offset: 0, aac: true }).join(' ').includes('-c:a aac -b:a 128k -ar 48000 -ac 1'), 'the lock AAC fallback');
});

test('holds: the frame at each hold point is cloned for its length, the segments are joined, then mpdecimate', () => {
  const f = holdFilter([[2, 1.3], [5, 0.5]], 1.5, 10);
  assert.equal(f, '[0:v]fps=10,split=3[s0][s1][s2];[s0]trim=end=3.5,setpts=PTS-STARTPTS,tpad=stop_mode=clone:stop_duration=1.3[p0];'
    + '[s1]trim=start=3.5:end=6.5,setpts=PTS-STARTPTS,tpad=stop_mode=clone:stop_duration=0.5[p1];[s2]trim=start=6.5,setpts=PTS-STARTPTS[p2];[p0][p1][p2]concat=n=3:v=1:a=0,mpdecimate[v]');
  const a = muxArgs({ video: 'v', audio: 'a', out: 'o', offset: 1.5, fps: 10, holds: [[2, 1.3]] }).join(' ');
  assert.match(a, /-filter_complex \S+ -map \[v\] -map 1:a/);
  assert.doesNotMatch(a, / -vf /);
  assert.throws(() => holdFilter([[1, 1]], 0, 0), /needs --fps/);
  assert.deepEqual(parseHold('2.5:1.3'), [2.5, 1.3]);
  assert.throws(() => parseHold('2.5'), /bad hold/);
});

test('main finds the marker with a fake ffmpeg and builds the mute from --mute and --pad', () => {
  const run = () => ({ stderr: '[blackdetect] black_start:2 black_end:2.6 black_duration:0.6', status: 0 });
  const a = main(['v.webm', 'a.webm', 'o.mp4', '--mute', '5-6', '--pad', '0', '--dry-run'], { run });
  assert.deepEqual(a.slice(4, 6), ['-itsoffset', '2']);
  assert.ok(a.join(' ').includes("between(t,7,8)") && a.join(' ').includes('-ss 2.6'));
  assert.throws(() => main(['v', 'a', 'o', '--dry-run'], { run: () => ({ stderr: '' }) }), /no sync marker/);
  assert.equal(main(['v', 'a', 'o', '--offset', '0', '--dry-run'], { run }).includes('-ss'), false);
});
