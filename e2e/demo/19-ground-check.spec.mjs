// Source material for a later journey demo: its narration folder was removed in the demo reset; see demos/README.md
// Demo 19: the ground check on the Tools page reads a proposed tool against policy text (fail with a reason, then pass). It only reads: no tool is approved or activated.
// Live side effect: two audit rows (tools.ground_check). Writes no flow and no tool. Refuses without DEMO_CONFIRM=1.
// Run (headed, from e2e/): DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/19-ground-check.spec.mjs
// Before the take: scripts/demo_narration.sh 19-ground-check. After: node scripts/demo_narrated_mux.mjs $DEMO_OUT/19-ground-check $DEMO_OUT/19-ground-check/admin.webm demos/19-ground-check/19-ground-check-demo.mp4
import { writeFileSync } from 'node:fs';
import { test, expect, signIn, useRole, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk } from './narrate.mjs';

const ID = '19-ground-check';
const TOOL = 'demo_branch_lookup'; // fixed throwaway name; the check does not need it to exist

test(`${ID} ground check: fail with a reason, then pass, nothing activated`, async ({ kase }) => {
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this drives the live console and writes audit rows. Set DEMO_CONFIRM=1.');
  const { context, page } = await kase.open('admin');
  const n = narrator(kase, loadLines(ID), { page });
  const writes = [];
  try {
    await signIn(context, 'admin');
    await page.goto(`${CONSOLE}/overview`);
    await useRole(page, 'admin');
    await n.marker();
    await page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'Tools' }).click(); // in-app click keeps the page's state
    await expect(page.getByRole('heading', { level: 1, name: 'Tools' })).toBeVisible();
    const states = async () => FIXTURES ? '' : JSON.stringify((await (await context.request.get(`${CONSOLE}/api/tools`)).json()).items.map((t) => [t.name, t.state]));
    const before = await states();
    await n.say('intro');

    const panel = page.getByRole('region', { name: 'Ground check' });
    await expect(panel).toBeVisible();
    const say = await n.say('fill', { wait: false });
    await panel.getByLabel('Name', { exact: true }).fill(TOOL);
    await panel.getByLabel('Policy text (pending or draft)').fill(`deny tool ${TOOL}`);
    await say.done();

    const failing = await n.say('fail', { wait: false });
    writes.push({ at: Date.now(), what: 'ground check, deny rule (audit row only)' });
    await panel.getByRole('button', { name: 'Run ground check' }).click();
    const result = panel.getByRole('status', { name: 'Ground check result' });
    await expect(result.getByText('Failed', { exact: true })).toBeVisible();
    await expect(result.getByText('the policy denies this tool')).toBeVisible();
    await failing.done();

    const change = await n.say('change', { wait: false });
    await panel.getByLabel('Policy text (pending or draft)').fill('deny tool order_status');
    await change.done();
    writes.push({ at: Date.now(), what: 'ground check, other rule (audit row only)' });
    await panel.getByRole('button', { name: 'Run ground check' }).click();
    await expect(result.getByText('Passed', { exact: true })).toBeVisible();
    await expect(result.getByText('Nothing was activated. A pass is not an approval.')).toBeVisible();
    await n.say('pass');

    const trail = page.getByRole('list', { name: 'Actions in this session' });
    await expect(trail.getByText('ground check passed')).toBeVisible();
    await expect(trail.getByText('ground check failed')).toBeVisible();
    await trail.scrollIntoViewIfNeeded();
    expect(await states(), 'the tool list must not change').toBe(before);
    await n.say('trail');
  } finally {
    n.write();
    writeFileSync(`${kase.dir}/writes.json`, JSON.stringify(writes, null, 2)); // flows/ is not touched, so no backup of it is made
  }
});
