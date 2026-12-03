// Demo setup-cli-and-preflight (PL11): `synapse doctor` and `status`, then scripts/preflight.py with its PASS / NOT YET / FAIL steps.
// Narrated, one seat: `operator` (terminal.mjs). Storyboard and owner steps: demos/setup-cli-and-preflight/README.md.
// Read only for the stack. doctor and status run in DEMO_REPO (they read its .secrets and .pki) and print names and results. preflight.py starts a console gateway and call-state on
// loopback ports 18901 and 18902 in a temp folder (no stack, no podman, no model) and edits a temp COPY of flows/. Its last step FAILS when `git status flows/` of the repo it runs
// in shows ANY local change (scripts/preflight_publish.py repo_flows_untouched), and the main checkout's flows/ changes whenever a demo publishes. So preflight runs in DEMO_PREFLIGHT_REPO:
// a clean linked worktree with .venv linked (the spec refuses otherwise), using DEMO_REPO's console web build. No `init`, no `trust-ca`. Refuses without DEMO_CONFIRM=1.
// Dry run offline: DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 (no command runs).
// Clips: scripts/demo_narration.sh setup-cli-and-preflight. Mux: node scripts/demo_narrated_mux.mjs $D $D/operator.webm $D/setup-cli-and-preflight-demo.mp4
import { spawnSync } from 'node:child_process';
import { existsSync, mkdirSync } from 'node:fs';
import { test, expect, CONSOLE, FIXTURES } from './lib.mjs';
import { fixtureRunOk } from './narrate.mjs';
import { REPO, filmOperator } from './terminal.mjs';

const ID = 'setup-cli-and-preflight';

test(`${ID} doctor, status and preflight`, async ({ kase }) => {
  test.setTimeout(15 * 60 * 1000);
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this runs commands in DEMO_REPO. Set DEMO_CONFIRM=1.');
  const PRE = process.env.DEMO_PREFLIGHT_REPO ?? '';
  if (!FIXTURES) {
    if (!PRE || !existsSync(`${PRE}/.venv/bin/python`) || !existsSync(`${PRE}/scripts/preflight.py`)) throw new Error('refused: set DEMO_PREFLIGHT_REPO to a clean linked worktree of main with .venv linked (README)');
    if (spawnSync('git', ['-C', PRE, 'status', '--porcelain', 'flows/'], { encoding: 'utf8' }).stdout.trim()) throw new Error(`refused: flows/ in ${PRE} has local changes, so preflight would FAIL "repo flows/ untouched"`);
    if (!existsSync(`${REPO}/synapse/console/web/dist/index.html`)) throw new Error('refused: the console web build is missing (synapse/console/web/dist in DEMO_REPO)');
  }
  const out = `${kase.dir}/scratch`;
  mkdirSync(out, { recursive: true });
  const shown = '.venv/bin/python scripts/preflight.py --gateway-port 18901 --callstate-port 18902';
  const real = `cd "${PRE}" && .venv/bin/python scripts/preflight.py --web-dir "${REPO}/synapse/console/web/dist" --gateway-port 18901 --callstate-port 18902`;
  await filmOperator(kase, ID, {
    open: { title: 'Setup checks and preflight', subtitle: 'Read only. No secret is printed.', say: ['cold-1', 'title'] },
    close: { title: 'Setup checks and preflight', subtitle: 'init and trust-ca are not run here.', say: ['limits'] },
    screens: [
      { cmd: 'scripts/synapse doctor | head -14', beats: [['doctor', '#term-cmd'], ['warn', '#term-out']], check: (r) => { expect(r.out, 'doctor lists OK lines').toMatch(/^OK +secret\.files/m); } },
      { cmd: 'scripts/synapse status | head -8', timeout: 300000, beats: [['status', '#term-out']], check: (r) => { expect(r.out, 'services with health').toMatch(/running healthy/); } },
      { cmd: `${shown} | tee preflight.txt | grep -oE '^(PASS|NOT YET|FAIL)' | sort | uniq -c`, run: `${real} | tee "${out}/preflight.txt" | grep -oE '^(PASS|NOT YET|FAIL)' | sort | uniq -c`, timeout: 600000,
        beats: [['preflight', '#term-cmd'], ['counts', '#term-out']], check: (r) => { expect(r.out, 'PASS lines').toMatch(/\d+ PASS/); expect(r.out, 'no FAIL').not.toMatch(/FAIL/); } },
      { cmd: `(grep -E '^(NOT YET|FAIL)' preflight.txt || echo 'no NOT YET, no FAIL') | cut -c1-110`, run: `(grep -E '^(NOT YET|FAIL)' "${out}/preflight.txt" || echo 'no NOT YET, no FAIL') | cut -c1-110`,
        beats: [['notyet', '#term-out']], check: (r) => { expect(r.out.trim(), 'the non-PASS steps, or none').not.toBe(''); } },
    ],
  });
});
