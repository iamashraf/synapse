// Writes dist/csp-header.txt: exactly cspHeader, one line. Usage: node scripts/write-csp.mjs [dir]
// Imports csp.ts directly (node strips the types).
/* global process */
import { writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { cspHeader } from '../csp.ts';

writeFileSync(join(process.argv[2] ?? 'dist', 'csp-header.txt'), `${cspHeader}\n`);
