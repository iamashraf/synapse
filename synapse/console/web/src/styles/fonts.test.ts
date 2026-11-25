/** The shipped IBM Plex files are the unmodified release files listed in THIRD_PARTY_NOTICES.md, with their licence beside them. */
import { createHash } from 'node:crypto';
import { existsSync, readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';

// Vitest runs from the web/ folder (package.json).
const dir = join(process.cwd(), 'fonts', 'IBM-Plex');
const notices = readFileSync(join(process.cwd(), 'THIRD_PARTY_NOTICES.md'), 'utf8');
const fonts = readdirSync(dir).filter((f) => f.endsWith('.woff2'));

describe('IBM Plex files', () => {
  it('ships the six weights the tokens use', () => {
    expect(fonts.sort()).toEqual(['Medium', 'Regular', 'SemiBold'].flatMap((w) => [`IBMPlexMono-${w}.woff2`, `IBMPlexSans-${w}.woff2`]).sort());
  });

  it('every file has its sha256 on its row in the notices', () => {
    const wrong = fonts.filter((f) => {
      const sha = createHash('sha256').update(readFileSync(join(dir, f))).digest('hex');
      return !notices.split('\n').some((line) => line.includes(`\`${f}\``) && line.includes(sha));
    });
    expect(wrong).toEqual([]);
  });

  it('carries the OFL licence with the Reserved Font Name line', () => {
    expect(existsSync(join(dir, 'LICENSE.txt'))).toBe(true);
    const licence = readFileSync(join(dir, 'LICENSE.txt'), 'utf8');
    expect(licence).toContain('Copyright © 2017 IBM Corp. with Reserved Font Name "Plex"');
    expect(licence).toContain('SIL OPEN FONT LICENSE Version 1.1');
  });

  it('plex.css names every shipped file and nothing else', () => {
    const css = readFileSync(join(dir, '..', 'plex.css'), 'utf8');
    expect([...css.matchAll(/url\("\.\/IBM-Plex\/([^"]+)"\)/g)].map((m) => m[1]).sort()).toEqual([...fonts].sort());
  });
});
