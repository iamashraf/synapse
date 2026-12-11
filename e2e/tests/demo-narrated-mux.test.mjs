// Offline checks of the narrated mux's pure parts: node --test e2e/tests/demo-narrated-mux.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, writeFileSync, copyFileSync, readFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { spawnSync } from 'node:child_process';
import { layout, mixFilter, mixArgs, checkMarker, run, joinArgs, chapterTimes, chapterText, seatWindow, shiftBy, checkFirstCue, gainTo, parseEbur128, finalFilter, fitPeak, parseSpeech, readDurations, joinAudioArgs, GAP_S, choppy, checkCallAudio } from '../../scripts/demo_narrated_mux.mjs';
import { lockSha, LOCK_KEY, loadLock } from '../demo/narration-lock.mjs';
import { cueSeconds, seatsOf, parseCueLog } from '../demo/narrate.mjs';
import { muxArgs } from '../demo/mux.mjs';

const stamp = (o) => JSON.stringify({ ...o, [LOCK_KEY]: lockSha() }); // durations.json as demo_narration.sh writes it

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
  assert.match(f, /\[0:a\].*volume=-12dB:enable='between\(t,1\.3,3\.7\)'.*\[call\]/);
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
  assert.match(f, /\[0:a\][^;]*volume=0:enable='between\(t,10,12\.5\)'[^;]*volume=-12dB[^;]*\[call\]/);
  assert.doesNotMatch(f.split(';').slice(1).join(';'), /volume=0:/);
  assert.match(mixArgs({ clips, duck, call: 'c.webm', out: 'o.wav', mutes: [[1, 2]] }).join(' '), /volume=0:enable='between\(t,1,2\)'/);
});

test('mixArgs inputs: call first, then the clips', () => {
  const { clips, duck } = layout(cues, dur, '/w');
  const a = mixArgs({ clips, duck, call: 'c.webm', out: 'o.wav' });
  assert.deepEqual(a.filter((x, i) => a[i - 1] === '-i'), ['c.webm', '/w/a.wav', '/w/b.wav']);
});

