// Demo stack-health-and-recreate (PL14): health of every service, the precheck, then ONE service recreated alone (default knowledge).
// Narrated, one seat: `operator` (terminal.mjs). Storyboard and owner steps: demos/stack-health-and-recreate/README.md.
// Screens 1 to 3 are read only. Screen 4 runs `scripts/stack.sh recreate <service>`: `compose up -d --no-deps --force-recreate` on that one service, so it restarts for a few
// seconds (standing OK for app services; never livekit or langfuse-web, which recreate refuses). No down, rm, prune or reset. Volumes stay.
// Refuses without DEMO_CONFIRM=1 and DEMO_RECREATE_CONFIRM=1. DEMO_RECREATE_SERVICE overrides knowledge. Dry run offline: DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174.
// Clips: scripts/demo_narration.sh stack-health-and-recreate. Mux: node scripts/demo_narrated_mux.mjs $D $D/operator.webm $D/stack-health-and-recreate-demo.mp4
import { test, expect, CONSOLE, FIXTURES } from './lib.mjs';
import { fixtureRunOk } from './narrate.mjs';
import { filmOperator } from './terminal.mjs';

const ID = 'stack-health-and-recreate';
const SVC = process.env.DEMO_RECREATE_SERVICE ?? 'knowledge';
const OVERLAY = 'STACK_DEMO=1 STACK_MTLS=1 STUDIO_USE_ANT_LOGIN=1'; // the overlays the stack runs with (docs/runbooks/secrets-rollout.md)

test(`${ID} health of every service, one service recreated alone`, async ({ kase }) => {
  test.setTimeout(10 * 60 * 1000);
  if (!/^[a-z][a-z-]*$/.test(SVC) || ['livekit', 'langfuse-web'].includes(SVC)) throw new Error(`refused: service ${SVC}`);
  if (!fixtureRunOk(FIXTURES, CONSOLE) && (process.env.DEMO_CONFIRM !== '1' || process.env.DEMO_RECREATE_CONFIRM !== '1')) throw new Error(`refused: this recreates ${SVC}. Set DEMO_CONFIRM=1 and DEMO_RECREATE_CONFIRM=1.`);
  const healthy = `scripts/stack.sh status | grep '^${SVC} '`;
  await filmOperator(kase, ID, {
    open: { title: 'Stack health and recreate', subtitle: `One service is recreated: ${SVC}.`, say: ['cold-1', 'title'] },
    close: { title: 'Stack health and recreate', subtitle: 'Not shown: up, down, reset or a rebuild of an image.', say: ['limits'] },
    screens: [
      { cmd: 'scripts/stack.sh status | head -14', beats: [['status', '#term-cmd'], ['status-out', '#term-out']], check: (r) => { expect(r.out, 'services with health').toMatch(/running healthy/); expect(r.out).not.toMatch(/unhealthy/); } },
      { cmd: 'curl -sS http://127.0.0.1:8900/api/health', beats: [['health', '#term-out']], check: (r) => { expect(r.out, 'the console API answers').toMatch(/"ok":\s*true/); } },
      { cmd: `env ${OVERLAY} scripts/stack.sh precheck ${SVC}`, beats: [['precheck', '#term-cmd'], ['precheck-ok', '#term-out']], check: (r) => { expect(r.out, 'would not be refused').toMatch(new RegExp(`precheck ok: recreate\\s+${SVC} would not be refused`)); } },
      { cmd: `env ${OVERLAY} scripts/stack.sh recreate ${SVC} 2>&1 | tail -4; ${healthy}`, timeout: 300000,
        run: `env ${OVERLAY} scripts/stack.sh recreate ${SVC} 2>&1 | tail -4; for i in $(seq 1 40); do ${healthy} | grep -q 'running healthy' && break; sleep 3; done; ${healthy}`,
        beats: [['recreate', '#term-cmd'], ['after', '#term-out']], check: (r) => { expect(r.out, `${SVC} is back and healthy`).toMatch(new RegExp(`^${SVC} +running healthy`, 'm')); } },
    ],
  });
});
