// Demo rotate-a-secret-plan (PL12): `synapse rotate --list`, then the PLAN for one class (staff-token). Without --yes nothing changes; a file count proves it.
// Narrated, one seat: `operator` (terminal.mjs). Storyboard and owner steps: demos/rotate-a-secret-plan/README.md.
// Plan only: `rotate staff-token` is run WITHOUT --yes, so it writes no value and recreates no service (synapse/setup/rotate.py `_plan`). --yes is never run, on camera or off.
// Refuses without DEMO_CONFIRM=1. Dry run offline: DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 (no command runs).
// UNVERIFIED live: the plan screen was read from rotate.py, not run (the authoring session was not allowed to run it).
// Clips: scripts/demo_narration.sh rotate-a-secret-plan. Mux: node scripts/demo_narrated_mux.mjs $D $D/operator.webm $D/rotate-a-secret-plan-demo.mp4
import { test, expect, CONSOLE, FIXTURES } from './lib.mjs';
import { fixtureRunOk } from './narrate.mjs';
import { filmOperator } from './terminal.mjs';

const ID = 'rotate-a-secret-plan';

test(`${ID} a rotation shows its plan and changes nothing without --yes`, async ({ kase }) => {
  test.setTimeout(5 * 60 * 1000);
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this runs commands in DEMO_REPO. Set DEMO_CONFIRM=1.');
  await filmOperator(kase, ID, {
    open: { title: 'Rotate a secret: the plan', subtitle: 'Classes and paths only. No value is printed.', say: ['cold-1', 'title'] },
    close: { title: 'Rotate a secret: the plan', subtitle: 'Without --yes a rotation is only a plan.', say: ['limits'] },
    screens: [
      { cmd: 'scripts/synapse rotate --list | head -8', beats: [['list', '#term-cmd'], ['list-out', '#term-out']], check: (r) => { expect(r.out, 'classes with safety and consumers').toMatch(/^staff-token +roll-safe +\S+/m); } },
      { cmd: 'STACK_DEMO=1 STACK_MTLS=1 scripts/synapse rotate staff-token', beats: [['plan', '#term-cmd'], ['plan-out', '#term-out'], ['nothing', '#term-out']],
        check: (r) => { expect(r.out, 'a plan, and nothing changed').toMatch(/^rotate staff-token \([\s\S]*nothing changed; re-run with --yes to apply/m); } },
      { cmd: 'find .secrets -type f -mmin -2 | wc -l | tr -d " "', beats: [['files', '#term-out']], note: 'Secret files changed in the last two minutes.', check: (r) => { expect(r.out.trim(), 'no secret file changed').toBe('0'); } },
    ],
  });
});
