// Lays the narrator clips on one track at the logged cue times, ducks any recorded call audio under them, then muxes it with the screen
// recording (sync by the black marker, see e2e/demo/mux.mjs) into one small MP4: fps 10, crf 30, audio as demos/narration.lock.json says (Opus 64k).
// Usage: node scripts/demo_narrated_mux.mjs DIR video.webm out.mp4 [--call call-audio.webm] [--cues cues.json] [--wavs DIR/narration] [--aac] [--dry-run]
// Two seats: node scripts/demo_narrated_mux.mjs DIR out.mp4 --seat customer=video.webm[,call.webm] --seat supervisor=video.webm [--fade 0.5] [--cut seat=FROM..TO] [--aac] [--dry-run]
//   A non-final seat ends after its last narration line (plus 0.4 s and the fade). --cut (repeatable, one per seat) shows only part of a seat:
//   from FROM's cue start (minus the fade and 0.1 s) to TO's cue start; cue ids of any seat, either side may be empty (e.g. desk2=desk2-hello..sup-take).
// Muting (call audio only, before the narrator is mixed in): --mute A-B (seconds on the call recording's clock, 0 = its sync marker; repeatable) and
//   --mute-tag TAG (the caller lines with that tag in call-audio.json, e.g. id). Each range gets 0.3 s of padding. Same ranges as scripts/demo_mux.sh.
//   Each seat is muxed with its own cues and marker (cues.json: markers { seat: ms }, a seat on every cue), then the seats are played in the
//   order of their markers with a cross-fade (1280x720 stays full size). It writes DIR/chapters.txt (m:ss title, from cues.json chapters).
// Schedule: a line starts at its cue, or later: 250 ms after the previous line, and 250 ms after any call speech it would cover. A late line holds the
//   seat's video on the frame at its cue for the delay (the call audio gets the same delay after the covered speech), so every later picture, call
//   sound and chapter moves with it and the line still lands on what it describes. Loudness: call track to -16 LUFS, ducked 12 dB under the
//   narrator; the final mix gets one linear gain to -16 LUFS and a -2 dBTP limiter (numbers from the lock; the Opus encode adds up to ~1 dB, so the file is measured after the encode and re-encoded with a lower ceiling until it is at or under -1.5 dBTP: fitPeak).
// DIR is the case dir ($DEMO_OUT/<id>): it holds cues.json (written by the spec) and narration/<line id>.wav + durations.json (scripts/demo_narration.sh).
import { spawnSync } from 'node:child_process';
import { readFileSync, writeFileSync, existsSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
import { parseCueLog, cueSeconds, seatsOf, seatMarker } from '../e2e/demo/narrate.mjs';
import { normalizeRanges, parseRange, rangesFromMeta, muteFilter, main as mux } from '../e2e/demo/mux.mjs';
import { loadLock, lockSha, checkLock, encodeArgs } from '../e2e/demo/narration-lock.mjs';

const rate = 48000;
export const MARKER_TOLERANCE_MS = 150;
export const GAP_S = 0.25; // least quiet between a line and the previous line or the call speech before it
export const FIRST_CUE_S = 0.7; // a seat's first line starts at least this long after its marker (the mux trims the 0.6 s marker)
export const FADE_PAD_S = 0.1; // and at least the cross-fade plus this into its part of the joined video
export const SPEECH_DB = -30; // sample peak on the call track at -16 LUFS: speech is well above it, a line's noise floor (peaks about 13 dB over its RMS) below
export const TURN_GAP_S = 1.0; // a quiet this long ends a turn; shorter pauses (between sentences, about 0.4 s) stay inside it, so no line is put mid-turn
export const MAX_HOLD_S = 15; // a longer wait means the speech finder heard noise as speech, or the spec talks over a long exchange: fail, do not freeze

// the cue log's marker and the call recorder's t0 (call-audio.json) must be the same instant: the spec calls n.marker() after the mixer's recorder started
export function checkMarker(marker, t0, tol = MARKER_TOLERANCE_MS) {
  if (Math.abs(marker - t0) > tol) throw new Error(`cue log marker and call-audio.json t0 differ by ${Math.abs(marker - t0)} ms (max ${tol}): call n.marker() after the mixer's recorder started`);
}

const up10 = (x) => Math.ceil(x * 10 - 1e-6) / 10; // holds are whole frames at fps 10, so tpad adds exactly d
// recorded seat time (s after the marker) -> output time, for holds [[at, d]]: a hold at `at` shows that frame for d, later frames come d later
export const shiftBy = (holds, x) => x + holds.reduce((s, [h, d]) => s + (h < x ? d : 0), 0);

// The scheduler. cues [{ id, at }] (s after the marker), durations { id: s }, speech [[a, b]] (s on the call clock, after mutes) ->
//   clips [{ id, file, ms, at, end }] on the output clock, holds [[cue, d]] for the video, inserts [[t, d]] for the call audio, duck ranges.
// A line starts at max(cue, previous end + gap, end of the call speech it would cover + gap). The delay d is a video hold at the cue; the call audio
// gets its d at `t` = the end of the covered speech (never inside speech), so that speech keeps playing and is not pushed under the line.
export function layout(cues, durations, wavs, { speech = [], gap = GAP_S, pad = 0.2 } = {}) {
  const clips = [], holds = [], inserts = [];
  let D = 0, prevEnd = -Infinity, tPrev = -Infinity;
  const callShift = (a) => inserts.reduce((s, [t, d]) => s + (t <= a ? d : 0), 0);
  for (const c of [...cues].sort((x, y) => x.at - y.at)) {
    if (!(c.id in durations)) throw new Error(`no duration for "${c.id}" (run scripts/demo_narration.sh)`);
    const dur = durations[c.id];
    let d = Math.max(0, up10(prevEnd + gap - (c.at + D))), t = Math.max(tPrev, c.at);
    for (;;) {
      for (const [a, b] of speech) if (a < t && t < b) t = b;
      const s = c.at + D + d, e = s + dur;
      const hit = speech.find(([a, b]) => { const sh = a >= t ? D + d : callShift(a); return a + sh < e && b + sh > s - gap; });
      if (!hit) break;
      if (hit[0] >= t) t = hit[1]; // speech after the insert point moves with the line: put the insert after it instead
      else d = up10(hit[1] + callShift(hit[0]) + gap - (c.at + D));
    }
    if (d > MAX_HOLD_S) throw new Error(`line "${c.id}" would wait ${d.toFixed(1)} s for the call speech (max ${MAX_HOLD_S}): is the call track noise? Move the line in the spec`);
    if (d > 0) { holds.push([c.at, d]); inserts.push([t, d]); tPrev = t; D += d; }
    const at = c.at + D;
    clips.push({ id: c.id, file: `${wavs}/${c.id}.wav`, ms: Math.round(at * 1000), at: +at.toFixed(3), end: +(at + dur).toFixed(3), delay: d });
    prevEnd = at + dur;
  }
  return { clips, holds, inserts, duck: normalizeRanges(clips.map((c) => [c.at, c.end]), pad) };
}

// a seat's first line must not start under the black marker or inside the incoming cross-fade
export function checkFirstCue(clips, { seat = '', win, fade = 0 } = {}) {
  const name = seat ? `seat "${seat}"` : 'the video';
  if (clips.length && clips[0].at < FIRST_CUE_S - 1e-6) throw new Error(`${name}: first line "${clips[0].id}" starts ${clips[0].at.toFixed(2)} s after the marker (min ${FIRST_CUE_S}): its first words would be trimmed with the marker; say it later`);
  if (!win) return;
  const first = clips.find((c) => c.end - MARKER_S > win.start);
  if (first && first.at - MARKER_S - win.start < fade + FADE_PAD_S - 1e-6) throw new Error(`${name}: line "${first.id}" starts ${(first.at - MARKER_S - win.start).toFixed(2)} s into its part (min ${fade + FADE_PAD_S}): the cross-fade would swallow its first words`);
}

// loudness maths: the linear gain to the target, capped (a near-silent track is not lifted into hiss; -70 means nothing to measure)
export const gainTo = (target, measured, cap = Infinity) => (Number.isFinite(measured) && measured > -70 ? Math.min(cap, +(target - measured).toFixed(2)) : 0);
// ffmpeg ebur128=peak=true summary -> { I, TP }
export function parseEbur128(stderr) {
  const s = stderr.slice(stderr.lastIndexOf('Summary:'));
  return { I: Number(/I:\s+(-?[\d.]+|-inf) LUFS/.exec(s)?.[1] ?? NaN), TP: Number(/Peak:\s+(-?[\d.]+|-inf) dBFS/.exec(s)?.[1] ?? NaN) };
}
// a gain, then a 4x oversampled limiter at the true-peak ceiling (alimiter alone is sample-peak)
export const finalFilter = (gainDb, tp) => `volume=${gainDb}dB,aresample=${rate * 4},alimiter=limit=${(10 ** (tp / 20)).toFixed(4)}:level=disabled:attack=8:release=100,aresample=${rate}`;
// The limiter's own output lands a little over its ceiling (the 4x resample back down) and the Opus encode adds up to ~1 dB more on dense audio
// (a synthetic loud-noise check: ceiling -2 gave -1.7 dBTP after the limiter and -0.6 after the encode; the pilot take ended at -1.1). So the
// file is measured after the encode: the encode runs at the lock's ceiling, and again with a lower one while the file is more than PEAK_SLACK_DB
// above the lock's true peak (the promise: at or under lock TP + 0.5 = -1.5 dBTP). encode(tp) writes the file, measure() reads its true peak.
export const PEAK_SLACK_DB = 0.5;
export function fitPeak({ lockTp, encode, measure, tries = 3 }) {
  let tp = lockTp;
  for (let n = 1; ; n++) {
    encode(tp);
    const peak = measure();
    if (peak <= lockTp + PEAK_SLACK_DB) return { peak, tp, tries: n };
    if (n >= tries) throw new Error(`true peak ${peak} dBTP after the encode, over the lock's ${lockTp} + ${PEAK_SLACK_DB} dB, with the limiter at ${tp.toFixed(1)} dBTP`);
    tp = +(tp - (peak - lockTp) - 0.1).toFixed(2);
  }
}
// silencedetect stderr + track length -> speech ranges [[a, b]] (bursts under minS dropped)
export function parseSpeech(stderr, total, minS = 0.15) {
  const out = []; let from = 0;
  for (const m of stderr.matchAll(/silence_(start|end): (-?[\d.]+)/g)) {
    if (m[1] === 'start') { if (+m[2] - from >= minS) out.push([+from.toFixed(3), +(+m[2]).toFixed(3)]); from = Infinity; } else from = +m[2];
  }
  if (Number.isFinite(from) && total - from >= minS) out.push([+from.toFixed(3), +total.toFixed(3)]);
  return out;
}

// Choppy call audio: the agent's voice arriving as short bursts (<= 150 ms) between near-silent holes (>= 80 ms), which a CPU-starved agent
// worker sends (measured 2026-12-02: 60 ms bursts, 200-300 ms holes, while its VAD ran 20 s behind). peaks: 10 ms frame peaks (s16) of the call
// track at the lock's level. Returns [[from, to, bursts]] seconds for each stretch of >= 3 bursts no more than 3 s apart; natural speech has none.
export function choppy(peaks, { quiet = 100, loud = 3300, hole = 8, burst = 15, min = 3 } = {}) {
  const segs = []; // [isQuiet, start, length] runs of frames
  for (let i = 0; i < peaks.length;) {
    const q = peaks[i] <= quiet; let j = i;
    while (j < peaks.length && (peaks[j] <= quiet) === q) j++;
    segs.push([q, i, j - i]); i = j;
  }
  const out = [];
  for (let k = 1; k < segs.length - 1; k++) {
    const [q, s, n] = segs[k];
    if (q || n > burst || segs[k - 1][2] < hole || segs[k + 1][2] < hole || Math.max(...peaks.slice(s, s + n)) < loud) continue;
    if (out.length && s - out.at(-1)[1] <= 300) { out.at(-1)[1] = s; out.at(-1)[2]++; } else out.push([s, s, 1]);
  }
  return out.filter((o) => o[2] >= min).map(([a, b, c]) => [a / 100, b / 100, c]);
}

// s16le mono 48 kHz bytes -> 10 ms frame peaks
export function framePeaks(buf) {
  const s = new Int16Array(buf.buffer, buf.byteOffset, buf.length >> 1), out = [];
  for (let i = 0; i + 480 <= s.length; i += 480) { let m = 0; for (let j = i; j < i + 480; j++) m = Math.max(m, Math.abs(s[j])); out.push(m); }
  return out;
}

// refuses a call track with choppy stretches: the take must be recorded again (the agent worker was starved, see choppy)
export function checkCallAudio(exec, call, chain) {
  const r = exec('ffmpeg', ['-hide_banner', '-nostats', '-loglevel', 'error', '-i', call, '-af', chain, '-ac', '1', '-ar', String(rate), '-f', 's16le', '-'], { maxBuffer: 1 << 30 });
  if (r.status !== 0 || !r.stdout?.length) throw new Error(`could not decode ${call} for the choppy-audio check`);
  const bad = choppy(framePeaks(r.stdout));
  if (bad.length) throw new Error(`call audio ${call} is choppy at ${bad.map(([a, b, n]) => `${a.toFixed(1)}-${b.toFixed(1)} s (${n} bursts)`).join(', ')}: the agent's voice broke up (agent worker CPU-starved). Record the take again at lower load.`);
}

// the call track's filter chain on its own clock: mono 48 kHz, mutes, gain to the lock's level
const callChain = (mutes, gainDb) => `aresample=${rate},aformat=channel_layouts=mono${mutes.length ? ',' + muteFilter(mutes) : ''}${gainDb ? `,volume=${gainDb}dB` : ''}`;

// ffmpeg filter_complex: clips delayed to their output time (mono, 48 kHz); the call audio (if any) silenced inside `mutes`, set to the lock's level,
// given each insert's delay (split at t, padded with d of silence), turned down by duckDb inside `duck`; all summed
export function mixFilter(clips, duck, hasCall, mutes = [], { inserts = [], callGainDb = 0, duckDb = -12 } = {}) {
  const parts = [], labels = [];
  if (hasCall) {
    const vol = duck.map(([a, b]) => `volume=${duckDb}dB:enable='between(t,${+a.toFixed(3)},${+b.toFixed(3)})'`).join(',');
    const head = `[0:a]${callChain(mutes, callGainDb)}`;
    if (!inserts.length) parts.push(`${head}${vol && ',' + vol}[call]`);
    else {
      const n = inserts.length + 1, ts = inserts.map(([t]) => +t.toFixed(3));
      parts.push(`${head},asplit=${n}${[...Array(n).keys()].map((i) => `[q${i}]`).join('')}`);
      for (let i = 0; i < n; i++) {
        const cut = [i ? `start=${ts[i - 1]}` : '', i < n - 1 ? `end=${ts[i]}` : ''].filter(Boolean).join(':');
        const padTo = i < n - 1 ? `,apad=whole_dur=${+(ts[i] - (i ? ts[i - 1] : 0) + inserts[i][1]).toFixed(3)}` : '';
        parts.push(`[q${i}]atrim=${cut},asetpts=PTS-STARTPTS${padTo}[r${i}]`);
      }
      parts.push(`${[...Array(n).keys()].map((i) => `[r${i}]`).join('')}concat=n=${n}:v=0:a=1${vol && ',' + vol}[call]`);
    }
    labels.push('[call]');
  }
  clips.forEach((c, i) => {
    const n = i + (hasCall ? 1 : 0);
    parts.push(`[${n}:a]aresample=${rate},aformat=channel_layouts=mono,adelay=${c.ms}:all=1[c${n}]`);
    labels.push(`[c${n}]`);
  });
  parts.push(`${labels.join('')}amix=inputs=${labels.length}:normalize=0:duration=longest[out]`);
  return parts.join(';');
}

export const mixArgs = ({ clips, duck, call, out, mutes = [], ...o }) => ['-y', '-hide_banner', ...(call ? ['-i', call] : []), ...clips.flatMap((c) => ['-i', c.file]),
  '-filter_complex', mixFilter(clips, duck, !!call, mutes, o), '-map', '[out]', '-c:a', 'pcm_s16le', out];

export const MARKER_S = 0.6; // the mux trims the sync marker off the start of each seat

// the join's audio graph: each seat's audio padded with silence to its part's length (or a shorter audio would pull the next seat's voice ahead of its picture), cross-faded
function joinAudio({ parts, durs, starts = [], fade }) {
  const a = [];
  parts.forEach((_, i) => {
    const s = starts[i], cut = s !== undefined ? `atrim=start=${+s.toFixed(3)}:end=${+(s + durs[i]).toFixed(3)},asetpts=PTS-STARTPTS,` : '';
    a.push(`[${i}:a]aresample=${rate},aformat=channel_layouts=mono,${cut}apad=whole_dur=${durs[i]}[a${i}]`);
  });
  let al = 'a0';
  for (let k = 1; k < parts.length; k++) { a.push(`[${al}][a${k}]acrossfade=d=${fade}[y${k}]`); al = `y${k}`; }
  return { a, al };
}
// the join's audio alone into a wav, to measure its loudness before the final encode
export const joinAudioArgs = ({ parts, durs, starts, fade = 0.5, out }) => {
  const { a, al } = joinAudio({ parts, durs, starts, fade });
  return ['-y', '-hide_banner', ...parts.flatMap((p) => ['-i', p]), '-filter_complex', a.join(';'), '-map', `[${al}]`, '-c:a', 'pcm_s16le', out];
};

// seats joined with a cross-fade: [{ dur }] seconds -> ffmpeg args (fps 10, crf 30, the lock's audio encode like the single path)
// vdurs (optional): each part's video stream length; a video shorter than its audio (mpdecimate drops a static tail) is held on its last frame, or xfade would start the next seat after the video ended
// starts (optional): a cut part (seatWindow) is trimmed to starts[i] .. starts[i] + durs[i] on its own clock; undefined leaves the part whole
// gainDb: the final linear gain to the lock's loudness (measured on joinAudioArgs' output), then the true-peak limiter
export function joinArgs({ parts, durs, vdurs = [], starts = [], fade = 0.5, out, gainDb = 0, lock = loadLock(), aac = false, tp = lock.loudness.TP }) {
  const v = [];
  parts.forEach((_, i) => {
    const s = starts[i], cut = s !== undefined ? `trim=start=${+s.toFixed(3)}:end=${+(s + durs[i]).toFixed(3)},` : '';
    const hold = Math.max(0, durs[i] - ((vdurs[i] ?? durs[i] + (s ?? 0)) - (s ?? 0)));
    v.push(`[${i}:v]fps=10,format=yuv420p,${cut}setpts=PTS-STARTPTS${hold > 0 ? `,tpad=stop_mode=clone:stop_duration=${+(hold + 0.2).toFixed(2)}` : ''}[v${i}]`);
  });
  let vl = 'v0', sum = 0;
  for (let k = 1; k < parts.length; k++) {
    sum += durs[k - 1];
    v.push(`[${vl}][v${k}]xfade=transition=fade:duration=${fade}:offset=${+(sum - k * fade).toFixed(3)}[x${k}]`);
    vl = `x${k}`;
  }
  const { a, al } = joinAudio({ parts, durs, starts, fade });
  a.push(`[${al}]${finalFilter(gainDb, tp)}[aout]`);
  return ['-y', '-hide_banner', ...parts.flatMap((p) => ['-i', p]), '-filter_complex', [...v, ...a].join(';'), '-map', `[${vl}]`, '-map', '[aout]',
    '-c:v', 'libx264', '-preset', 'slow', '-crf', '30', '-pix_fmt', 'yuv420p', ...encodeArgs(lock, aac), '-movflags', '+faststart', out];
}

export const END_TAIL_S = 0.4; // quiet kept after a seat's last line (narrate.mjs TAIL_MS)

// a seat's part on its own output clock (0 = the end of its sync marker; recorded times go through the seat's holds). By default the part starts at 0,
// and a non-final seat ends at its last line's end plus the tail and the fade (not at its video's last changed frame); the final seat runs to its end.
// from / to (cue ids, any seat's cue) cut it: the part starts fade + 0.1 s before the `from` cue (its line starts once the fade-in is over) and ends at
// the `to` cue. end undefined = the whole part. clips (layout's, output clock) give the own lines' ends; without them they come from durations.
export function seatWindow(log, seat, durations, { from, to, last = false, fade = 0.5, holds = [], clips } = {}) {
  const m = seatMarker(log, seat), t = (c) => shiftBy(holds, (c.start - m) / 1000) - MARKER_S;
  const at = (id) => { const c = log.cues.find((x) => x.id === id); if (!c) throw new Error(`--cut: no cue "${id}" in the cue log`); return t(c); };
  const start = from ? Math.max(0, at(from) - fade - FADE_PAD_S) : 0;
  const ends = clips ? clips.map((c) => c.end - MARKER_S) : log.cues.filter((c) => c.seat === seat).map((c) => t(c) + (durations[c.id] ?? 0));
  const end = to ? at(to) : !last && ends.length ? Math.max(...ends) + END_TAIL_S + fade : undefined;
  if (end !== undefined && end <= start) throw new Error(`seat "${seat}" ends before it starts (${end.toFixed(2)} s <= ${start.toFixed(2)} s): check its --cut cues`);
  return { start: +start.toFixed(3), end: end === undefined ? undefined : +end.toFixed(3) };
}

// chapter times on the joined video: seat k starts at (sum of the earlier seats' lengths) - k * fade; inside a seat, marker start + MARKER_S - starts[k] is 0,
// and a chapter moves with the seat's holds (holds[k], [[at, d]] on that seat's clock)
export function chapterTimes(log, durs, fade = 0.5, starts = [], holds = []) {
  const seats = seatsOf(log), start = (seat) => { const k = Math.max(0, seats.indexOf(seat)); return durs.slice(0, k).reduce((x, y) => x + y, 0) - k * fade; };
  return (log.chapters ?? []).map((c) => {
    const seat = c.seat ?? seats[0], s = start(seat), k = Math.max(0, seats.indexOf(seat));
    return { title: c.title, at: Math.max(0, s, s + shiftBy(holds[k] ?? [], (c.start - seatMarker(log, seats.length ? seat : undefined)) / 1000) - MARKER_S - (starts[k] ?? 0)) };
  });
}
export const fmtTime = (s) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`;
export const chapterText = (chapters) => chapters.map((c) => `${fmtTime(c.at)} ${c.title}`).join('\n') + (chapters.length ? '\n' : '');

// durations.json of the clips, refused unless made under the current lock
export const readDurations = (wavs, sha = lockSha()) => checkLock(JSON.parse(readFileSync(`${wavs}/durations.json`, 'utf8')), sha, `${wavs}/durations.json`);

const ffErr = (exec, args) => { const r = exec('ffmpeg', ['-hide_banner', '-nostats', ...args], { encoding: 'utf8' }); if (r.status !== 0) throw new Error(`ffmpeg failed: ${(r.stderr ?? '').slice(-400)}`); return r.stderr ?? ''; };
const loudness = (exec, file, chain = '') => parseEbur128(ffErr(exec, ['-i', file, '-af', `${chain}${chain && ','}ebur128=peak=true`, '-f', 'null', '-']));

// one video + its cues -> one narrated mp4 (the whole single-video path); returns the schedule (holds, clips) for the join
function renderOne({ dir, video, out, call, log, seat, wavs, dry, exec, mute = [], muteTag, lock, durations, aac }) {
  const cues = cueSeconds(log, seat);
  const meta = call?.replace(/\.[^./]+$/, '.json');
  const m = meta && existsSync(meta) ? JSON.parse(readFileSync(meta, 'utf8')) : null;
  if (m) checkMarker(seatMarker(log, seat), m.t0);
  else if (call) console.error(`warning: no ${meta}, the marker cross-check is skipped`);
  if (muteTag && call && !m) throw new Error(`--mute-tag needs ${meta}`);
  const mutes = call ? normalizeRanges([...mute, ...(muteTag ? rangesFromMeta(m, muteTag) : [])]) : [];
  if (mutes.length) console.log(`muted on the call audio (s): ${mutes.map(([a, b]) => `${a.toFixed(2)}-${b.toFixed(2)}`).join(' ')}`);
  // the call track: measured after the mutes, lifted to the lock's level (capped), and its speech found, so no line is laid over it
  let callGainDb = 0, speech = [];
  if (call && !dry) {
    callGainDb = gainTo(lock.call_audio.I, loudness(exec, call, callChain(mutes, 0)).I, lock.call_audio.max_gain_db);
    checkCallAudio(exec, call, callChain(mutes, callGainDb));
    const total = Number(exec('ffprobe', ['-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', call], { encoding: 'utf8' }).stdout);
    speech = parseSpeech(ffErr(exec, ['-i', call, '-af', `${callChain(mutes, callGainDb)},silencedetect=n=${SPEECH_DB}dB:d=${TURN_GAP_S}`, '-f', 'null', '-']), total);
  }
  const plan = layout(cues, durations, wavs, { speech });
  checkFirstCue(plan.clips, { seat });
  for (const c of plan.clips) if (c.delay) console.log(`${seat ? seat + ': ' : ''}line "${c.id}" ${c.delay.toFixed(1)} s late: video held at its cue`);
  const tag = seat ? '-' + seat : '', raw = `${dir}/narration-raw${tag}.wav`, mixed = `${dir}/narration-mix${tag}.wav`;
  const args = mixArgs({ clips: plan.clips, duck: plan.duck, call, out: raw, mutes, inserts: plan.inserts, callGainDb, duckDb: lock.call_audio.duck_db });
  const gain = dry ? 0 : (exec('ffmpeg', args, { stdio: 'inherit' }).status !== 0 ? (() => { throw new Error('ffmpeg mix failed'); })() : gainTo(lock.loudness.I, loudness(exec, raw).I));
  const fin = (tp) => ['-y', '-hide_banner', '-loglevel', 'error', '-i', raw, '-af', finalFilter(gain, tp), '-c:a', 'pcm_s16le', mixed];
  const encode = (tp) => {
    if (dry) console.log(['ffmpeg', ...args].join(' '));
    else if (exec('ffmpeg', fin(tp), { stdio: 'inherit' }).status !== 0) throw new Error('ffmpeg loudness pass failed');
    mux([video, mixed, out, '--crf', '30', '--fps', '10', ...plan.holds.flatMap(([h, d]) => ['--hold', `${h}:${d}`]), ...(aac ? ['--aac'] : []), ...(dry ? ['--offset', '0', '--dry-run'] : [])], { run: exec }); // a dry run has no video to detect the marker in
  };
  if (dry) encode(lock.loudness.TP);
  else fitPeak({ lockTp: lock.loudness.TP, encode, measure: () => loudness(exec, out).TP });
  return { ...plan, speech };
}

// DIR/schedule.json: per seat its holds and inserts (own clock) and each line's place on the final video (final, finalEnd s), for checking a take
// (a line of a cut-away part gets a time outside its part)
const writeSchedule = (dir, seats) => writeFileSync(`${dir}/schedule.json`, JSON.stringify(seats.map(({ seat, holds, inserts, clips, speech = [], offset }) => {
  const f = (x) => +(x + offset).toFixed(3), callShift = (a) => inserts.reduce((s, [t, d]) => s + (t <= a ? d : 0), 0);
  return { seat, holds, inserts, lines: clips.map((c) => ({ id: c.id, delay: c.delay, final: f(c.at), finalEnd: f(c.end) })), callSpeech: speech.map(([a, b]) => [f(a + callShift(a)), f(b + callShift(a))]) };
}), null, 1));

const probeSeconds =(file, exec, entry = 'format=duration', stream = []) => Number(exec('ffprobe', ['-v', 'error', ...stream, '-show_entries', entry, '-of', 'csv=p=0', file], { encoding: 'utf8' }).stdout);

export function run(argv, { exec = spawnSync } = {}) {
  const pos = [], seatArgs = [], o = {};
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === '--call') o.call = argv[++i];
    else if (a === '--cues') o.cues = argv[++i];
    else if (a === '--wavs') o.wavs = argv[++i];
    else if (a === '--seat') seatArgs.push(argv[++i]);
    else if (a === '--fade') o.fade = Number(argv[++i]);
    else if (a === '--cut') (o.cut ??= []).push(argv[++i]);
    else if (a === '--mute') (o.mute ??= []).push(parseRange(argv[++i]));
    else if (a === '--mute-tag') o.muteTag = argv[++i];
    else if (a === '--aac') o.aac = true;
    else if (a === '--dry-run') o.dry = true;
    else pos.push(a);
  }
  if (pos.length !== (seatArgs.length ? 2 : 3)) throw new Error('usage: demo_narrated_mux.mjs DIR video.webm out.mp4 [--call call-audio.webm] [--cues cues.json] [--wavs DIR] [--aac] [--dry-run]\n   or: demo_narrated_mux.mjs DIR out.mp4 --seat name=video.webm[,call.webm]... [--fade S] [--aac]');
  const dir = pos[0], wavs = o.wavs ?? `${dir}/narration`, lock = loadLock(), durations = readDurations(wavs);
  const log = parseCueLog(readFileSync(o.cues ?? `${dir}/cues.json`, 'utf8'));
  const common = { dir, log, wavs, dry: o.dry, exec, mute: o.mute, muteTag: o.muteTag, lock, durations, aac: o.aac };
  if (!seatArgs.length) {
    const plan = renderOne({ ...common, video: pos[1], out: pos[2], call: o.call });
    if (!o.dry) writeSchedule(dir, [{ seat: null, ...plan, offset: -MARKER_S }]);
    return plan;
  }
  const out = pos[1], fade = o.fade ?? 0.5, files = new Map(seatArgs.map((s) => { const [name, rest = ''] = s.split('='), [video, call] = rest.split(','); return [name, { video, call }]; }));
  const seats = seatsOf(log);
  if (!seats.length || seats.length !== files.size || seats.some((s) => !files.get(s)?.video)) throw new Error(`--seat must name every seat in the cue log, in any order: ${seats.join(', ') || '(the log has no markers)'}`);
  const cuts = new Map((o.cut ?? []).map((s) => {
    const m = /^([^=]+)=([^.]*)\.\.([^.]*)$/.exec(s);
    if (!m) throw new Error(`--cut wants seat=FROM..TO (cue ids, either may be empty), got "${s}"`);
    if (!files.has(m[1])) throw new Error(`--cut names seat "${m[1]}", which is not a --seat`);
    return [m[1], { from: m[2] || undefined, to: m[3] || undefined }];
  }));
  const parts = seats.map((seat) => `${dir}/seat-${seat}.mp4`);
  const plans = seats.map((seat, i) => renderOne({ ...common, ...files.get(seat), out: parts[i], seat }));
  const wins = seats.map((seat, i) => seatWindow(log, seat, durations, { ...cuts.get(seat), last: i === seats.length - 1, fade, holds: plans[i].holds, clips: plans[i].clips }));
  seats.forEach((seat, i) => (i || wins[i].start > 0) && checkFirstCue(plans[i].clips, { seat, win: wins[i], fade })); // a later seat fades in; a cut seat starts mid-take
  const full = parts.map((p) => (o.dry ? 0 : probeSeconds(p, exec)));
  const vdurs = parts.map((p) => (o.dry ? 0 : probeSeconds(p, exec, 'stream=duration', ['-select_streams', 'v'])));
  // a dry run has no part to probe: an open-ended window is 0 s long there, as before
  const durs = wins.map((w, i) => (o.dry ? (w.end ?? w.start) : Math.min(w.end ?? full[i], full[i])) - w.start);
  const starts = wins.map((w, i) => (w.start > 0 || (w.end !== undefined && (o.dry || w.end < full[i])) ? w.start : undefined));
  let gainDb = 0;
  if (!o.dry) {
    const wav = `${dir}/join-audio.wav`;
    if (exec('ffmpeg', joinAudioArgs({ parts, durs, starts, fade, out: wav }), { stdio: 'inherit' }).status !== 0) throw new Error('ffmpeg join audio pass failed');
    gainDb = gainTo(lock.loudness.I, loudness(exec, wav).I);
  }
  const encode = (tp) => {
    const args = joinArgs({ parts, durs, vdurs: o.dry ? [] : vdurs, starts, fade, out, gainDb, lock, aac: o.aac, tp });
    if (o.dry) console.log(['ffmpeg', ...args].join(' '));
    else if (exec('ffmpeg', args, { stdio: 'inherit' }).status !== 0) throw new Error('ffmpeg join failed');
  };
  if (o.dry) encode(lock.loudness.TP);
  else fitPeak({ lockTp: lock.loudness.TP, encode, measure: () => loudness(exec, out).TP });
  const text = chapterText(chapterTimes(log, durs, fade, starts, plans.map((p) => p.holds)));
  if (!o.dry) {
    writeFileSync(`${dir}/chapters.txt`, text);
    writeSchedule(dir, seats.map((seat, k) => ({ seat, ...plans[k], offset: durs.slice(0, k).reduce((x, y) => x + y, 0) - k * fade - MARKER_S - (starts[k] ?? 0) })));
  }
  console.log(text);
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? '').href) {
  try { run(process.argv.slice(2)); } catch (e) { console.error(e.message); process.exit(1); }
}
