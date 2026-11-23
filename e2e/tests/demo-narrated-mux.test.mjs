// Offline checks of the narrated mux's pure parts: node --test e2e/tests/demo-narrated-mux.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, writeFileSync, copyFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { spawnSync } from 'node:child_process';
import { layout, mixFilter, mixArgs, checkMarker, run } from '../../scripts/demo_narrated_mux.mjs';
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

test('checkMarker passes within 150 ms and fails loudly beyond it', () => {
  assert.doesNotThrow(() => checkMarker(1000, 1100));
  assert.throws(() => checkMarker(1000, 1200), /differ by 200 ms/);
});

// real ffmpeg run: synthetic video + two clips + call audio -> mp4
const hasFfmpeg = spawnSync('ffmpeg', ['-version']).status === 0;
test('narrated mux end to end with real ffmpeg', { skip: hasFfmpeg ? false : 'ffmpeg is not installed' }, () => {
  const d = mkdtempSync(`${tmpdir()}/nmux-`), ff = (...a) => { const r = spawnSync('ffmpeg', ['-y', '-loglevel', 'error', ...a], { encoding: 'utf8' }); assert.equal(r.status, 0, r.stderr); };
  // 8 s video: 1 s grey, 0.6 s black marker, 6.4 s grey; the mux syncs on the black run and trims it
  ff('-f', 'lavfi', '-i', 'color=c=gray:s=160x120:r=10:d=1', '-f', 'lavfi', '-i', 'color=c=black:s=160x120:r=10:d=0.6', '-f', 'lavfi', '-i', 'color=c=gray:s=160x120:r=10:d=6.4',
    '-filter_complex', '[0][1][2]concat=n=3:v=1[v]', '-map', '[v]', '-c:v', 'libvpx', `${d}/v.webm`);
  ff('-f', 'lavfi', '-i', 'sine=f=440:d=1.5:sample_rate=24000', `${d}/a.wav`);
  ff('-f', 'lavfi', '-i', 'sine=f=880:d=1:sample_rate=24000', `${d}/b.wav`);
  ff('-f', 'lavfi', '-i', 'anoisesrc=d=7:a=0.01', '-c:a', 'libopus', `${d}/call.webm`);
  mkdirSync(`${d}/narration`);
  for (const c of ['a', 'b']) copyFileSync(`${d}/${c}.wav`, `${d}/narration/${c}.wav`);
  writeFileSync(`${d}/narration/durations.json`, JSON.stringify({ a: 1.5, b: 1 }));
  writeFileSync(`${d}/cues.json`, JSON.stringify({ marker: 10000, cues: [{ id: 'a', start: 11000 }, { id: 'b', start: 14000 }] }));
  writeFileSync(`${d}/call.json`, JSON.stringify({ t0: 10050, says: [] }));
  // quiet ffmpeg, but keep blackdetect's stderr
  run([d, `${d}/v.webm`, `${d}/out.mp4`, '--call', `${d}/call.webm`], { exec: (c, a, o) => spawnSync(c, a, o.stdio === 'inherit' ? { ...o, stdio: 'ignore' } : o) });
  const probe = (...a) => spawnSync('ffprobe', ['-v', 'error', ...a, `${d}/out.mp4`], { encoding: 'utf8' }).stdout.trim();
  assert.deepEqual(probe('-show_entries', 'stream=codec_name', '-of', 'csv=p=0').split('\n').sort(), ['h264', 'opus']);
  const dur = Number(probe('-show_entries', 'format=duration', '-of', 'csv=p=0'));
  assert.ok(Math.abs(dur - 6.4) <= 0.5, `duration ${dur} vs video 8 s minus the 1.6 s the mux trims (lead-in plus marker)`);
  // the marker starts at video 1.0 s and the mux trims to its end (1.6 s): clip a (cue 1 s after the marker start) plays at output 0.4..1.9 s; 2.2..2.9 s has only quiet call noise
  const level = (ss, t) => { const r = spawnSync('ffmpeg', ['-hide_banner', '-ss', String(ss), '-t', String(t), '-i', `${d}/out.mp4`, '-af', 'volumedetect', '-f', 'null', '-'], { encoding: 'utf8' }); return Number(/mean_volume: (-?[\d.]+) dB/.exec(r.stderr)[1]); };
  const loud = level(0.6, 1), quiet = level(2.2, 0.7);
  assert.ok(loud > quiet + 10, `narration mean ${loud} dB should be well above the gap ${quiet} dB`);
});
