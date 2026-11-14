// Fails the build if fixture data reached dist/. Usage: node scripts/check-dist.mjs [dir]
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

/* global console, process */
export const FORBIDDEN = ['synapse-fixture-data-v1', 'fixtureTransport', 'Ari Admin', 'card-lost'];

/** Returns "file: marker" for every forbidden string found in any file under dir. */
export function scanDist(dir) {
  const hits = [];
  for (const entry of readdirSync(dir, { withFileTypes: true, recursive: true })) {
    if (!entry.isFile()) continue;
    const file = join(entry.parentPath, entry.name);
    const text = readFileSync(file, 'utf8');
    for (const marker of FORBIDDEN) if (text.includes(marker)) hits.push(`${file}: ${marker}`);
  }
  return hits;
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const hits = scanDist(process.argv[2] ?? 'dist');
  if (hits.length > 0) {
    console.error(`Fixture data found in the build:\n${hits.join('\n')}`);
    process.exit(1);
  }
  console.log('check-dist: no fixture data in the build');
}