test('muxArgs keeps its defaults, takes crf and fps, and encodes the audio as the lock says', () => {
  const base = muxArgs({ video: 'v', audio: 'a', out: 'o', offset: 1 });
  assert.ok(base.includes('26') && base.includes('mpdecimate'));
  assert.match(base.join(' '), /-c:a libopus -b:a 64k -application audio -ar 48000 -ac 1/);
  const n = muxArgs({ video: 'v', audio: 'a', out: 'o', offset: 1, crf: 30, fps: 10 });
  assert.ok(n.includes('30') && n.includes('fps=10,mpdecimate'));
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
  ff('-f', 'lavfi', '-i', 'anoisesrc=d=7:a=0.001', '-c:a', 'libopus', `${d}/call.webm`); // a quiet line: the speech finder must not take it for speech
  mkdirSync(`${d}/narration`);
  for (const c of ['a', 'b']) copyFileSync(`${d}/${c}.wav`, `${d}/narration/${c}.wav`);
  writeFileSync(`${d}/narration/durations.json`, stamp({ a: 1.5, b: 1 }));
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

test('choppy: short bursts between holes are a stretch, words and pauses are not', () => {
  const pattern = (on, off, times) => Array.from({ length: times }, () => [...Array(on).fill(9000), ...Array(off).fill(0)]).flat();
  assert.deepEqual(choppy([...Array(50).fill(0), ...pattern(6, 24, 11), ...Array(50).fill(0)]), [[0.5, 3.5, 11]]); // 60 ms bursts, 240 ms holes
  assert.deepEqual(choppy(pattern(40, 10, 20)), []); // 400 ms words, 100 ms pauses
  assert.deepEqual(choppy([...Array(20).fill(0), ...pattern(6, 24, 2), ...Array(20).fill(0)]), []); // two bursts: under the 3 needed
  assert.deepEqual(choppy(pattern(6, 24, 11).map((v) => v && 2000)), []); // too quiet to be the agent's speech at the lock's level
});

test('checkCallAudio refuses a choppy call track and passes steady speech', { skip: hasFfmpeg ? false : 'ffmpeg is not installed' }, () => {
  const d = mkdtempSync(`${tmpdir()}/chop-`), ff = (out, gate) => assert.equal(spawnSync('ffmpeg', ['-y', '-loglevel', 'error', '-f', 'lavfi', '-i', 'sine=f=300:d=6',
    '-af', `volume=0:enable='${gate}'`, '-c:a', 'libopus', `${d}/${out}`]).status, 0);
  ff('chop.webm', 'gt(mod(t,0.3),0.06)'); // 60 ms of voice every 300 ms
  ff('ok.webm', 'gt(mod(t,0.5),0.4)'); // 400 ms of voice, 100 ms pause
  assert.throws(() => checkCallAudio(spawnSync, `${d}/chop.webm`, 'aresample=48000'), /is choppy at .*Record the take again/);
  checkCallAudio(spawnSync, `${d}/ok.webm`, 'aresample=48000');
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

test('joinArgs: every part is held on its last frame, then cut to exactly its audio length, whatever the stream duration says', () => {
  const a = joinArgs({ parts: ['v.mp4', 'p.mp4'], durs: [103.5, 20], starts: [0, undefined], fade: 0.5, out: 'o.mp4' }).join(' ');
  assert.match(a, /\[0:v\]fps=10:start_time=0,format=yuv420p,trim=start=0:end=103.5,setpts=PTS-STARTPTS,tpad=stop_mode=clone:stop_duration=103.5,trim=end=103.5,setpts=PTS-STARTPTS\[v0\]/); // a first frame at 1.2 s is filled back to 0; frames shorter than the audio are held, longer ones cut
  assert.match(a, /-fps_mode cfr -r 10/); // a decimated stretch must not lose frames
});

test('joinArgs cross-fades the seats; chapter times follow the joined timeline', () => {
  const a = joinArgs({ parts: ['c.mp4', 's.mp4'], durs: [30, 20], fade: 0.5, out: 'o.mp4' }).join(' ');
  assert.match(a, /xfade=transition=fade:duration=0.5:offset=29.5/);
  assert.match(a, /acrossfade=d=0.5/);
  assert.match(a, /\[1:v\]fps=10:start_time=0,format=yuv420p,setpts=PTS-STARTPTS,tpad=stop_mode=clone:stop_duration=20,trim=end=20,setpts=PTS-STARTPTS\[v1\]/);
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
  assert.match(a, /-map \[x2\] -map \[aout\]/);
  assert.match(a, /\[y2\]volume=0dB,aresample=192000,alimiter=limit=0\.7943:level=disabled/); // the final gain and the -2 dBTP limiter (headroom for the Opus encode: <= -1.5 dBTP after it)
  assert.deepEqual(chapterTimes(three, [30, 20, 10], 0.5).map((c) => +c.at.toFixed(2)), [0.4, 30.9, 50.4]);
});

test('seatWindow: a non-final seat ends at its last line (+ tail + fade), the final seat runs to its video end, --cut cues override', () => {
  const durs = { a: 1, b: 2 };
  // customer cue a at part time 11 - 10 - 0.6 = 0.4 s; ends 0.4 + 1 + 0.4 tail + 0.5 fade
  assert.deepEqual(seatWindow(two, 'customer', durs, { fade: 0.5 }), { start: 0, end: 2.3 });
  assert.deepEqual(seatWindow(two, 'supervisor', durs, { last: true, fade: 0.5 }), { start: 0, end: undefined });
  // cut by cue id, any seat's cue: from b (supervisor's cue, 52 - 10 - 0.6 = 41.4 s on the customer clock) minus the fade; to a
  assert.deepEqual(seatWindow(two, 'customer', durs, { to: 'a', fade: 0.5 }), { start: 0, end: 0.4 });
  assert.deepEqual(seatWindow(two, 'supervisor', durs, { from: 'b', last: true, fade: 0.5 }), { start: 0.8, end: undefined }); // fade + 0.1 before the cue
  assert.throws(() => seatWindow(two, 'customer', durs, { from: 'nope' }), /no cue "nope"/);
  assert.throws(() => seatWindow(two, 'customer', durs, { from: 'b', to: 'a' }), /ends before it starts/);
});

test('joinArgs trims a cut part (video and audio) and the offsets follow the cut lengths; chapter times shift by the cut start', () => {
  const a = joinArgs({ parts: ['c.mp4', 's.mp4'], durs: [10, 20], starts: [2, undefined], fade: 0.5, out: 'o.mp4' }).join(' ');
  assert.match(a, /\[0:v\]fps=10:start_time=0,format=yuv420p,trim=start=2:end=12,setpts=PTS-STARTPTS,tpad=stop_mode=clone:stop_duration=10,trim=end=10,setpts=PTS-STARTPTS\[v0\]/);
  assert.match(a, /\[0:a\][^;]*atrim=start=2:end=12,asetpts=PTS-STARTPTS,apad=whole_dur=10\[a0\]/);
  assert.match(a, /\[1:v\]fps=10:start_time=0,format=yuv420p,setpts=PTS-STARTPTS,tpad=stop_mode=clone:stop_duration=20,trim=end=20,setpts=PTS-STARTPTS\[v1\]/);
  assert.match(a, /offset=9.5/);
  assert.deepEqual(chapterTimes(two, [30, 20], 0.5, [0, 1]).map((c) => +c.at.toFixed(2)), [0.4, 29.9]); // 29.5 + 2 - 0.6 - 1
});

test('--cut parses FROM..TO cue ids per seat; the dry-run join trims the cut seat', () => {
  const d = mkdtempSync(`${tmpdir()}/nmux4-`);
  mkdirSync(`${d}/narration`);
  writeFileSync(`${d}/narration/durations.json`, stamp({ a: 1, b: 1 }));
  writeFileSync(`${d}/cues.json`, JSON.stringify(two));
  const logged = [], orig = console.log;
  console.log = (x) => logged.push(x);
  try { run([d, `${d}/o.mp4`, '--seat', 'customer=c.webm', '--seat', 'supervisor=s.webm', '--cut', 'supervisor=b..', '--dry-run']); } finally { console.log = orig; }
  const join = logged.filter((l) => l.startsWith('ffmpeg')).at(-1);
  assert.match(join, /\[0:v\][^;]*trim=start=0:end=2.3,/); // the non-final seat ends after its last line
  assert.match(join, /\[1:v\][^;]*trim=start=0.8:/);
  assert.throws(() => run([d, `${d}/o.mp4`, '--seat', 'customer=c.webm', '--seat', 'supervisor=s.webm', '--cut', 'nobody=a..', '--dry-run']), /--cut names seat "nobody"/);
  assert.throws(() => run([d, `${d}/o.mp4`, '--seat', 'customer=c.webm', '--seat', 'supervisor=s.webm', '--cut', 'customer=a', '--dry-run']), /--cut wants/);
});

test('two-seat dry run muxes each seat with its own cues, then joins', () => {
  const d = mkdtempSync(`${tmpdir()}/nmux2-`);
  mkdirSync(`${d}/narration`);
  writeFileSync(`${d}/narration/durations.json`, stamp({ a: 1, b: 1 }));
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
  writeFileSync(`${d}/narration/durations.json`, stamp({ a: 1, b: 1 }));
  writeFileSync(`${d}/cues.json`, JSON.stringify({ marker: 1000, markers: { customer: 1000, supervisor: 90000 },
    cues: [{ id: 'a', start: 2000, seat: 'customer' }, { id: 'b', start: 91300, seat: 'supervisor' }], chapters: [{ title: 'Check', start: 90500, seat: 'supervisor' }] }));
  run([d, `${d}/out.mp4`, '--seat', `customer=${d}/c.webm`, '--seat', `supervisor=${d}/s.webm`, '--fade', '0.5'], { exec: (c, a, o) => spawnSync(c, a, o?.stdio === 'inherit' ? { ...o, stdio: 'ignore' } : o) });
  const dur = Number(spawnSync('ffprobe', ['-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', `${d}/out.mp4`], { encoding: 'utf8' }).stdout);
  // the customer seat ends after its last line: 0.4 + 1 + 0.4 tail + 0.5 fade = 2.3 s of its 4.4 s
  assert.ok(Math.abs(dur - (2.3 + 4.4 - 0.5)) <= 0.6, `duration ${dur}`);
  assert.match(readFileSync(`${d}/chapters.txt`, 'utf8'), /^0:01 Check$/m); // 1.8 + 0.5 - 0.6 = 1.7 s
});

// the scheduler's promises on the output clock: lines GAP_S apart, none over call speech (moved by the inserts), none before its cue's picture
function assertSchedule(cues, durations, speech) {
  const p = layout(cues, durations, '/w', { speech });
  const callOut = ([a, b]) => { const sh = p.inserts.reduce((s, [t, d]) => s + (t <= a ? d : 0), 0); return [a + sh, b + sh]; };
  p.clips.forEach((c, i) => {
    const cue = cues.find((x) => x.id === c.id);
    assert.ok(c.at >= shiftBy(p.holds, cue.at) - 1e-9, `${c.id} starts before its cue's frame`);
    if (i) assert.ok(c.at - p.clips[i - 1].end >= GAP_S - 1e-9, `${c.id} starts ${c.at - p.clips[i - 1].end} s after the previous line`);
    for (const s of speech.map(callOut)) assert.ok(s[1] + GAP_S <= c.at + 1e-9 || s[0] >= c.end - 1e-9, `${c.id} [${c.at}, ${c.end}] is over call speech [${s}]`);
  });
  for (const [, d] of p.holds) assert.ok(Math.abs(d * 10 - Math.round(d * 10)) < 1e-9, `hold ${d} is not whole frames`);
  return p;
}

test('scheduler: narrator over narrator (a line cued before the previous one ends) waits 250 ms, the picture holds at its cue', () => {
  const p = assertSchedule([{ id: 'a', at: 1 }, { id: 'b', at: 2 }, { id: 'c', at: 6 }], { a: 2, b: 1, c: 1 }, []);
  assert.deepEqual(p.clips.map((c) => [c.id, c.at]), [['a', 1], ['b', 3.3], ['c', 7.3]]); // 3 + 0.25 rounded up to a frame; c keeps its place after the hold
  assert.deepEqual(p.holds, [[2, 1.3]]);
  assert.deepEqual(p.inserts, [[2, 1.3]]);
  assert.equal(shiftBy(p.holds, 5), 6.3); // a chapter or frame after the hold moves with it
  assert.equal(shiftBy(p.holds, 1.5), 1.5);
});

test('scheduler: narrator over call speech that covers the cue starts 250 ms after it; the call audio is delayed after the speech, not cut', () => {
  const p = assertSchedule([{ id: 'a', at: 1 }], { a: 1 }, [[0.5, 2.5]]);
  assert.deepEqual(p.clips.map((c) => c.at), [2.8]);
  assert.deepEqual(p.holds, [[1, 1.8]]); // frame held at the cue
  assert.deepEqual(p.inserts, [[2.5, 1.8]]); // silence goes in after the speech ends
});

test('scheduler: call speech that starts inside a line, and a chain of turns, push only as far as needed', () => {
  const p = assertSchedule([{ id: 'a', at: 1 }], { a: 2 }, [[1.5, 3]]);
  assert.deepEqual([p.clips[0].at, p.inserts[0][0]], [3.3, 3]);
  const q = assertSchedule([{ id: 'a', at: 1 }, { id: 'b', at: 4 }], { a: 2, b: 1 }, [[1.5, 3], [3.5, 5], [9, 10]]);
  assert.equal(q.clips[0].at, 3.3); // the turn at 3.5 moves with the delay and plays after line a
  assertSchedule([{ id: 'x', at: 0.8 }, { id: 'y', at: 3 }, { id: 'z', at: 5.5 }], { x: 2, y: 2.4, z: 1 }, [[0, 1.2], [2, 2.9], [3.1, 4], [6, 6.2]]);
});

test('scheduler: no call speech and spaced cues change nothing', () => {
  const p = assertSchedule(cues, dur, []);
  assert.deepEqual(p.holds, []);
  assert.deepEqual(p.clips.map((c) => c.ms), [1500, 4000]);
});

test('scheduler: a wait over 15 s fails loudly (noise taken for speech)', () => {
  assert.throws(() => layout([{ id: 'a', at: 1 }], { a: 1 }, '/w', { speech: [[0, 30]] }), /would wait 29\.3 s/);
});

test('first-cue guard: a line under the marker or inside the incoming cross-fade fails loudly', () => {
  assert.throws(() => checkFirstCue([{ id: 'a', at: 0.5, end: 1.5 }]), /first line "a" starts 0\.50 s after the marker \(min 0\.7\)/);
  assert.doesNotThrow(() => checkFirstCue([{ id: 'a', at: 0.7, end: 1.5 }]));
  assert.throws(() => checkFirstCue([{ id: 'b', at: 1.4, end: 2 }], { seat: 'sup', win: { start: 0.5 }, fade: 0.5 }), /seat "sup": line "b" starts 0\.30 s into its part \(min 0\.6\)/);
  assert.doesNotThrow(() => checkFirstCue([{ id: 'b', at: 1.7, end: 2.5 }], { seat: 'sup', win: { start: 0.5 }, fade: 0.5 }));
  assert.doesNotThrow(() => checkFirstCue([{ id: 'a', at: 0.8, end: 1 }, { id: 'b', at: 3, end: 4 }], { win: { start: 1.7 }, fade: 0.5 }), 'a line cut away before the part is not its first');
});

test('the clipped-first-cue case end to end: the dry run refuses it', () => {
  const d = mkdtempSync(`${tmpdir()}/nmux5-`);
  mkdirSync(`${d}/narration`);
  writeFileSync(`${d}/narration/durations.json`, stamp({ a: 1 }));
  writeFileSync(`${d}/cues.json`, JSON.stringify({ marker: 10000, cues: [{ id: 'a', start: 10300 }] }));
  const orig = console.log; console.log = () => {};
  try { assert.throws(() => run([d, 'v.webm', 'o.mp4', '--dry-run']), /first line "a" starts 0\.30 s/); } finally { console.log = orig; }
});

test('loudness maths: the gain to the target, capped, nothing for silence; ebur128 parse; the -2 dBTP limiter', () => {
  assert.equal(gainTo(-16, -24.3), 8.3);
  assert.equal(gainTo(-16, -10), -6);
  assert.equal(gainTo(-16, -50, 20), 20);
  assert.equal(gainTo(-16, -70), 0);
  assert.equal(gainTo(-16, NaN), 0);
  const err = '[Parsed_ebur128_0] t: 1 TARGET:-23 LUFS M: -20 S: -20 I: -30.0 LUFS\n[Parsed_ebur128_0 @ 0x1] Summary:\n\n  Integrated loudness:\n    I:         -17.2 LUFS\n    Threshold: -27.5 LUFS\n\n  True peak:\n    Peak:       -2.1 dBFS\n';
  assert.deepEqual(parseEbur128(err), { I: -17.2, TP: -2.1 });
  assert.equal(finalFilter(1.5, -2), 'volume=1.5dB,aresample=192000,alimiter=limit=0.7943:level=disabled:attack=8:release=100,aresample=48000');
  assert.equal(loadLock().loudness.I, -16);
});

test('parseSpeech: the gaps between silences are speech, short bursts are dropped', () => {
  const err = 'silence_start: 0\nsilence_end: 1.2 | silence_duration: 1.2\nsilence_start: 3.4\nsilence_end: 3.9\nsilence_start: 4.0\nsilence_end: 6\n';
  assert.deepEqual(parseSpeech(err, 8), [[1.2, 3.4], [6, 8]]); // 3.9..4.0 is a click
  assert.deepEqual(parseSpeech('', 5), [[0, 5]]);
  assert.deepEqual(parseSpeech('silence_start: 0\n', 5), []);
});

test('mixFilter gives the call audio each insert as silence at its point, at the lock level, ducked 12 dB', () => {
  const p = layout([{ id: 'a', at: 1 }, { id: 'b', at: 6 }], { a: 1, b: 1 }, '/w', { speech: [[0.5, 2.5]] });
  const f = mixFilter(p.clips, p.duck, true, [[4, 5]], { inserts: p.inserts, callGainDb: 6.5, duckDb: -12 });
  assert.match(f, /^\[0:a\]aresample=48000,aformat=channel_layouts=mono,volume=0:enable='between\(t,4,5\)',volume=6\.5dB,asplit=2\[q0\]\[q1\];/);
  assert.match(f, /\[q0\]atrim=end=2\.5,asetpts=PTS-STARTPTS,apad=whole_dur=4\.3\[r0\];\[q1\]atrim=start=2\.5,asetpts=PTS-STARTPTS\[r1\]/);
  assert.match(f, /\[r0\]\[r1\]concat=n=2:v=0:a=1,volume=-12dB:enable='between\(t,2\.6,4\)',volume=-12dB:enable='between\(t,7\.6,9\)'\[call\]/);
  assert.match(f, /adelay=2800:all=1/);
});

test('durations.json under another lock, or none, is refused by the mux', () => {
  const d = mkdtempSync(`${tmpdir()}/nmux6-`);
  writeFileSync(`${d}/durations.json`, stamp({ a: 1 }));
  assert.equal(readDurations(d).a, 1);
  writeFileSync(`${d}/durations.json`, JSON.stringify({ a: 1, [LOCK_KEY]: '0'.repeat(64) }));
  assert.throws(() => readDurations(d), /made under lock 000000000000, the current lock is/);
  writeFileSync(`${d}/durations.json`, JSON.stringify({ a: 1 }));
  assert.throws(() => readDurations(d), /made under no lock/);
  writeFileSync(`${d}/cues.json`, JSON.stringify({ marker: 1, cues: [] }));
  assert.throws(() => run([d, 'v', 'o', '--wavs', d, '--dry-run']), /made under no lock/);
});

test('joinAudioArgs: the join audio alone, for the loudness measurement', () => {
  const a = joinAudioArgs({ parts: ['c.mp4', 's.mp4'], durs: [30, 20], fade: 0.5, out: 'j.wav' }).join(' ');
  assert.match(a, /\[a0\]\[a1\]acrossfade=d=0.5\[y1\] -map \[y1\] -c:a pcm_s16le j\.wav$/);
  assert.doesNotMatch(a, /xfade=transition/);
});

test('seatWindow and chapterTimes follow a seat\'s holds', () => {
  const holds = [[1.2, 2]]; // a 2 s hold at 1.2 s on the customer clock
  assert.deepEqual(seatWindow(two, 'customer', { a: 1 }, { fade: 0.5, holds, clips: [{ id: 'a', at: 1, end: 2 }] }), { start: 0, end: 2.3 });
  const late = { ...two, chapters: [{ title: 'Late', start: 12000, seat: 'customer' }] }; // 2 s on the clock, after the hold
  assert.equal(+chapterTimes(late, [30, 20], 0.5, [], [holds, []])[0].at.toFixed(2), 3.4); // 2 + 2 - 0.6
});

test('fitPeak: the encode is repeated with a lower ceiling until the file is within the lock plus 0.5 dB', () => {
  const tps = [];
  const overshoot = (extra) => ({ encode: (tp) => tps.push(tp), measure: () => tps.at(-1) + extra }); // the encode adds `extra` dB
  assert.deepEqual(fitPeak({ lockTp: -2, ...overshoot(0.4) }), { peak: -1.6, tp: -2, tries: 1 });
  tps.length = 0;
  const r = fitPeak({ lockTp: -2, ...overshoot(0.9) });
  assert.equal(r.tries, 2);
  assert.ok(r.peak <= -1.5 && r.tp < -2, JSON.stringify(r));
  tps.length = 0;
  assert.throws(() => fitPeak({ lockTp: -2, encode: (tp) => tps.push(tp), measure: () => -0.5 }), /true peak -0.5 dBTP after the encode/);
  assert.equal(tps.length, 3);
});
