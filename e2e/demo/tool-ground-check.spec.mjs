// Demo tool-ground-check: narrated, one seat (admin). The ground check on the Tools page reads a proposed tool against policy text: it fails with a
// reason, then passes, and a pass is not an approval. Storyboard: demos/tool-ground-check/README.md. Written against the current console
// (features/tools/ToolsScreen.tsx GroundPanel), not run live.
// Live side effect: two audit rows (tools.ground_check). No tool and no flow is written. Refuses without DEMO_CONFIRM=1.
// Run (headed, from e2e/): DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/tool-ground-check.spec.mjs
import { writeFileSync } from 'node:fs';
import { test, expect, CONSOLE, FIXTURES } from './lib.mjs';
import { nav } from './flows-lib.mjs';
import { typeSlow, pointAt } from './ui.mjs';
import { guardConfirm, openAs } from './bd-lib.mjs';

const ID = 'tool-ground-check';
const TOOL = 'demo_branch_lookup'; // a fixed throwaway name: the check does not need the tool to exist
const OTHER = 'order_status'; // a rule about another tool, so the same proposal passes

test(`${ID} ground check: fail with a reason, then pass, nothing activated`, async ({ kase }) => {
  guardConfirm('this drives the live console and writes two audit rows');
  const { context, page, n } = await openAs(kase, ID, 'admin', '/overview');
  const writes = [];
  try {
    await n.marker();
    await nav(page, 'Tools'); // an in-app click keeps the page's state
    await expect(page.getByRole('heading', { level: 1, name: 'Tools' })).toBeVisible();
    const states = async () => (FIXTURES ? '' : JSON.stringify((await (await context.request.get(`${CONSOLE}/api/tools`)).json()).items.map((t) => [t.name, t.state])));
    const before = await states();
    const panel = page.getByRole('region', { name: 'Ground check' });
    await expect(panel).toBeVisible();
    await n.point('title', panel);

    const policy = panel.getByLabel('Policy text (pending or draft)');
    await n.show('fill', panel, async () => {
      await panel.getByLabel('Name', { exact: true }).fill(TOOL);
      await policy.click();
      await typeSlow(page, `deny tool ${TOOL}`);
    }, { actAt: 1500 });

    const run = panel.getByRole('button', { name: 'Run ground check' });
    const result = panel.getByRole('status', { name: 'Ground check result' });
    // the result sits below the button, at the screen's edge: bring it to the middle and light it, not the button
    const showResult = async () => { await result.evaluate((el) => el.scrollIntoView({ behavior: 'smooth', block: 'center' })); await page.waitForTimeout(500); await pointAt(page, result); };
    await n.show('fail', run, async () => {
      writes.push({ at: Date.now(), what: 'ground check, deny rule (audit row only)' });
      await run.click();
      await expect(result.getByText('Failed', { exact: true })).toBeVisible();
      await expect(result.getByText('the policy denies this tool')).toBeVisible();
      await showResult();
    }, { actAt: 900, hold: 1500 });

    await n.show('change', policy, async () => { await policy.fill(`deny tool ${OTHER}`); }, { actAt: 1200 });

    await n.show('pass', run, async () => {
      writes.push({ at: Date.now(), what: 'ground check, other rule (audit row only)' });
      await run.click();
      await expect(result.getByText('Passed', { exact: true })).toBeVisible();
      await expect(result.getByText('Nothing was activated. A pass is not an approval.')).toBeVisible();
      await showResult();
    }, { actAt: 1500, hold: 1500 });

    const trail = page.getByRole('list', { name: 'Actions in this session' });
    await expect(trail.getByText('ground check passed')).toBeVisible();
    await expect(trail.getByText('ground check failed')).toBeVisible();
    expect(await states(), 'the tool list must not change').toBe(before);
    await n.point('trail', trail, { hold: 1500 });
  } finally {
    n.write();
    writeFileSync(`${kase.dir}/writes.json`, JSON.stringify(writes, null, 2)); // flows/ is not touched, so no backup is made
  }
});
