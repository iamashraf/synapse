// Demo verify-the-log-offline (PL07): a signed audit log is checked on another machine with only the log and its key; one changed word breaks it.
// Narrated, one seat: `operator`, a terminal drawn as a plain page (terminal.mjs). Storyboard and owner steps: demos/verify-the-log-offline/README.md.
// OFF CAMERA first: pl_scratch.py writes a made-up signed log (8 rows, the services' own writer) under $DEMO_OUT/<id>/scratch, copied as machine-b and machine-c.
// Reads and writes only that scratch folder. Touches no container, no stack file and no live log.
// Refuses without DEMO_CONFIRM=1. Dry run offline: DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 (no command runs).
// Clips: scripts/demo_narration.sh verify-the-log-offline. Mux: node scripts/demo_narrated_mux.mjs $D $D/operator.webm $D/verify-the-log-offline-demo.mp4
import { resolve } from 'node:path';
import { test, expect, CONSOLE, FIXTURES } from './lib.mjs';
import { fixtureRunOk } from './narrate.mjs';
import { REPO, PY, sh, filmOperator } from './terminal.mjs';

const ID = 'verify-the-log-offline';
const SCRATCH = resolve(import.meta.dirname, 'pl_scratch.py');

test(`${ID} a signed audit log checked on another machine`, async ({ kase }) => {
  test.setTimeout(10 * 60 * 1000);
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this runs commands in DEMO_REPO and writes a scratch folder. Set DEMO_CONFIRM=1.');
  const S = `${kase.dir}/scratch`;
  if (!FIXTURES) {
    const r = sh(`rm -rf "${S}" && ${PY} "${SCRATCH}" audit "${S}/machine-a" && cp -R "${S}/machine-a" "${S}/machine-b" && cp -R "${S}/machine-a" "${S}/machine-c"`);
    expect(r.code, 'the scratch log is written and copied').toBe(0);
  }
  const verify = (m) => ({ cmd: `python audit_verify.py verify --log-dir ${m}/log --key-dir ${m}/keys; echo "exit $?"`,
    run: `cd "${S}" && ${REPO}/${PY} ${REPO}/scripts/audit_verify.py verify --log-dir ${m}/log --key-dir ${m}/keys; echo "exit $?"` });
  await filmOperator(kase, ID, {
    open: { title: 'Check a signed log offline', subtitle: 'Synapse Bank and its audit rows are fictional.', say: ['cold-1', 'title'] },
    close: { title: 'Check a signed log offline', subtitle: 'Intact, or broken at a named row. The key is never printed.', say: ['limits'] },
    screens: [
      { cmd: 'ls machine-b/log machine-b/keys', run: `cd "${S}" && ls machine-b/log machine-b/keys`, beats: [['copy', '#term-cmd'], ['files', '#term-out']],
        check: (r) => { expect(r.out, 'one segment, the chain head, one key').toMatch(/audit-000001\.jsonl[\s\S]*chain\.head[\s\S]*k0001\.key/); } },
      { ...verify('machine-b'), beats: [['run', '#term-cmd'], ['ok', '#term-out']],
        check: (r) => { expect(r.out, 'clean chain, exit 0').toMatch(/^ok rows=9 segments=1\nexit 0$/m); } },
      { cmd: `perl -pi -e 's/"decision":"deny"/"decision":"allow"/ if $. == 2' machine-c/log/audit-000001.jsonl`,
        run: `cd "${S}" && perl -pi -e 's/"decision":"deny"/"decision":"allow"/ if $. == 2' machine-c/log/audit-000001.jsonl && cmp -s machine-b/log/audit-000001.jsonl machine-c/log/audit-000001.jsonl; test $? -eq 1`,
        note: 'One row on this copy now says allow instead of deny.', beats: [['edit', '#term-cmd']], check: (r) => { expect(r.code, 'the copy differs').toBe(0); } },
      { ...verify('machine-c'), beats: [['broken', '#term-out']],
        check: (r) => { expect(r.out, 'broken chain names file, line and row, exit 1').toMatch(/^broken mac audit-000001\.jsonl:\d+ seq=\d+\nexit 1$/m); } },
    ],
  });
});
