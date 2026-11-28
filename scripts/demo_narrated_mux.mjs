// Lays the narrator clips on one track at the logged cue times, ducks any recorded call audio under them, then muxes it with the screen
// recording (sync by the black marker, see e2e/demo/mux.mjs) into one small MP4: fps 10, crf 30, Opus 16k.
// Usage: node scripts/demo_narrated_mux.mjs DIR video.webm out.mp4 [--call call-audio.webm] [--cues cues.json] [--wavs DIR/narration] [--dry-run]
// Two seats: node scripts/demo_narrated_mux.mjs DIR out.mp4 --seat customer=video.webm[,call.webm] --seat supervisor=video.webm [--fade 0.5] [--cut seat=FROM..TO] [--dry-run]
//   A non-final seat ends after its last narration line (plus 0.4 s and the fade). --cut (repeatable, one per seat) shows only part of a seat:
//   from FROM's cue start (minus the fade) to TO's cue start; cue ids of any seat, either side may be empty (e.g. desk2=desk2-hello..sup-take).
// Muting (call audio only, before the narrator is mixed in): --mute A-B (seconds on the call recording's clock, 0 = its sync marker; repeatable) and
//   --mute-tag TAG (the caller lines with that tag in call-audio.json, e.g. id). Each range gets 0.3 s of padding. Same ranges as scripts/demo_mux.sh.
//   Each seat is muxed with its own cues and marker (cues.json: markers { seat: ms }, a seat on every cue), then the seats are played in the
//   order of their markers with a cross-fade (1280x720 stays full size). It writes DIR/chapters.txt (m:ss title, from cues.json chapters).
// DIR is the case dir ($DEMO_OUT/<id>): it holds cues.json (written by the spec) and narration/<line id>.wav + durations.json (scripts/demo_narration.sh).
import { spawnSync } from 'node:child_process';
import { readFileSync, writeFileSync, existsSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
import { parseCueLog, cueSeconds, seatsOf, seatMarker } from '../e2e/demo/narrate.mjs';
import { normalizeRanges, parseRange, rangesFromMeta, muteFilter, main as mux } from '../e2e/demo/mux.mjs';

export const DUCK = 0.5; // call audio at half volume (-6 dB) under the narrator
const rate = 48000;
export const MARKER_TOLERANCE_MS = 150;

// the cue log's marker and the call recorder's t0 (call-audio.json) must be the same instant: the spec calls n.marker() after the mixer's recorder started
export function checkMarker(marker, t0, tol = MARKER_TOLERANCE_MS) {
  if (Math.abs(marker - t0) > tol) throw new Error(`cue log marker and call-audio.json t0 differ by ${Math.abs(marker - t0)} ms (max ${tol}): call n.marker() after the mixer's recorder started`);
}

// [{ id, at }] + durations -> clips with their delay in ms and the time ranges to duck
export function layout(cues, durations, wavs, pad = 0.2) {
  const clips = cues.map((c) => {
    if (!(c.id in durations)) throw new Error(`no duration for "${c.id}" (run scripts/demo_narration.sh)`);
    return { file: `${wavs}/${c.id}.wav`, ms: Math.round(c.at * 1000), end: c.at + durations[c.id] };
  });
  return { clips, duck: normalizeRanges(clips.map((c) => [c.ms / 1000, c.end]), pad) };
}

// ffmpeg filter_complex: clips delayed to their cue (mono, 48 kHz), the call audio (if any) silenced inside `mutes` and turned down inside `duck`, all summed
export function mixFilter(clips, duck, hasCall, mutes = []) {
  const parts = [], labels = [];
  if (hasCall) {
    const vol = duck.map(([a, b]) => `volume=${DUCK}:enable='between(t,${+a.toFixed(3)},${+b.toFixed(3)})'`);
    parts.push(`[0:a]aresample=${rate},aformat=channel_layouts=mono${mutes.length ? ',' + muteFilter(mutes) : ''}${vol.length ? ',' + vol.join(',') : ''}[call]`);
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

export const mixArgs = ({ clips, duck, call, out, mutes = [] }) => ['-y', '-hide_banner', ...(call ? ['-i', call] : []), ...clips.flatMap((c) => ['-i', c.file]),
  '-filter_complex', mixFilter(clips, duck, !!call, mutes), '-map', '[out]', '-c:a', 'pcm_s16le', out];

export const MARKER_S = 0.6; // the mux trims the sync marker off the start of each seat

// seats joined with a cross-fade (each seat's audio is padded with silence to its part's length, or a shorter audio would pull the next seat's voice ahead of its picture): [{ dur }] seconds -> ffmpeg args (fps 10, crf 30, Opus 16k like the single path)
// vdurs (optional): each part's video stream length; a video shorter than its audio (mpdecimate drops a static tail) is held on its last frame, or xfade would start the next seat after the video ended
// starts (optional): a cut part (seatWindow) is trimmed to starts[i] .. starts[i] + durs[i] on its own clock; undefined leaves the part whole
export function joinArgs({ parts, durs, vdurs = [], starts = [], fade = 0.5, out }) {
  const v = [], a = [];
  parts.forEach((_, i) => {
    const s = starts[i], cut = s !== undefined ? `trim=start=${+s.toFixed(3)}:end=${+(s + durs[i]).toFixed(3)},` : '';
    const hold = Math.max(0, durs[i] - ((vdurs[i] ?? durs[i] + (s ?? 0)) - (s ?? 0)));
    v.push(`[${i}:v]fps=10,format=yuv420p,${cut}setpts=PTS-STARTPTS${hold > 0 ? `,tpad=stop_mode=clone:stop_duration=${+(hold + 0.2).toFixed(2)}` : ''}[v${i}]`);
    a.push(`[${i}:a]aresample=${rate},aformat=channel_layouts=mono,${cut && `a${cut}asetpts=PTS-STARTPTS,`}apad=whole_dur=${durs[i]}[a${i}]`);
  });
  let vl = 'v0', al = 'a0', sum = 0;
  for (let k = 1; k < parts.length; k++) {
    sum += durs[k - 1];
    v.push(`[${vl}][v${k}]xfade=transition=fade:duration=${fade}:offset=${+(sum - k * fade).toFixed(3)}[x${k}]`);
    a.push(`[${al}][a${k}]acrossfade=d=${fade}[y${k}]`);
    vl = `x${k}`; al = `y${k}`;
  }
  return ['-y', '-hide_banner', ...parts.flatMap((p) => ['-i', p]), '-filter_complex', [...v, ...a].join(';'), '-map', `[${vl}]`, '-map', `[${al}]`,
    '-c:v', 'libx264', '-preset', 'slow', '-crf', '30', '-pix_fmt', 'yuv420p', '-c:a', 'libopus', '-b:a', '16k', '-ac', '1', '-application', 'voip', '-movflags', '+faststart', out];
}

export const END_TAIL_S = 0.4; // quiet kept after a seat's last line (narrate.mjs TAIL_MS)

// a seat's part on its own clock (0 = the end of its sync marker). By default the part starts at 0, and a non-final seat ends at its last line's end
// plus the tail and the fade (not at its video's last changed frame); the final seat runs to its end. from / to (cue ids, any seat's cue) cut it:
// the part starts `fade` before the `from` cue (its line starts once the fade-in is over) and ends at the `to` cue. end undefined = the whole part.
export function seatWindow(log, seat, durations, { from, to, last = false, fade = 0.5 } = {}) {
  const m = seatMarker(log, seat), t = (c) => (c.start - m) / 1000 - MARKER_S;
  const at = (id) => { const c = log.cues.find((x) => x.id === id); if (!c) throw new Error(`--cut: no cue "${id}" in the cue log`); return t(c); };
  const start = from ? Math.max(0, at(from) - fade) : 0;
  const own = log.cues.filter((c) => c.seat === seat);
  const end = to ? at(to) : !last && own.length ? Math.max(...own.map((c) => t(c) + (durations[c.id] ?? 0))) + END_TAIL_S + fade : undefined;
  if (end !== undefined && end <= start) throw new Error(`seat "${seat}" ends before it starts (${end.toFixed(2)} s <= ${start.toFixed(2)} s): check its --cut cues`);
  return { start: +start.toFixed(3), end: end === undefined ? undefined : +end.toFixed(3) };
}

// chapter times on the joined video: seat k starts at (sum of the earlier seats' lengths) - k * fade; inside a seat, marker start + MARKER_S - starts[k] is 0
export function chapterTimes(log, durs, fade = 0.5, starts = []) {
  const seats = seatsOf(log), start = (seat) => { const k = Math.max(0, seats.indexOf(seat)); return durs.slice(0, k).reduce((x, y) => x + y, 0) - k * fade; };
  return (log.chapters ?? []).map((c) => {
    const seat = c.seat ?? seats[0], s = start(seat);
    return { title: c.title, at: Math.max(0, s, s + (c.start - seatMarker(log, seats.length ? seat : undefined)) / 1000 - MARKER_S - (starts[seats.indexOf(seat)] ?? 0)) };
  });
}
export const fmtTime = (s) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`;
export const chapterText = (chapters) => chapters.map((c) => `${fmtTime(c.at)} ${c.title}`).join('\n') + (chapters.length ? '\n' : '');

// one video + its cues -> one narrated mp4 (the whole single-video path)
function renderOne({ dir, video, out, call, log, seat, wavs, dry, exec, mute = [], muteTag }) {
  const cues = cueSeconds(log, seat);
  const meta = call?.replace(/\.[^./]+$/, '.json');
  const m = meta && existsSync(meta) ? JSON.parse(readFileSync(meta, 'utf8')) : null;
  if (m) checkMarker(seatMarker(log, seat), m.t0);
  else if (call) console.error(`warning: no ${meta}, the marker cross-check is skipped`);
  if (muteTag && call && !m) throw new Error(`--mute-tag needs ${meta}`);
  const mutes = call ? normalizeRanges([...mute, ...(muteTag ? rangesFromMeta(m, muteTag) : [])]) : [];
  if (mutes.length) console.log(`muted on the call audio (s): ${mutes.map(([a, b]) => `${a.toFixed(2)}-${b.toFixed(2)}`).join(' ')}`);
  const { clips, duck } = layout(cues, JSON.parse(readFileSync(`${wavs}/durations.json`, 'utf8')), wavs);
  const mixed = `${dir}/narration-mix${seat ? '-' + seat : ''}.wav`;
  const args = mixArgs({ clips, duck, call, out: mixed, mutes });
  if (dry) console.log(['ffmpeg', ...args].join(' '));
  else if (exec('ffmpeg', args, { stdio: 'inherit' }).status !== 0) throw new Error('ffmpeg mix failed');
  mux([video, mixed, out, '--crf', '30', '--abr', '16k', '--fps', '10', ...(dry ? ['--offset', '0', '--dry-run'] : [])], { run: exec }); // a dry run has no video to detect the marker in
}

const probeSeconds = (file, exec, entry = 'format=duration', stream = []) => Number(exec('ffprobe', ['-v', 'error', ...stream, '-show_entries', entry, '-of', 'csv=p=0', file], { encoding: 'utf8' }).stdout);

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
    else if (a === '--dry-run') o.dry = true;
    else pos.push(a);
  }
  if (pos.length !== (seatArgs.length ? 2 : 3)) throw new Error('usage: demo_narrated_mux.mjs DIR video.webm out.mp4 [--call call-audio.webm] [--cues cues.json] [--wavs DIR] [--dry-run]\n   or: demo_narrated_mux.mjs DIR out.mp4 --seat name=video.webm[,call.webm]... [--fade S]');
  const dir = pos[0], wavs = o.wavs ?? `${dir}/narration`;
  const log = parseCueLog(readFileSync(o.cues ?? `${dir}/cues.json`, 'utf8'));
  if (!seatArgs.length) return renderOne({ dir, video: pos[1], out: pos[2], call: o.call, log, wavs, dry: o.dry, exec, mute: o.mute, muteTag: o.muteTag });
  const out = pos[1], fade = o.fade ?? 0.5, files = new Map(seatArgs.map((s) => { const [name, rest = ''] = s.split('='), [video, call] = rest.split(','); return [name, { video, call }]; }));
  const seats = seatsOf(log);
  if (!seats.length || seats.length !== files.size || seats.some((s) => !files.get(s)?.video)) throw new Error(`--seat must name every seat in the cue log, in any order: ${seats.join(', ') || '(the log has no markers)'}`);
  const cuts = new Map((o.cut ?? []).map((s) => {
    const m = /^([^=]+)=([^.]*)\.\.([^.]*)$/.exec(s);
    if (!m) throw new Error(`--cut wants seat=FROM..TO (cue ids, either may be empty), got "${s}"`);
    if (!files.has(m[1])) throw new Error(`--cut names seat "${m[1]}", which is not a --seat`);
    return [m[1], { from: m[2] || undefined, to: m[3] || undefined }];
  }));
  const durations = JSON.parse(readFileSync(`${wavs}/durations.json`, 'utf8'));
  const wins = seats.map((seat, i) => seatWindow(log, seat, durations, { ...cuts.get(seat), last: i === seats.length - 1, fade }));
  const parts = seats.map((seat) => { const part = `${dir}/seat-${seat}.mp4`; renderOne({ dir, ...files.get(seat), out: part, log, seat, wavs, dry: o.dry, exec, mute: o.mute, muteTag: o.muteTag }); return part; });
  const full = parts.map((p) => (o.dry ? 0 : probeSeconds(p, exec)));
  const vdurs = parts.map((p) => (o.dry ? 0 : probeSeconds(p, exec, 'stream=duration', ['-select_streams', 'v'])));
  // a dry run has no part to probe: an open-ended window is 0 s long there, as before
  const durs = wins.map((w, i) => (o.dry ? (w.end ?? w.start) : Math.min(w.end ?? full[i], full[i])) - w.start);
  const starts = wins.map((w, i) => (w.start > 0 || (w.end !== undefined && (o.dry || w.end < full[i])) ? w.start : undefined));
  const args = joinArgs({ parts, durs, vdurs: o.dry ? [] : vdurs, starts, fade, out });
  if (o.dry) console.log(['ffmpeg', ...args].join(' '));
  else if (exec('ffmpeg', args, { stdio: 'inherit' }).status !== 0) throw new Error('ffmpeg join failed');
  const text = chapterText(chapterTimes(log, durs, fade, starts));
  if (!o.dry) writeFileSync(`${dir}/chapters.txt`, text);
  console.log(text);
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? '').href) {
  try { run(process.argv.slice(2)); } catch (e) { console.error(e.message); process.exit(1); }
}
