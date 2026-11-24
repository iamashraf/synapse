// Source material for a later journey demo: its narration folder was removed in the demo reset; see demos/README.md
// Demo 32: the Team page. A supervisor (demo-sup-1, Team Alpha) watches the counts while an agent of the same team (demo-agent-1) goes Ready, Away (Break), then Offline on the desk.
// No call, no model spend. Writes only presence (the agent ends Offline). Before the take: demo-agent-1 must be signed out of the desk elsewhere (same rule as demo 03). No fixture dry run: two contexts need the live API.
// Run (headed, from e2e/): DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/32-team.spec.mjs   (clips first: scripts/demo_narration.sh 32-team)
// Then: node scripts/demo_narrated_mux.mjs $DEMO_OUT/32-team $DEMO_OUT/32-team/supervisor.webm demos/32-team/32-team-demo.mp4
import { test, expect, signIn, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines } from './narrate.mjs';
import { guard, begin, setReady, setAway, setOffline, leaveOffline } from './sv-lib.mjs';

const ID = '32-team';

test(`${ID} team presence: counts move when an agent changes status`, async ({ kase }) => {
  guard({ fixtures: false, consoleUrl: CONSOLE });
  if (FIXTURES) throw new Error('demo 32 needs the live API: no fixture run');
  const { context, page } = await kase.open('supervisor');
  const staff = await kase.open('agent');
  const desk = staff.page;
  const n = narrator(kase, loadLines(ID), { page });
  const logWrite = begin(kase.dir);
  // the number in the strip tile for a state, e.g. "2 Ready" (innerText folds the pill into one line)
  const count = async (label) => {
    const tiles = (await page.getByTestId('team-count').allInnerTexts()).map((t) => t.replace(/\s+/g, ' ').trim());
    const hit = tiles.map((t) => new RegExp(`^(\\d+)\\s*${label}$`).exec(t)).find(Boolean);
    if (!hit) throw new Error(`no "${label}" tile in: ${tiles.join(' | ')}`);
    return Number(hit[1]);
  };
  const rises = async (label, before) => expect.poll(() => count(label), { message: `${label} count rises`, timeout: 45000, intervals: [1000] }).toBeGreaterThan(before);
  try {
    await signIn(context, 'supervisor');
    await signIn(staff.context, 'agent');
    await page.goto(`${CONSOLE}/team`);
    await expect(page.getByRole('heading', { name: 'Team' })).toBeVisible();
    await expect(page.getByTestId('team-count')).toHaveCount(5);
    await n.marker();
    await n.say('intro');
    await n.say('strip');
    await n.say('agents');
    await n.say('states');
    await desk.goto(`${CONSOLE}/desk`);
    await expect(desk.getByRole('heading', { name: 'Agent desk' })).toBeVisible();

    let before = await count('Ready');
    const ready = await n.say('ready', { wait: false });
    await setReady(desk);
    logWrite('demo-agent-1 presence: ready');
    await rises('Ready', before);
    await ready.done();

    before = await count('Not ready');
    const away = await n.say('away', { wait: false });
    await setAway(desk);
    logWrite('demo-agent-1 presence: not_ready (Break)');
    await rises('Not ready', before);
    await away.done();

    before = await count('Offline');
    const off = await n.say('offline', { wait: false });
    await setOffline(desk);
    logWrite('demo-agent-1 presence: offline');
    await rises('Offline', before);
    await off.done();

    await expect(page.getByTestId('team-queue').first()).toBeVisible();
    await page.getByRole('table', { name: 'Queues' }).scrollIntoViewIfNeeded();
    await n.say('queues');
    await n.say('end');
  } finally {
    n.write();
    await leaveOffline(desk); // leave the agent not Ready whatever happened, and prove it
  }
});
