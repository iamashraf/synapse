// Where the call page is: https under mTLS (signed by the local CA), else http. Env STACK_MTLS wins, else the choice scripts/stack.sh remembered.
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import tls from 'node:tls';

const ROOT = resolve(import.meta.dirname, '../..');
export function stackMtls(env = process.env, read = (f) => readFileSync(f, 'utf8')) {
  if (env.STACK_MTLS !== undefined) return env.STACK_MTLS === '1';
  try { return read(`${ROOT}/results/stack/choice.STACK_MTLS`).trim() === '1'; } catch { return false; }
}
export const MTLS = stackMtls();
export const CALL_ORIGIN = `http${MTLS ? 's' : ''}://127.0.0.1:8800`;
// Node's fetch then trusts the local CA as well as the system roots.
if (MTLS) tls.setDefaultCACertificates([...tls.getCACertificates('default'), readFileSync(`${ROOT}/.pki/ca/ca.crt`, 'utf8')]);
