// Muxes a demo screen recording (.webm, no audio) with the page-recorded call audio into a small MP4, optionally muting time ranges.
// CLI (via scripts/demo_mux.sh): mux.mjs video.webm call-audio.webm out.mp4 [--mute A-B]... [--meta call-audio.json --mute-tag id] [--pad 0.3] [--offset S] [--crf N] [--fps N] [--hold H:D]... [--aac] [--dry-run]
// A-B are seconds on the AUDIO recording's clock (0 = the sync marker). Audio is encoded with demos/narration.lock.json (Opus; --aac picks its AAC fallback).
// --hold H:D (needs --fps) freezes the video frame at H s after the marker for D s and shifts the rest; the audio must already carry the same delay.
// Pure helpers are exported for tests.
import { spawnSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
import { encodeArgs } from './narration-lock.mjs';
import { FRAME_BAR } from './frame.mjs'; // the marker is black only below the browser frame bar: the blackdetect looks at the content part

// first black stretch of 0.5..0.8 s (the 0.6 s marker; a shorter run is the page-load black) in `ffmpeg -vf blackdetect` stderr: the sync marker the mixer shows when its recorder starts
export function parseBlack(stderr) {
  for (const m of stderr.matchAll(/black_start:([\d.]+)\s+black_end:([\d.]+)\s+black_duration:([\d.]+)/g)) {
    const [start, end, dur] = [m[1], m[2], m[3]].map(Number);
    if (dur >= 0.5 && dur <= 0.8) return { start, end };
  }
  return null;
}

// "A-B" seconds -> [A, B]
export function parseRange(s) {
  const m = /^(\d+(?:\.\d+)?)-(\d+(?:\.\d+)?)$/.exec(s);
  if (!m || +m[2] <= +m[1]) throw new Error(`bad mute range "${s}", want A-B seconds with B > A`);
  return [+m[1], +m[2]];
}

// ranges from the recorder's meta ({ t0, says: [{ tag, start, end }] }, epoch ms) for one tag, in seconds from t0
export function rangesFromMeta(meta, tag) {
  return meta.says.filter((s) => s.tag === tag).map((s) => [(s.start - meta.t0) / 1000, (s.end - meta.t0) / 1000]);
}

// "H:D" seconds -> [H, D]
export function parseHold(s) {
  const m = /^(\d+(?:\.\d+)?):(\d+(?:\.\d+)?)$/.exec(s);
  if (!m) throw new Error(`bad hold "${s}", want H:D seconds`);
  return [+m[1], +m[2]];
}

// pad each range, clamp at 0, sort, merge overlaps
export function normalizeRanges(ranges, pad = 0.3) {
  const out = [];
  for (const [a, b] of [...ranges].map(([a, b]) => [Math.max(0, a - pad), b + pad]).sort((x, y) => x[0] - y[0])) {
    if (out.length && a <= out.at(-1)[1]) out.at(-1)[1] = Math.max(out.at(-1)[1], b);
    else out.push([a, b]);
  }
  return out;
}

// ffmpeg audio filter that silences the ranges. The audio input carries -itsoffset, so its timestamps are shifted by `offset`.
export const muteFilter = (ranges, offset = 0) =>
  ranges.map(([a, b]) => `volume=0:enable='between(t,${+(a + offset).toFixed(3)},${+(b + offset).toFixed(3)})'`).join(',');

// video filter graph that holds the frame at each hold point [h, d] (marker clock; the video clock is h + offset) for d s: trim + tpad clone + concat
export function holdFilter(holds, offset, fps) {
  if (!fps) throw new Error('--hold needs --fps (tpad clones frames at a fixed rate)');
  const at = holds.map(([h]) => +(h + offset).toFixed(3)), n = holds.length + 1, parts = [`[0:v]fps=${fps},split=${n}${at.map((_, i) => `[s${i}]`).join('')}[s${n - 1}]`];
  for (let i = 0; i < n; i++) {
    const cut = [i ? `start=${at[i - 1]}` : '', i < n - 1 ? `end=${at[i]}` : ''].filter(Boolean).join(':');
    parts.push(`[s${i}]trim=${cut},setpts=PTS-STARTPTS${i < n - 1 ? `,tpad=stop_mode=clone:stop_duration=${+holds[i][1].toFixed(3)}` : ''}[p${i}]`);
  }
  parts.push(`${[...Array(n).keys()].map((i) => `[p${i}]`).join('')}concat=n=${n}:v=1:a=0,mpdecimate[v]`);
  return parts.join(';');
}

// the full ffmpeg argument list. `trim` cuts the sync marker off the start of the output (video and audio together).
export function muxArgs({ video, audio, out, offset, trim = 0, mutes = [], aac = false, crf = 26, fps = 0, holds = [] }) {
  return ['-y', '-hide_banner', '-i', video, '-itsoffset', String(offset), '-i', audio,
    ...(holds.length ? ['-filter_complex', holdFilter(holds, offset, fps), '-map', '[v]'] : ['-map', '0:v', '-vf', fps ? `fps=${fps},mpdecimate` : 'mpdecimate']), '-map', '1:a', '-fps_mode', 'vfr',
    ...(mutes.length ? ['-af', muteFilter(mutes, offset)] : []),
    ...(trim ? ['-ss', String(trim)] : []),
    '-c:v', 'libx264', '-preset', 'slow', '-crf', String(crf), '-pix_fmt', 'yuv420p',
    ...encodeArgs(undefined, aac),
    '-movflags', '+faststart', out];
}

export function main(argv, { run = spawnSync } = {}) {
  const pos = [], mutes = [], o = { pad: 0.3 };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === '--mute') mutes.push(parseRange(argv[++i]));
    else if (a === '--meta') o.meta = argv[++i];
    else if (a === '--mute-tag') o.tag = argv[++i];
    else if (a === '--pad') o.pad = Number(argv[++i]);
    else if (a === '--offset') o.offset = Number(argv[++i]);
    else if (a === '--crf') o.crf = Number(argv[++i]);
    else if (a === '--hold') (o.holds ??= []).push(parseHold(argv[++i]));
    else if (a === '--fps') o.fps = Number(argv[++i]);
    else if (a === '--aac') o.aac = true;
    else if (a === '--dry-run') o.dry = true;
    else pos.push(a);
  }
  if (pos.length !== 3) throw new Error('usage: demo_mux.sh video.webm call-audio.webm out.mp4 [--mute A-B]... [--meta call-audio.json --mute-tag id] [--pad S] [--offset S] [--fps N --hold H:D]... [--aac] [--dry-run]');
  const [video, audio, out] = pos;
  if (o.tag) mutes.push(...rangesFromMeta(JSON.parse(readFileSync(o.meta, 'utf8')), o.tag));
  let offset = o.offset, trim = 0;
  if (offset === undefined) {
    const r = run('ffmpeg', ['-hide_banner', '-i', video, '-vf', `crop=iw:ih-${FRAME_BAR}:0:${FRAME_BAR},blackdetect=d=0.1:pix_th=0.10`, '-an', '-f', 'null', '-'], { encoding: 'utf8' });
    const black = parseBlack(r.stderr ?? '');
    if (!black) throw new Error('no sync marker (a 0.5..0.8 s black frame run) found in the video; pass --offset S');
    ({ start: offset, end: trim } = black);
  }
  const args = muxArgs({ video, audio, out, offset, trim, mutes: normalizeRanges(mutes, o.pad), aac: o.aac, crf: o.crf, fps: o.fps, holds: o.holds });
  if (o.dry) { console.log(['ffmpeg', ...args].join(' ')); return args; }
  const r = run('ffmpeg', args, { stdio: 'inherit' });
  if (r.status !== 0) throw new Error(`ffmpeg exited ${r.status}`);
  return args;
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? '').href) {
  try { main(process.argv.slice(2)); } catch (e) { console.error(e.message); process.exit(1); }
}
