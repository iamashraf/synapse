// Hashes of what demos/index.html is built from, so a guard can tell when the committed page is stale.
// scripts/check_demo_assets.py computes the same two hashes in Python: keep them in step.
import { createHash } from 'node:crypto';
import { existsSync, readdirSync, readFileSync } from 'node:fs';
import { join, relative } from 'node:path';

export const SKIP = new Set(['player', 'xx-template']);

/** Demo folders: a valid id, not skipped, with a README.md. */
export function demoSlugs(demosDir: string): string[] {
  return readdirSync(demosDir, { withFileTypes: true })
    .filter((e) => e.isDirectory() && !SKIP.has(e.name) && /^[a-z0-9][a-z0-9-]*$/.test(e.name) && existsSync(join(demosDir, e.name, 'README.md')))
    .map((e) => e.name)
    .sort();
}

/** sha256 over "<path from repo root> <sha256 of the file>\n" lines, in the given order. */
export function hashFiles(repoRoot: string, files: string[]): string {
  const h = createHash('sha256');
  for (const f of files) h.update(`${relative(repoRoot, f)} ${createHash('sha256').update(readFileSync(f)).digest('hex')}\n`);
  return h.digest('hex');
}

/** demo.md, then per demo (sorted): README.md, GUIDE.md, narration.json and the MP4, each if present. */
export function inputFiles(demosDir: string): string[] {
  const out = [join(demosDir, 'demo.md')];
  for (const s of demoSlugs(demosDir)) {
    for (const f of ['README.md', 'GUIDE.md', 'narration.json', `${s}-demo.mp4`]) {
      const p = join(demosDir, s, f);
      if (existsSync(p)) out.push(p);
    }
  }
  return out;
}

/** The player's own code: src/ and scripts/ (sorted, recursive, tests left out), vite.config.ts and package-lock.json. */
export function sourceFiles(playerDir: string): string[] {
  const walk = (d: string): string[] => readdirSync(d, { withFileTypes: true })
    .sort((a, b) => (a.name < b.name ? -1 : a.name > b.name ? 1 : 0))
    .flatMap((e) => (e.isDirectory() ? walk(join(d, e.name)) : e.isFile() && !/\.test\.tsx?$/.test(e.name) ? [join(d, e.name)] : []));
  return [...walk(join(playerDir, 'src')), ...walk(join(playerDir, 'scripts')), join(playerDir, 'vite.config.ts'), join(playerDir, 'package-lock.json')];
}
