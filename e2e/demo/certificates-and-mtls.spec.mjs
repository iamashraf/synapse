// Demo certificates-and-mtls: the local CA and every service certificate with their expiry, then a proof that clients without a valid certificate, and plain http, are refused.
// Screen 2 starts ONLY the throwaway compose project synapse-mtls-test and tears down only that project; project `synapse` is never touched.
// Refuses without DEMO_CONFIRM=1 and DEMO_MTLS_PROOF_CONFIRM=1 (the proof starts containers). Dry run offline: DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174.
import { test, expect, CONSOLE, FIXTURES } from './lib.mjs';
import { fixtureRunOk } from './narrate.mjs';
import { PY, filmOperator } from './terminal.mjs';

const ID = 'certificates-and-mtls';

test(`${ID} every hop on mutual TLS, expiry dates, refused clients`, async ({ kase }) => {
  test.setTimeout(10 * 60 * 1000);
  if (!fixtureRunOk(FIXTURES, CONSOLE) && (process.env.DEMO_CONFIRM !== '1' || process.env.DEMO_MTLS_PROOF_CONFIRM !== '1')) throw new Error('refused: the proof starts a scratch compose project. Set DEMO_CONFIRM=1 and DEMO_MTLS_PROOF_CONFIRM=1.');
  await filmOperator(kase, ID, {
    open: { title: 'Certificates and mutual TLS', subtitle: 'Names and dates only. Keys are never printed.', say: ['cold-1', 'title'] },
    close: { title: 'Certificates and mutual TLS', subtitle: 'Expiry dates, and four refusals proven on a scratch stack.', say: ['limits'] },
    screens: [
      { cmd: `${PY} scripts/pki.py status | head -7`, beats: [['ca', '#term-out'], ['leaves', '#term-out'], ['dates', '#term-out']],
        check: (r) => { expect(r.out, 'the CA line, then leaves with hours left').toMatch(/^ca expires [\s\S]*-client expires .*h left/m); } },
      { cmd: `${PY} scripts/prove_mtls_compose.py | grep -E '^(PASS|FAIL)|checks passed' | cut -c1-100`, run: `${PY} scripts/prove_mtls_compose.py | grep -E '^(PASS|FAIL)|checks passed' | cut -c1-100`, timeout: 480000,
        beats: [['proof', '#term-cmd'], ['nocert', '#term-out'], ['wrongca', '#term-out'], ['trust', '#term-out'], ['plain', '#term-out'], ['count', '#term-out']],
        check: (r) => { expect(r.out, 'every check passes').toMatch(/(\d+)\/\1 checks passed/); expect(r.out).not.toMatch(/^FAIL/m); expect(r.out, 'the four refusals').toMatch(/no client certificate is refused[\s\S]*another CA is refused[\s\S]*refuses the server[\s\S]*plain http to the TLS port is refused/); } },
    ],
  });
});
