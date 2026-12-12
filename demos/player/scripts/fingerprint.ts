// Hashes of what demos/index.html is built from, so a guard can tell when the committed page is stale.
// scripts/check_demo_assets.py computes the same two hashes in Python: keep them in step.
import { createHash } from 'node:crypto';
import { readdirSync, readFileSync } from 'node:fs';
import { join, relative } from 'node:path';

/** A demo video's file name: lowercase words joined by dashes, .mp4. */
export const VIDEO = /^[a-z0-9][a-z0-9-]*\.mp4$/;

/** The demo videos: demos/<name>.mp4, sorted by name. Folders and other files are not demos. */
export function videoFiles(demosDir: string): string[] {
  return readdirSync(demosDir, { withFileTypes: true })
    .filter((e) => e.isFile() && VIDEO.test(e.name))
    .map((e) => e.name)
    .sort();
}

/** sha256 over "<path from repo root> <sha256 of the file>\n" lines, in the given order. */
export function hashFiles(repoRoot: string, files: string[]): string {
  const h = createHash('sha256');
  for (const f of files) h.update(`${relative(repoRoot, f)} ${createHash('sha256').update(readFileSync(f)).digest('hex')}\n`);
  return h.digest('hex');
}

/** The manifest's only inputs: the demo videos. */
export function inputFiles(demosDir: string): string[] {
  return videoFiles(demosDir).map((f) => join(demosDir, f));
}

/** The player's own code: src/ and scripts/ (sorted, recursive, tests left out), vite.config.ts and package-lock.json. */
export function sourceFiles(playerDir: string): string[] {
  const walk = (d: string): string[] => readdirSync(d, { withFileTypes: true })
    .sort((a, b) => (a.name < b.name ? -1 : a.name > b.name ? 1 : 0))
    .flatMap((e) => (e.isDirectory() ? walk(join(d, e.name)) : e.isFile() && !/\.test\.tsx?$/.test(e.name) ? [join(d, e.name)] : []));
  return [...walk(join(playerDir, 'src')), ...walk(join(playerDir, 'scripts')), join(playerDir, 'vite.config.ts'), join(playerDir, 'package-lock.json')];
}
