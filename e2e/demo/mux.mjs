// Muxes a demo screen recording (.webm, no audio) with the page-recorded call audio into a small MP4, optionally muting time ranges.
// CLI (via scripts/demo_mux.sh): mux.mjs video.webm call-audio.webm out.mp4 [--mute A-B]... [--meta call-audio.json --mute-tag id] [--pad 0.3] [--offset S] [--crf N] [--abr 16k] [--fps N] [--aac] [--dry-run]
// A-B are seconds on the AUDIO recording's clock (0 = the sync marker). Pure helpers are exported for tests.
import { spawnSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';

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

// the full ffmpeg argument list. `trim` cuts the sync marker off the start of the output (video and audio together).
export function muxArgs({ video, audio, out, offset, trim = 0, mutes = [], aac = false, crf = 26, abr = '32k', fps = 0 }) {
  return ['-y', '-hide_banner', '-i', video, '-itsoffset', String(offset), '-i', audio, '-map', '0:v', '-map', '1:a',
    '-vf', fps ? `fps=${fps},mpdecimate` : 'mpdecimate', '-fps_mode', 'vfr',
    ...(mutes.length ? ['-af', muteFilter(mutes, offset)] : []),
    ...(trim ? ['-ss', String(trim)] : []),
    '-c:v', 'libx264', '-preset', 'slow', '-crf', String(crf), '-pix_fmt', 'yuv420p',
    ...(aac ? ['-c:a', 'aac', '-b:a', '48k'] : ['-c:a', 'libopus', '-b:a', abr, '-ac', '1', '-application', 'voip']),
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
    else if (a === '--abr') o.abr = argv[++i];
    else if (a === '--fps') o.fps = Number(argv[++i]);
    else if (a === '--aac') o.aac = true;
    else if (a === '--dry-run') o.dry = true;
    else pos.push(a);
  }
  if (pos.length !== 3) throw new Error('usage: demo_mux.sh video.webm call-audio.webm out.mp4 [--mute A-B]... [--meta call-audio.json --mute-tag id] [--pad S] [--offset S] [--aac] [--dry-run]');
  const [video, audio, out] = pos;
  if (o.tag) mutes.push(...rangesFromMeta(JSON.parse(readFileSync(o.meta, 'utf8')), o.tag));
  let offset = o.offset, trim = 0;
  if (offset === undefined) {
    const r = run('ffmpeg', ['-hide_banner', '-i', video, '-vf', 'blackdetect=d=0.1:pix_th=0.10', '-an', '-f', 'null', '-'], { encoding: 'utf8' });
    const black = parseBlack(r.stderr ?? '');
    if (!black) throw new Error('no sync marker (a 0.5..0.8 s black frame run) found in the video; pass --offset S');
    ({ start: offset, end: trim } = black);
  }
  const args = muxArgs({ video, audio, out, offset, trim, mutes: normalizeRanges(mutes, o.pad), aac: o.aac, crf: o.crf, abr: o.abr, fps: o.fps });
  if (o.dry) { console.log(['ffmpeg', ...args].join(' ')); return args; }
  const r = run('ffmpeg', args, { stdio: 'inherit' });
  if (r.status !== 0) throw new Error(`ffmpeg exited ${r.status}`);
  return args;
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? '').href) {
  try { main(process.argv.slice(2)); } catch (e) { console.error(e.message); process.exit(1); }
}
