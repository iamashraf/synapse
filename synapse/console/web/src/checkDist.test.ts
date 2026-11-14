/// <reference types="node" />
import { mkdtempSync, mkdirSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';

import { scanDist } from '../scripts/check-dist.mjs';

function dirWith(content: string): string {
  const dir = mkdtempSync(join(tmpdir(), 'dist-'));
  mkdirSync(join(dir, 'assets'));
  writeFileSync(join(dir, 'assets', 'index.js'), content);
  return dir;
}

describe('check-dist scan', () => {
  it('passes a clean build', () => {
    expect(scanDist(dirWith('console.log("hello")'))).toEqual([]);
  });
  it.each(['synapse-fixture-data-v1', 'fixtureTransport', 'Ari Admin', 'card-lost'])('names the file holding %s', (marker) => {
    const hits: string[] = scanDist(dirWith(`x="${marker}"`));
    expect(hits).toHaveLength(1);
    expect(hits[0]).toContain('index.js');
  });
});
