// Splits screen recordings that hold several seats (each begins with the 0.6 s black sync marker) and runs the narrated mux.
// Usage: node scripts/demo_split_seats.mjs <case dir> [videos=admin,staff] [seat with its own video=customer] [seat cut from <videos> that also has call-audio.webm]
// Reads <dir>/cues.json (markers), <dir>/<videos>.webm in marker order, <dir>/<other>.webm with <dir>/call-audio.webm; writes <dir>/<id>-demo.mp4.
import { spawnSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { basename, resolve } from 'node:path';
import { FRAME_BAR } from '../e2e/demo/frame.mjs'; // the marker is black only below the browser frame bar

const [dir, videos = 'admin,staff', other = 'customer', callSeat = ''] = process.argv.slice(2);
const run = (cmd, args) => spawnSync(cmd, args, { encoding: 'utf8', maxBuffer: 1 << 28 });
const log = JSON.parse(readFileSync(`${dir}/cues.json`, 'utf8'));
const seats = Object.entries(log.markers).sort((a, b) => a[1] - b[1]).map(([s]) => s);
const mine = seats.filter((s) => s !== other);
const markers = videos.split(',').flatMap((v) => {
  const out = run('ffmpeg', ['-hide_banner', '-i', `${dir}/${v}.webm`, '-vf', `crop=iw:ih-${FRAME_BAR}:0:${FRAME_BAR},blackdetect=d=0.4:pix_th=0.05`, '-an', '-f', 'null', '-']).stderr;
  return [...out.matchAll(/black_start:([\d.]+)\s+black_end:([\d.]+)\s+black_duration:([\d.]+)/g)]
    .map((m) => ({ video: v, at: Number(m[1]), dur: Number(m[3]) })).filter((m) => m.dur >= 0.5 && m.dur <= 0.8);
});
if (markers.length !== mine.length) throw new Error(`found ${markers.length} markers in ${videos}, expected ${mine.length}`);
const args = ['scripts/demo_narrated_mux.mjs', dir, `${dir}/${basename(resolve(dir))}-demo.mp4`];
for (const s of seats) {
  if (s === other) { args.push('--seat', `${s}=${dir}/${other}.webm,${dir}/call-audio.webm`); continue; }
  const part = `${dir}/${s}.part.webm`;
  const m = markers[mine.indexOf(s)];
  // a part ends at the next seat's marker in the same video: re-encoding to the end of a long video made every part as long as the rest of it
  const next = markers.find((x) => x.video === m.video && x.at > m.at);
  const cut = run('ffmpeg', ['-y', '-loglevel', 'error', '-ss', String(Math.max(0, m.at - 0.05)), ...(next ? ['-t', String(next.at - m.at + 0.05)] : []), '-i', `${dir}/${m.video}.webm`,
    '-c:v', 'libvpx', '-b:v', '3M', '-deadline', 'realtime', '-cpu-used', '4', '-an', part]);
  if (cut.status !== 0) throw new Error(cut.stderr);
  args.push('--seat', `${s}=${part}${s === callSeat ? `,${dir}/call-audio.webm` : ''}`);
}
process.exit(spawnSync('node', args, { stdio: 'inherit' }).status ?? 1);
