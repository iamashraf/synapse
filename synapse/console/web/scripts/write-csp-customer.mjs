// Writes dist-customer/csp-header.txt: exactly cspHeader, one line. Usage: node scripts/write-csp-customer.mjs [dir]
/* global process */
import { writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { cspHeader } from '../csp.customer.ts';

writeFileSync(join(process.argv[2] ?? 'dist-customer', 'csp-header.txt'), `${cspHeader}\n`);
