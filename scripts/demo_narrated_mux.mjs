// Lays the narrator clips on one track at the logged cue times, ducks any recorded call audio under them, then muxes it with the screen
// recording (sync by the black marker, see e2e/demo/mux.mjs) into one small MP4: fps 10, crf 30, Opus 16k.
// Usage: node scripts/demo_narrated_mux.mjs DIR video.webm out.mp4 [--call call-audio.webm] [--cues cues.json] [--wavs DIR/narration] [--dry-run]
// DIR is the case dir ($DEMO_OUT/<id>): it holds cues.json (written by the spec) and narration/<line id>.wav + durations.json (scripts/demo_narration.sh).
import { spawnSync } from 'node:child_process';
import { readFileSync, existsSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
import { parseCueLog, cueSeconds } from '../e2e/demo/narrate.mjs';
import { normalizeRanges, main as mux } from '../e2e/demo/mux.mjs';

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

// ffmpeg filter_complex: clips delayed to their cue (mono, 48 kHz), the call audio (if any) turned down inside `duck`, all summed
export function mixFilter(clips, duck, hasCall) {
  const parts = [], labels = [];
  if (hasCall) {
    const vol = duck.map(([a, b]) => `volume=${DUCK}:enable='between(t,${+a.toFixed(3)},${+b.toFixed(3)})'`);
    parts.push(`[0:a]aresample=${rate},aformat=channel_layouts=mono${vol.length ? ',' + vol.join(',') : ''}[call]`);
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

export const mixArgs = ({ clips, duck, call, out }) => ['-y', '-hide_banner', ...(call ? ['-i', call] : []), ...clips.flatMap((c) => ['-i', c.file]),
  '-filter_complex', mixFilter(clips, duck, !!call), '-map', '[out]', '-c:a', 'pcm_s16le', out];

export function run(argv, { exec = spawnSync } = {}) {
  const pos = [], o = {};
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === '--call') o.call = argv[++i];
    else if (a === '--cues') o.cues = argv[++i];
    else if (a === '--wavs') o.wavs = argv[++i];
    else if (a === '--dry-run') o.dry = true;
    else pos.push(a);
  }
  if (pos.length !== 3) throw new Error('usage: demo_narrated_mux.mjs DIR video.webm out.mp4 [--call call-audio.webm] [--cues cues.json] [--wavs DIR] [--dry-run]');
  const [dir, video, out] = pos, wavs = o.wavs ?? `${dir}/narration`;
  const log = parseCueLog(readFileSync(o.cues ?? `${dir}/cues.json`, 'utf8')), cues = cueSeconds(log);
  const meta = o.call?.replace(/\.[^./]+$/, '.json');
  if (meta && existsSync(meta)) checkMarker(log.marker, JSON.parse(readFileSync(meta, 'utf8')).t0);
  else if (o.call) console.error(`warning: no ${meta}, the marker cross-check is skipped`);
  const { clips, duck } = layout(cues, JSON.parse(readFileSync(`${wavs}/durations.json`, 'utf8')), wavs);
  const mixed = `${dir}/narration-mix.wav`;
  const args = mixArgs({ clips, duck, call: o.call, out: mixed });
  if (o.dry) console.log(['ffmpeg', ...args].join(' '));
  else if (exec('ffmpeg', args, { stdio: 'inherit' }).status !== 0) throw new Error('ffmpeg mix failed');
  mux([video, mixed, out, '--crf', '30', '--abr', '16k', '--fps', '10', ...(o.dry ? ['--dry-run'] : [])], { run: exec });
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? '').href) {
  try { run(process.argv.slice(2)); } catch (e) { console.error(e.message); process.exit(1); }
}
