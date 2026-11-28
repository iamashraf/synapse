// Cuts h0 ("Synapse in 90 seconds") from the recorded demos: an edit, not a new take. It reads an edit decision list (EDL),
// takes each clip's time range from demos/<source>/<source>-demo.mp4 (source audio dropped), covers the source caption with
// the h0 caption, adds full cards, lays the h0 narrator clips on at each item's start + lead, and writes one MP4
// (1280x720, fps 10, crf 30, Opus 16k mono: the same settings as scripts/demo_narrated_mux.mjs). Hard cuts, no cross-fades.
// Usage: node scripts/demo_h0_cut.mjs check  [edl.json] [--wavs DIR]   fails until every source MP4 exists, every time is set
//                                                                      and inside its source, and (with clips made) every line fits
//        node scripts/demo_h0_cut.mjs render [edl.json] out.mp4 [--wavs DIR]   runs check first and refuses on any problem
// edl.json defaults to demos/h0-synapse-in-90-seconds/edl.json. Narration lines come from narration.json next to the EDL;
// clips from --wavs, default $DEMO_OUT/h0-synapse-in-90-seconds/narration (scripts/demo_narration.sh h0-synapse-in-90-seconds).
import { spawnSync } from 'node:child_process';
import { existsSync, mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { layout, mixArgs } from './demo_narrated_mux.mjs';
import { parseLines } from '../e2e/demo/narrate.mjs';

export const ID = 'h0-synapse-in-90-seconds';
const REPO = fileURLToPath(new URL('..', import.meta.url));
export const COVER_CHARS = 44; // widest source caption the 560 px cover hides (e2e/demo/h0-frames.mjs)
export const sourceFile = (id, repo = REPO) => join(repo, 'demos', id, `${id}-demo.mp4`);
export const itemSeconds = (it) => (it.kind === 'card' ? it.seconds : isNum(it.start) && isNum(it.end) ? it.end - it.start : NaN);
const isNum = (x) => typeof x === 'number' && Number.isFinite(x);

// Everything wrong with an EDL, as plain sentences; [] means it can render.
// probe(source) -> the source MP4's length in seconds, or null if the file is missing. durations: { line id: seconds } or null (clips not made yet).
// sourceCaptions(source) -> the source demo's caption texts (to check the cover hides them).
export function problems(edl, { lines, probe, durations = null, sourceCaptions = () => [] }) {
  const out = [], items = edl.items ?? [], lead = edl.lead ?? 0.3, quiet = edl.quiet ?? 1.0;
  const ids = lines.map((l) => l.id), used = items.map((i) => i.line).filter(Boolean);
  for (const id of ids) if (used.filter((u) => u === id).length !== 1) out.push(`line "${id}" must be used by exactly one item (used ${used.filter((u) => u === id).length} times)`);
  for (const u of new Set(used)) if (!ids.includes(u)) out.push(`line "${u}" is not in narration.json`);
  const lengths = new Map();
  items.forEach((it, k) => {
    const at = `item ${k + 1} (${it.kind === 'clip' ? `${it.source} at ${it.at_line}` : `card "${it.title}"`})`;
    if (it.kind === 'card') {
      if (!it.title || !isNum(it.seconds) || it.seconds <= 0) out.push(`${at}: a card needs a title and seconds > 0`);
    } else if (it.kind === 'clip') {
      const first = !lengths.has(it.source);
      if (first) lengths.set(it.source, probe(it.source));
      const len = lengths.get(it.source);
      if (len === null && first) out.push(`${at}: no source MP4 ${sourceFile(it.source).replace(REPO, '')} (record and accept ${it.source.split('-')[0]} first)`);
      if (it.start === null || it.end === null) out.push(`${at}: PLACEHOLDER times, set start and end from the accepted take`);
      else if (!isNum(it.start) || !isNum(it.end) || it.start < 0 || it.end <= it.start) out.push(`${at}: start ${it.start} and end ${it.end} must be numbers with 0 <= start < end`);
      else if (len !== null && it.end > len) out.push(`${at}: end ${it.end} s is past the source's ${len.toFixed(2)} s`);
      if (!['top', 'bottom'].includes(it.band)) out.push(`${at}: band must be top or bottom`);
      const wide = sourceCaptions(it.source).filter((c) => c.length > COVER_CHARS);
      if (wide.length) out.push(`${at}: source captions over ${COVER_CHARS} characters would show past the cover: ${wide.join(' | ')}`);
    } else out.push(`item ${k + 1}: kind must be clip or card`);
    const line = lines.find((l) => l.id === it.line);
    if (line && it.caption !== line.caption) out.push(`${at}: caption "${it.caption}" differs from narration.json's "${line.caption}" for line "${it.line}"`);
    if (durations && it.line) {
      const d = durations[it.line];
      if (!isNum(d)) out.push(`${at}: no clip length for line "${it.line}"`);
      else if (isNum(itemSeconds(it)) && lead + d + quiet > itemSeconds(it) + 1e-6) out.push(`${at}: line "${it.line}" needs ${(lead + d + quiet).toFixed(2)} s (lead + clip + quiet), the item has ${itemSeconds(it).toFixed(2)} s`);
    }
  });
  return out;
}

// [{ id, at }] narrator cues on the joined video: each item's line starts `lead` seconds into it
export function cuesOf(edl) {
  let t = 0; const cues = [];
  for (const it of edl.items) { if (it.line) cues.push({ id: it.line, at: +(t + (edl.lead ?? 0.3)).toFixed(3) }); t += itemSeconds(it); }
  return cues;
}
export const totalSeconds = (edl) => edl.items.reduce((s, it) => s + itemSeconds(it), 0);
export const fmt = (s) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`;

// ffmpeg args for the picture plus the mixed narration. caps[k]: item k's caption overlay PNG; cards[k]: card k's full-frame PNG.
export function cutArgs({ edl, caps, cards, mix, out, file = sourceFile }) {
  // fps before trim: the sources are variable frame rate (mpdecimate), so a seek or a trim on the raw frames is off by up to a held frame's length
  const ins = [], f = [], look = 'setpts=PTS-STARTPTS,scale=1280:720,setsar=1,format=yuv420p';
  let n = 0;
  edl.items.forEach((it, k) => {
    if (it.kind === 'card') {
      ins.push('-loop', '1', '-framerate', '10', '-t', String(it.seconds), '-i', cards[k], '-i', caps[k]);
      f.push(`[${n}:v]fps=10,trim=duration=${it.seconds},${look}[c${k}]`);
    } else {
      ins.push('-an', '-i', file(it.source), '-i', caps[k]);
      f.push(`[${n}:v]fps=10,trim=start=${it.start}:end=${it.end},${look}[c${k}]`);
    }
    f.push(`[c${k}][${n + 1}:v]overlay=0:0[s${k}]`);
    n += 2;
  });
  f.push(`${edl.items.map((_, k) => `[s${k}]`).join('')}concat=n=${edl.items.length}:v=1:a=0[v]`);
  f.push(`[${n}:a]aresample=48000,aformat=channel_layouts=mono,apad[a]`);
  return ['-y', '-v', 'error', ...ins, '-i', mix, '-filter_complex', f.join(';'), '-map', '[v]', '-map', '[a]', '-t', totalSeconds(edl).toFixed(3),
    '-c:v', 'libx264', '-preset', 'slow', '-crf', '30', '-pix_fmt', 'yuv420p', '-c:a', 'libopus', '-b:a', '16k', '-ac', '1', '-application', 'voip', '-movflags', '+faststart', out];
}

const probe = (source) => {
  if (!existsSync(sourceFile(source))) return null;
  const r = spawnSync('ffprobe', ['-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', sourceFile(source)], { encoding: 'utf8' });
  if (r.status !== 0) throw new Error(`ffprobe failed on ${sourceFile(source)}: ${r.stderr}`);
  return Number(r.stdout);
};
const sourceCaptions = (source) => {
  const f = join(REPO, 'demos', source, 'narration.json');
  return existsSync(f) ? JSON.parse(readFileSync(f, 'utf8')).map((l) => l.caption ?? '') : [];
};

export async function run(argv) {
  const [cmd, ...rest] = argv, pos = [], o = {};
  for (let i = 0; i < rest.length; i++) { if (rest[i] === '--wavs') o.wavs = rest[++i]; else pos.push(rest[i]); }
  if (!['check', 'render'].includes(cmd)) throw new Error('usage: demo_h0_cut.mjs check [edl.json] [--wavs DIR] | render [edl.json] out.mp4 [--wavs DIR]');
  const edlFile = pos.length > (cmd === 'render' ? 1 : 0) ? pos[0] : join(REPO, 'demos', ID, 'edl.json');
  const out = cmd === 'render' ? pos.at(-1) : null;
  if (cmd === 'render' && !out?.endsWith('.mp4')) throw new Error('render needs an out.mp4');
  const edl = JSON.parse(readFileSync(edlFile, 'utf8'));
  const lines = parseLines(readFileSync(join(dirname(edlFile), 'narration.json'), 'utf8'));
  const wavs = o.wavs ?? join(process.env.DEMO_OUT ?? join(REPO, 'results', 'demo-out'), edl.id ?? ID, 'narration');
  const dfile = join(wavs, 'durations.json'), durations = existsSync(dfile) ? JSON.parse(readFileSync(dfile, 'utf8')) : null;
  const ps = problems(edl, { lines, probe, durations, sourceCaptions });
  if (!durations) ps.push(`no ${dfile}: run scripts/demo_narration.sh ${edl.id ?? ID} (needed to render, and to check that each line fits its item)`);
  const words = lines.reduce((s, l) => s + l.text.split(/\s+/).length, 0);
  console.log(`${edl.items.length} items, ${lines.length} lines, ${words} words${edl.items.every((it) => isNum(itemSeconds(it))) ? `, ${totalSeconds(edl).toFixed(1)} s` : ''}`);
  if (ps.length) { console.log(ps.map((p) => `- ${p}`).join('\n')); return 1; }
  console.log('ok');
  if (cmd === 'check') return 0;
  const { renderFrames } = await import('../e2e/demo/h0-frames.mjs');
  const tmp = mkdtempSync(join(tmpdir(), 'h0-cut-'));
  try {
    const caps = edl.items.map((_, k) => join(tmp, `cap${k}.png`)), cards = edl.items.map((_, k) => join(tmp, `card${k}.png`));
    await renderFrames([
      ...edl.items.map((it, k) => ({ file: caps[k], caption: { text: it.caption ?? '', band: it.band ?? 'top' } })),
      ...edl.items.flatMap((it, k) => (it.kind === 'card' ? [{ file: cards[k], card: { title: it.title, subtitle: it.subtitle, kicker: it.kicker, tag: it.tag } }] : [])),
    ]);
    const { clips, duck } = layout(cuesOf(edl), durations, wavs);
    const mix = join(tmp, 'narration-mix.wav');
    if (spawnSync('ffmpeg', ['-v', 'error', ...mixArgs({ clips, duck, out: mix })], { stdio: 'inherit' }).status !== 0) throw new Error('ffmpeg mix failed');
    if (spawnSync('ffmpeg', cutArgs({ edl, caps, cards, mix, out }), { stdio: 'inherit' }).status !== 0) throw new Error('ffmpeg cut failed');
  } finally { rmSync(tmp, { recursive: true, force: true }); }
  const got = Number(spawnSync('ffprobe', ['-v', 'error', '-count_frames', '-select_streams', 'v', '-show_entries', 'stream=nb_read_frames', '-of', 'csv=p=0', out], { encoding: 'utf8' }).stdout);
  const want = Math.round(totalSeconds(edl) * 10);
  if (Math.abs(got - want) > 1) throw new Error(`${out} has ${got} frames, expected ${want}: a segment came out the wrong length`);
  let t = 0;
  for (const it of edl.items) { console.log(`${fmt(t)} ${it.kind === 'card' ? `card: ${it.title}` : `${it.source} ${it.start}-${it.end}`} (${it.line})`); t += itemSeconds(it); }
  console.log(`wrote ${out}`);
  return 0;
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? '').href) {
  run(process.argv.slice(2)).then((c) => process.exit(c), (e) => { console.error(e.message); process.exit(1); });
}
