// Offline checks of the narrated mux's pure parts: node --test e2e/tests/demo-narrated-mux.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, writeFileSync, copyFileSync, readFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { spawnSync } from 'node:child_process';
import { layout, mixFilter, mixArgs, checkMarker, run, joinArgs, chapterTimes, chapterText, seatWindow } from '../../scripts/demo_narrated_mux.mjs';
import { cueSeconds, seatsOf, parseCueLog } from '../demo/narrate.mjs';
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

test('mixFilter mutes the call audio (not the narrator) before ducking it', () => {
  const { clips, duck } = layout(cues, dur, '/w');
  const f = mixFilter(clips, duck, true, [[10, 12.5]]);
  assert.match(f, /\[0:a\][^;]*volume=0:enable='between\(t,10,12\.5\)'[^;]*volume=0\.5[^;]*\[call\]/);
  assert.doesNotMatch(f.split(';').slice(1).join(';'), /volume=0:/);
  assert.match(mixArgs({ clips, duck, call: 'c.webm', out: 'o.wav', mutes: [[1, 2]] }).join(' '), /volume=0:enable='between\(t,1,2\)'/);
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

const two = { marker: 10000, markers: { customer: 10000, supervisor: 50000 },
  cues: [{ id: 'a', start: 11000, seat: 'customer' }, { id: 'b', start: 52000, seat: 'supervisor' }],
  chapters: [{ title: 'Ask', start: 11000, seat: 'customer' }, { title: 'Check', start: 52000, seat: 'supervisor' }] };

test('two-seat cue log: cues and markers per seat, seats in story order, single log unchanged', () => {
  assert.deepEqual(seatsOf(two), ['customer', 'supervisor']);
  assert.deepEqual(cueSeconds(two, 'supervisor'), [{ id: 'b', at: 2 }]);
  assert.deepEqual(cueSeconds(two, 'customer'), [{ id: 'a', at: 1 }]);
  assert.throws(() => cueSeconds(two, 'nobody'), /no marker for seat/);
  assert.deepEqual(cueSeconds({ marker: 1000, cues: [{ id: 'x', start: 2000 }] }), [{ id: 'x', at: 1 }]);
  assert.throws(() => parseCueLog('{"marker":1,"markers":{"a":"x"},"cues":[]}'), /markers/);
});

test('joinArgs cross-fades the seats; chapter times follow the joined timeline', () => {
  const a = joinArgs({ parts: ['c.mp4', 's.mp4'], durs: [30, 20], fade: 0.5, out: 'o.mp4' }).join(' ');
  assert.match(a, /xfade=transition=fade:duration=0.5:offset=29.5/);
  assert.match(a, /acrossfade=d=0.5/);
  assert.doesNotMatch(a, /tpad/);
  const held = joinArgs({ parts: ['c.mp4', 's.mp4'], durs: [30, 20], vdurs: [28.5, 20], fade: 0.5, out: 'o.mp4' }).join(' '); // a video 1.5 s shorter than its audio is held on its last frame
  assert.match(held, /\[0:v\]fps=10,format=yuv420p,setpts=PTS-STARTPTS,tpad=stop_mode=clone:stop_duration=1.7\[v0\]/);
  assert.doesNotMatch(held, /\[1:v\][^;]*tpad/);
  const t = chapterTimes(two, [30, 20], 0.5);
  assert.deepEqual(t.map((c) => [c.title, +c.at.toFixed(2)]), [['Ask', 0.4], ['Check', 30.9]]); // 1 s - 0.6 marker; 29.5 + 2 - 0.6
  assert.equal(chapterText([{ title: 'A', at: 65.2 }]), '1:05 A\n');
});

test('three seats (j5): seats in marker order, two cross-fades, chapter times on the joined timeline', () => {
  const three = { marker: 10000, markers: { admin: 10000, customer: 50000, supervisor: 90000 }, cues: [],
    chapters: [{ title: 'Upload', start: 11000, seat: 'admin' }, { title: 'Ask', start: 52000, seat: 'customer' }, { title: 'Check', start: 92000, seat: 'supervisor' }] };
  assert.deepEqual(seatsOf(three), ['admin', 'customer', 'supervisor']);
  const a = joinArgs({ parts: ['a.mp4', 'c.mp4', 's.mp4'], durs: [30, 20, 10], fade: 0.5, out: 'o.mp4' }).join(' ');
  assert.match(a, /\[v0\]\[v1\]xfade=transition=fade:duration=0.5:offset=29.5\[x1\]/);
  assert.match(a, /\[x1\]\[v2\]xfade=transition=fade:duration=0.5:offset=49\[x2\]/);
  assert.match(a, /-map \[x2\] -map \[y2\]/);
  assert.deepEqual(chapterTimes(three, [30, 20, 10], 0.5).map((c) => +c.at.toFixed(2)), [0.4, 30.9, 50.4]);
});

test('seatWindow: a non-final seat ends at its last line (+ tail + fade), the final seat runs to its video end, --cut cues override', () => {
  const durs = { a: 1, b: 2 };
  // customer cue a at part time 11 - 10 - 0.6 = 0.4 s; ends 0.4 + 1 + 0.4 tail + 0.5 fade
  assert.deepEqual(seatWindow(two, 'customer', durs, { fade: 0.5 }), { start: 0, end: 2.3 });
  assert.deepEqual(seatWindow(two, 'supervisor', durs, { last: true, fade: 0.5 }), { start: 0, end: undefined });
  // cut by cue id, any seat's cue: from b (supervisor's cue, 52 - 10 - 0.6 = 41.4 s on the customer clock) minus the fade; to a
  assert.deepEqual(seatWindow(two, 'customer', durs, { to: 'a', fade: 0.5 }), { start: 0, end: 0.4 });
  assert.deepEqual(seatWindow(two, 'supervisor', durs, { from: 'b', last: true, fade: 0.5 }), { start: 0.9, end: undefined });
  assert.throws(() => seatWindow(two, 'customer', durs, { from: 'nope' }), /no cue "nope"/);
  assert.throws(() => seatWindow(two, 'customer', durs, { from: 'b', to: 'a' }), /ends before it starts/);
});

test('joinArgs trims a cut part (video and audio) and the offsets follow the cut lengths; chapter times shift by the cut start', () => {
  const a = joinArgs({ parts: ['c.mp4', 's.mp4'], durs: [10, 20], starts: [2, undefined], fade: 0.5, out: 'o.mp4' }).join(' ');
  assert.match(a, /\[0:v\]fps=10,format=yuv420p,trim=start=2:end=12,setpts=PTS-STARTPTS\[v0\]/);
  assert.match(a, /\[0:a\][^;]*atrim=start=2:end=12,asetpts=PTS-STARTPTS,apad=whole_dur=10\[a0\]/);
  assert.match(a, /\[1:v\]fps=10,format=yuv420p,setpts=PTS-STARTPTS\[v1\]/);
  assert.match(a, /offset=9.5/);
  const held = joinArgs({ parts: ['c.mp4', 's.mp4'], durs: [10, 20], vdurs: [11, 20], starts: [2], fade: 0.5, out: 'o.mp4' }).join(' ');
  assert.match(held, /\[0:v\][^;]*tpad=stop_mode=clone:stop_duration=1.2\[v0\]/); // 9 s of video from 2 s, the part is 10 s
  assert.deepEqual(chapterTimes(two, [30, 20], 0.5, [0, 1]).map((c) => +c.at.toFixed(2)), [0.4, 29.9]); // 29.5 + 2 - 0.6 - 1
});

test('--cut parses FROM..TO cue ids per seat; the dry-run join trims the cut seat', () => {
  const d = mkdtempSync(`${tmpdir()}/nmux4-`);
  mkdirSync(`${d}/narration`);
  writeFileSync(`${d}/narration/durations.json`, JSON.stringify({ a: 1, b: 1 }));
  writeFileSync(`${d}/cues.json`, JSON.stringify(two));
  const logged = [], orig = console.log;
  console.log = (x) => logged.push(x);
  try { run([d, `${d}/o.mp4`, '--seat', 'customer=c.webm', '--seat', 'supervisor=s.webm', '--cut', 'supervisor=b..', '--dry-run']); } finally { console.log = orig; }
  const join = logged.filter((l) => l.startsWith('ffmpeg')).at(-1);
  assert.match(join, /\[0:v\][^;]*trim=start=0:end=2.3,/); // the non-final seat ends after its last line
  assert.match(join, /\[1:v\][^;]*trim=start=0.9:/);
  assert.throws(() => run([d, `${d}/o.mp4`, '--seat', 'customer=c.webm', '--seat', 'supervisor=s.webm', '--cut', 'nobody=a..', '--dry-run']), /--cut names seat "nobody"/);
  assert.throws(() => run([d, `${d}/o.mp4`, '--seat', 'customer=c.webm', '--seat', 'supervisor=s.webm', '--cut', 'customer=a', '--dry-run']), /--cut wants/);
});

test('two-seat dry run muxes each seat with its own cues, then joins', () => {
  const d = mkdtempSync(`${tmpdir()}/nmux2-`);
  mkdirSync(`${d}/narration`);
  writeFileSync(`${d}/narration/durations.json`, JSON.stringify({ a: 1, b: 1 }));
  writeFileSync(`${d}/cues.json`, JSON.stringify(two));
  const logged = [], orig = console.log;
  console.log = (x) => logged.push(x);
  try { run([d, `${d}/o.mp4`, '--seat', 'supervisor=s.webm', '--seat', 'customer=c.webm', '--dry-run']); } finally { console.log = orig; }
  const lines = logged.filter((l) => l.startsWith('ffmpeg'));
  assert.match(lines[0], /\/a\.wav.*adelay=1000/); // customer first, whatever the --seat order
  assert.match(lines[2], /\/b\.wav.*adelay=2000/);
  assert.match(lines.at(-1), /xfade/);
  assert.throws(() => run([d, `${d}/o.mp4`, '--seat', 'customer=c.webm']), /every seat/);
});

test('two-seat mux end to end with real ffmpeg', { skip: hasFfmpeg ? false : 'ffmpeg is not installed' }, () => {
  const d = mkdtempSync(`${tmpdir()}/nmux3-`), ff = (...a) => { const r = spawnSync('ffmpeg', ['-y', '-loglevel', 'error', ...a], { encoding: 'utf8' }); assert.equal(r.status, 0, r.stderr); };
  const video = (name) => ff('-f', 'lavfi', '-i', 'color=c=gray:s=160x120:r=10:d=1', '-f', 'lavfi', '-i', 'color=c=black:s=160x120:r=10:d=0.6', '-f', 'lavfi', '-i', `testsrc=s=160x120:r=10:d=4.4`,
    '-filter_complex', '[0][1][2]concat=n=3:v=1[v]', '-map', '[v]', '-c:v', 'libvpx', `${d}/${name}.webm`); // 6 s: 1.6 trimmed -> 4.4 s each
  video('c'); video('s'); // testsrc moves, so mpdecimate keeps the frames
  ff('-f', 'lavfi', '-i', 'sine=f=440:d=1:sample_rate=24000', `${d}/a.wav`);
  mkdirSync(`${d}/narration`);
  for (const c of ['a', 'b']) writeFileSync(`${d}/narration/${c}.wav`, readFileSync(`${d}/a.wav`));
  writeFileSync(`${d}/narration/durations.json`, JSON.stringify({ a: 1, b: 1 }));
  writeFileSync(`${d}/cues.json`, JSON.stringify({ marker: 1000, markers: { customer: 1000, supervisor: 90000 },
    cues: [{ id: 'a', start: 2000, seat: 'customer' }, { id: 'b', start: 91000, seat: 'supervisor' }], chapters: [{ title: 'Check', start: 90500, seat: 'supervisor' }] }));
  run([d, `${d}/out.mp4`, '--seat', `customer=${d}/c.webm`, '--seat', `supervisor=${d}/s.webm`, '--fade', '0.5'], { exec: (c, a, o) => spawnSync(c, a, o?.stdio === 'inherit' ? { ...o, stdio: 'ignore' } : o) });
  const dur = Number(spawnSync('ffprobe', ['-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', `${d}/out.mp4`], { encoding: 'utf8' }).stdout);
  // the customer seat ends after its last line: 0.4 + 1 + 0.4 tail + 0.5 fade = 2.3 s of its 4.4 s
  assert.ok(Math.abs(dur - (2.3 + 4.4 - 0.5)) <= 0.6, `duration ${dur}`);
  assert.match(readFileSync(`${d}/chapters.txt`, 'utf8'), /^0:01 Check$/m); // 1.8 + 0.5 - 0.6 = 1.7 s
});
