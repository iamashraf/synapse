// Fails the build if fixture data reached dist/. Usage: node scripts/check-dist.mjs [dir]
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

/* global console, process */
export const FORBIDDEN = ['synapse-fixture-data-v1', 'fixtureTransport', 'Ari Admin', 'card-lost'];

/** Pure: returns "file: marker" for every forbidden string found in any entry. */
export function scanEntries(entries) {
  return entries.flatMap(({ file, text }) => FORBIDDEN.filter((marker) => text.includes(marker)).map((marker) => `${file}: ${marker}`));
}

/** Reads every file under dir. */
export function readDist(dir) {
  return readdirSync(dir, { withFileTypes: true, recursive: true })
    .filter((entry) => entry.isFile())
    .map((entry) => {
      const file = join(entry.parentPath, entry.name);
      return { file, text: readFileSync(file, 'utf8') };
    });
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const hits = scanEntries(readDist(process.argv[2] ?? 'dist'));
  if (hits.length > 0) {
    console.error(`Fixture data found in the build:\n${hits.join('\n')}`);
    process.exit(1);
  }
  console.log('check-dist: no fixture data in the build');
}
