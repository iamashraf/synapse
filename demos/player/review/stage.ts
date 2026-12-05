// Stages a candidate take for review: copies it to results/review/<slug>/take-<n>.mp4 and writes take-<n>.json.
// Run from anywhere: node demos/player/review/stage.ts <slug> <video.mp4> [--spec-commit <sha>]
import { execFileSync, spawnSync } from 'node:child_process';
import { copyFileSync, existsSync, mkdirSync, readdirSync, readFileSync, statSync, writeFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { ffprobeDuration } from '../scripts/build-manifest.ts';
import { captionCues, parseNarration, type NarrationLine } from '../scripts/manifest-lib.ts';
import { reviewDir, sha256File, SLUG, takeMp4, type TakeInfo } from './store.ts';

/** Integrated loudness in LUFS from ffmpeg's ebur128 filter, or null without ffmpeg. */
export function loudness(file: string): number | null {
  // ffmpeg prints the ebur128 summary on stderr.
  const r = spawnSync('ffmpeg', ['-hide_banner', '-nostats', '-i', file, '-af', 'ebur128', '-f', 'null', '-'], { encoding: 'utf8', maxBuffer: 64 * 1024 * 1024 });
  return r.error ? null : parseLufs(r.stderr);
}

function parseLufs(log: string): number | null {
  const m = [...log.matchAll(/I:\s+(-?\d+(?:\.\d+)?) LUFS/g)].at(-1);
  return m?.[1] ? Number(m[1]) : null;
}

/** The lines the take really spoke, each at its time on the video, from the mux's schedule.json next to it. Without one: every line. */
function spokenLines(src: string, lines: NarrationLine[]): NarrationLine[] {
  const file = join(dirname(src), 'schedule.json');
  if (!existsSync(file)) return lines;
  const seats = JSON.parse(readFileSync(file, 'utf8')) as { lines: { id: string; final: number }[] }[];
  const byId = new Map(lines.map((l) => [l.id, l]));
  return seats.flatMap((s) => s.lines).flatMap(({ id, final }) => {
    const line = byId.get(id);
    return line ? [{ ...line, start: final }] : [];
  });
}

export function stageTake(root: string, slug: string, src: string, specCommit: string | null, probe = ffprobeDuration, lufs = loudness): TakeInfo {
  if (!SLUG.test(slug) || !existsSync(join(root, 'demos', slug, 'README.md'))) throw new Error(`no demo folder demos/${slug} with a README.md`);
  if (!existsSync(src)) throw new Error(`no file ${src}`);
  const dir = join(reviewDir(root), slug);
  mkdirSync(dir, { recursive: true });
  const taken = readdirSync(dir).map((f) => /^take-(\d+)\.mp4$/.exec(f)?.[1]).filter(Boolean).map(Number);
  const take = Math.max(0, ...taken) + 1;
  const file = takeMp4(root, slug, take);
  copyFileSync(src, file);
  const duration = probe(file);
  const narration = join(root, 'demos', slug, 'narration.json');
  const lines = existsSync(narration) ? parseNarration(readFileSync(narration, 'utf8')) : [];
  const info: TakeInfo = {
    slug, take, file: `take-${String(take)}.mp4`, size: statSync(file).size, sha256: sha256File(file), duration,
    lufs: lufs(file), specCommit, recordedAt: statSync(src).mtime.toISOString(), captions: captionCues(spokenLines(src, lines), duration).cues,
  };
  writeFileSync(join(dir, `take-${String(take)}.json`), `${JSON.stringify(info, null, 1)}\n`);
  return info;
}

if (import.meta.main) {
  const [slug, src, flag, sha] = process.argv.slice(2);
  if (!slug || !src || (flag && flag !== '--spec-commit')) {
    console.error('usage: node demos/player/review/stage.ts <slug> <video.mp4> [--spec-commit <sha>]');
    process.exit(2);
  }
  const root = resolve(import.meta.dirname, '../../..');
  let commit = sha ?? null;
  if (!commit) try { commit = execFileSync('git', ['rev-parse', 'HEAD'], { cwd: root, encoding: 'utf8' }).trim(); } catch { commit = null; }
  try {
    const t = stageTake(root, slug, resolve(src), commit);
    console.log(`staged results/review/${slug}/${t.file}: ${String(t.size)} bytes, ${String(t.duration ?? '?')} s, ${String(t.lufs ?? '?')} LUFS, sha256 ${t.sha256.slice(0, 12)}`);
  } catch (e) {
    console.error((e as Error).message);
    process.exit(1);
  }
}
