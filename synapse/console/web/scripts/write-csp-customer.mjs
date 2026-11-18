// Writes dist-customer/csp-header.txt: exactly cspHeader, one line, for CUSTOMER_CSP_MODE (default strict). Usage: node scripts/write-csp-customer.mjs [dir]
/* global process */
import { writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { cspHeaderFor } from '../csp.customer.ts';

writeFileSync(join(process.argv[2] ?? 'dist-customer', 'csp-header.txt'), `${cspHeaderFor(process.env.CUSTOMER_CSP_MODE)}\n`);
