// Optional publish route: a self-contained dist/ with the MP4s copied to dist/media/<slug>/.
// Checks sizes and scans dist's text. Pushes nothing. Run after player:build.
import { copyFileSync, mkdirSync, readdirSync, readFileSync, rmSync, statSync, writeFileSync } from 'node:fs';
import { extname, join, relative, resolve } from 'node:path';
import { buildManifest, ffprobeDuration, indexHtml, manifestScript } from './build-manifest.ts';
import { loadSecrets, repoRoots, report, scanText } from './publish-check.ts';

export const MAX_TOTAL = 900 * 1024 * 1024;
export const MAX_FILE = 90 * 1024 * 1024;

export function sizeProblems(files: { path: string; size: number }[]): string[] {
  const out = files.filter((f) => f.size > MAX_FILE).map((f) => `${f.path}: ${mb(f.size)}, over the 90 MB per-file limit`);
  const total = files.reduce((a, f) => a + f.size, 0);
  if (total > MAX_TOTAL) out.push(`dist total ${mb(total)}, over the 900 MB limit`);
  return out;
}

const mb = (n: number) => `${(n / 1024 / 1024).toFixed(1)} MB`;

function walk(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((e) => (e.isDirectory() ? walk(join(dir, e.name)) : [join(dir, e.name)]));
}

if (import.meta.main) {
  const playerDir = resolve(import.meta.dirname, '..');
  const demosDir = resolve(playerDir, '..');
  const dist = join(playerDir, 'dist');
  const { manifest } = buildManifest(demosDir, ffprobeDuration, 'media/');

  rmSync(dist, { recursive: true, force: true });
  mkdirSync(join(dist, 'assets'), { recursive: true });
  writeFileSync(join(dist, 'index.html'), indexHtml('assets'));
  writeFileSync(join(dist, 'assets/manifest.js'), manifestScript(manifest));
  for (const f of ['app.js', 'app.css']) copyFileSync(join(playerDir, 'assets', f), join(dist, 'assets', f));
  for (const d of manifest.demos) {
    if (!d.video) continue;
    mkdirSync(join(dist, 'media', d.slug), { recursive: true });
    copyFileSync(join(demosDir, d.slug, `${d.slug}-demo.mp4`), join(dist, d.video));
  }

  const files = walk(dist).map((p) => ({ path: relative(playerDir, p), size: statSync(p).size }));
  const secrets = loadSecrets(repoRoots(resolve(demosDir, '..')));
  const findings = files.filter((f) => ['.html', '.js', '.css'].includes(extname(f.path)))
    .flatMap((f) => scanText(f.path, readFileSync(join(playerDir, f.path), 'utf8'), secrets));
  const problems = sizeProblems(files);
  const total = files.reduce((a, f) => a + f.size, 0);
  console.log(`dist: ${files.length} files, ${mb(total)}, ${manifest.demos.filter((d) => d.video).length} videos copied`);
  if (findings.length > 0) console.error(`Pre-publish scan of dist failed. Matches are not printed:\n${report(findings)}`);
  if (problems.length > 0) console.error(`Size limits:\n  ${problems.join('\n  ')}`);
  if (findings.length > 0 || problems.length > 0) process.exit(1);
}
