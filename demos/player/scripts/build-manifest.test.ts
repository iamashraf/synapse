import { mkdirSync, mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import type { Manifest } from '../src/types.ts';
import { buildManifest, indexHtml, manifestScript } from './build-manifest.ts';
import { hashFiles, sourceFiles } from './fingerprint.ts';

describe('buildManifest on a small demos folder', () => {
  const dir = mkdtempSync(join(tmpdir(), 'demos-'));
  writeFileSync(join(dir, 'demo.md'), '## Features\n\n### A. Journeys\n\n| [x](one/GUIDE.md) |\n\n## Demos\n\n| [one](one/GUIDE.md) |\n\n## End\n');
  for (const s of ['one', 'two', 'xx-template', 'player']) mkdirSync(join(dir, s));
  writeFileSync(join(dir, 'one/README.md'), '# One\n\n> Status: recorded, 1:40, 1 MB.\n\nIt shows one thing. More.\n');
  writeFileSync(join(dir, 'one/GUIDE.md'), '# One: by hand\n');
  writeFileSync(join(dir, 'one/narration.json'), '[{"id":"a","text":"Hello."}]');
  writeFileSync(join(dir, 'one/one-demo.mp4'), 'not really a video');
  writeFileSync(join(dir, 'two/README.md'), '# two\n\nNot recorded.\n');
  writeFileSync(join(dir, 'xx-template/README.md'), '# template\n');

  it('takes the README duration when ffprobe gives none, and leaves out the template and the player', () => {
    const { manifest } = buildManifest(dir, () => null);
    expect(manifest.demos.map((d) => d.slug)).toEqual(['one', 'two']);
    const [one, two] = manifest.demos;
    expect(one).toMatchObject({ title: 'One', promise: 'It shows one thing.', area: 'Journeys', duration: 100, durationSource: 'readme', video: 'one/one-demo.mp4', captionTiming: 'estimated', guide: '# One: by hand\n' });
    expect(two).toMatchObject({ title: 'Two', area: 'Other', video: null, duration: null, captions: [], captionTiming: 'none', guide: '' });
    expect(manifest.areas).toEqual(['Journeys', 'Other']);
  });
  it('prefixes media paths for dist/', () => {
    expect(buildManifest(dir, () => 12, 'media/').manifest.demos[0]?.video).toBe('media/one/one-demo.mp4');
  });
  it('changes the inputs hash when a demo file changes', () => {
    const before = buildManifest(dir, () => null).manifest.inputs;
    writeFileSync(join(dir, 'two/GUIDE.md'), '# new\n');
    expect(buildManifest(dir, () => null).manifest.inputs).not.toBe(before);
  });
});

// Guard: the committed demos/index.html and its assets must match demos/*/ and the player's source.
describe('committed demos/index.html is up to date (if this fails: node demos/player/scripts/build-manifest.ts for demo changes, npm run player:build for player source changes)', () => {
  const playerDir = resolve(import.meta.dirname, '..');
  const demosDir = resolve(playerDir, '..');
  const js = readFileSync(join(playerDir, 'assets/manifest.js'), 'utf8');
  const committed = JSON.parse(js.slice(js.indexOf('{'), js.lastIndexOf('}') + 1)) as Manifest;
  // Durations come from ffprobe where the build ran; reuse them so this check needs no ffprobe.
  const durations = new Map(committed.demos.filter((d) => d.durationSource === 'ffprobe').map((d) => [d.slug, d.duration]));
  const { manifest } = buildManifest(demosDir, (f) => durations.get(f.split('/').at(-2) ?? '') ?? null);

  it('manifest.js matches a fresh build from demos/*/', () => {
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
