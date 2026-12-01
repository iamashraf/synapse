// Demo setup-cli-and-preflight (PL11): `synapse doctor` and `status`, then scripts/preflight.py with its PASS / NOT YET / FAIL steps.
// Narrated, one seat: `operator` (terminal.mjs). Storyboard and owner steps: demos/setup-cli-and-preflight/README.md.
// Read only for the stack. doctor and status print names and results. preflight.py starts a console gateway and call-state on loopback ports 18901 and 18902 in a temp
// folder (no stack, no podman, no model) and edits a temp COPY of flows/. It FAILS "repo flows/ untouched" when DEMO_REPO's flows/ already has local changes, so the spec refuses then.
// No `init`, no `trust-ca`. Needs the console web build (synapse/console/web/dist) in DEMO_REPO. Refuses without DEMO_CONFIRM=1.
// Dry run offline: DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 (no command runs).
// Clips: scripts/demo_narration.sh setup-cli-and-preflight. Mux: node scripts/demo_narrated_mux.mjs $D $D/operator.webm $D/setup-cli-and-preflight-demo.mp4
import { existsSync, mkdirSync } from 'node:fs';
import { test, expect, CONSOLE, FIXTURES } from './lib.mjs';
import { fixtureRunOk } from './narrate.mjs';
import { REPO, PY, sh, filmOperator } from './terminal.mjs';

const ID = 'setup-cli-and-preflight';

test(`${ID} doctor, status and preflight`, async ({ kase }) => {
  test.setTimeout(15 * 60 * 1000);
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this runs commands in DEMO_REPO. Set DEMO_CONFIRM=1.');
  if (!FIXTURES) {
    if (sh('git status --short flows/').out.trim()) throw new Error(`refused: flows/ in ${REPO} has local changes, so preflight would FAIL "repo flows/ untouched". Record when no flow edit is pending`);
    if (!existsSync(`${REPO}/synapse/console/web/dist/index.html`)) throw new Error('refused: the console web build is missing (synapse/console/web/dist)');
  }
  const out = `${kase.dir}/scratch`;
  mkdirSync(out, { recursive: true });
  const pre = `${PY} scripts/preflight.py --gateway-port 18901 --callstate-port 18902`;
  await filmOperator(kase, ID, {
    open: { title: 'Setup checks and preflight', subtitle: 'Read only. No secret is printed.', say: ['cold-1', 'title'] },
    close: { title: 'Setup checks and preflight', subtitle: 'init and trust-ca are not run here.', say: ['limits'] },
    screens: [
      { cmd: 'scripts/synapse doctor | head -14', beats: [['doctor', '#term-cmd'], ['warn', '#term-out']], check: (r) => { expect(r.out, 'doctor lists OK lines').toMatch(/^OK +secret\.files/m); } },
      { cmd: 'scripts/synapse status | head -8', beats: [['status', '#term-out']], check: (r) => { expect(r.out, 'services with health').toMatch(/running healthy/); } },
      { cmd: `${pre} | tee preflight.txt | grep -oE '^(PASS|NOT YET|FAIL)' | sort | uniq -c`, run: `${pre} | tee "${out}/preflight.txt" | grep -oE '^(PASS|NOT YET|FAIL)' | sort | uniq -c`, timeout: 600000,
        beats: [['preflight', '#term-cmd'], ['counts', '#term-out']], check: (r) => { expect(r.out, 'PASS lines').toMatch(/\d+ PASS/); expect(r.out, 'no FAIL').not.toMatch(/FAIL/); } },
      { cmd: `grep -E '^(NOT YET|FAIL)' preflight.txt | cut -c1-110 || echo 'no NOT YET, no FAIL'`, run: `grep -E '^(NOT YET|FAIL)' "${out}/preflight.txt" | cut -c1-110 || echo 'no NOT YET, no FAIL'`,
        beats: [['notyet', '#term-out']], check: (r) => { expect(r.out.trim(), 'the non-PASS steps, or none').not.toBe(''); } },
    ],
  });
});
