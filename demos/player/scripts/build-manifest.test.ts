import { mkdirSync, mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import type { Manifest } from '../src/types.ts';
import { buildManifest, indexHtml, manifestScript } from './build-manifest.ts';
import { hashFiles, sourceFiles } from './fingerprint.ts';

describe('buildManifest on a small demos folder', () => {
  const dir = mkdtempSync(join(tmpdir(), 'demos-'));
  for (const s of ['player', 'old-demo']) mkdirSync(join(dir, s));
  writeFileSync(join(dir, 'build-a-tool.mp4'), 'not really a video');
  writeFileSync(join(dir, 'a-first-look.mp4'), 'v');
  writeFileSync(join(dir, 'Bad_Name.mp4'), 'v');
  writeFileSync(join(dir, 'notes.md'), '# local');
  writeFileSync(join(dir, 'old-demo/old-demo-demo.mp4'), 'v');

  it('lists only demos/<name>.mp4, by name, with a title from the file name and no duration without ffprobe', () => {
    const { demos } = buildManifest(dir, () => null);
    expect(demos).toEqual([{ file: 'a-first-look.mp4', title: 'A first look' }, { file: 'build-a-tool.mp4', title: 'Build a tool' }]);
  });
  it('keeps the ffprobe duration and prefixes media paths for dist/', () => {
    expect(buildManifest(dir, () => 12.5, 'media/').demos[1]).toEqual({ file: 'media/build-a-tool.mp4', title: 'Build a tool', duration: 12.5 });
  });
  it('changes the inputs hash when a video changes', () => {
    const before = buildManifest(dir, () => null).inputs;
    writeFileSync(join(dir, 'a-first-look.mp4'), 'v2');
    expect(buildManifest(dir, () => null).inputs).not.toBe(before);
  });
});

// Guard: the committed demos/index.html and its assets must match demos/*.mp4 and the player's source.
describe('committed demos/index.html is up to date (if this fails: node demos/player/scripts/build-manifest.ts for video changes, npm run player:build for player source changes)', () => {
  const playerDir = resolve(import.meta.dirname, '..');
  const demosDir = resolve(playerDir, '..');
  const js = readFileSync(join(playerDir, 'assets/manifest.js'), 'utf8');
  const committed = JSON.parse(js.slice(js.indexOf('{'), js.lastIndexOf('}') + 1)) as Manifest;

  it('manifest.js matches a fresh build from demos/*.mp4', () => {
    // Durations come from ffprobe where the build ran; reuse them so this check needs no ffprobe.
    const durations = new Map(committed.demos.map((d) => [d.file, d.duration ?? null]));
    const manifest = buildManifest(demosDir, (f) => durations.get(f.split('/').at(-1) ?? '') ?? null);
    expect(manifest.inputs).toBe(committed.inputs);
    expect(manifestScript(manifest)).toBe(js);
  });
  it('index.html is the generated page', () => {
    expect(readFileSync(join(demosDir, 'index.html'), 'utf8')).toBe(indexHtml('player/assets'));
  });
  it('app.js was built from the current source', () => {
    const stamp = /^\/\* demo-player source sha256:([0-9a-f]{64}) \*\//.exec(readFileSync(join(playerDir, 'assets/app.js'), 'utf8'))?.[1];
    expect(stamp).toBe(hashFiles(resolve(demosDir, '..'), sourceFiles(playerDir)));
  });
});
