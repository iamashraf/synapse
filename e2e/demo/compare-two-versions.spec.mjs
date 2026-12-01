// Demo compare-two-versions: narrated, one seat (admin). The Changes view of the flow editor compares two versions: the newest against the one before,
// then against the first. A throwaway flow `bd02_compare` with three versions is seeded by API before the marker; the take itself writes nothing.
// Storyboard: demos/compare-two-versions/README.md. Written against the current console (features/flows/components/ChangeList.tsx), not run live.
// SEEDS (API, flows/ backed up first, logged in writes.json): bd02_compare v001 to v003, only when its newest three versions are not already these.
// Leaves: those versions as drafts (versions are never deleted). Refuses without DEMO_CONFIRM=1 and without DEMO_FLOWS_DIR (the live stack's flows/).
// Run (headed, from e2e/): DEMO_CONFIRM=1 DEMO_FLOWS_DIR=<main>/flows npx playwright test -c demo/playwright.config.mjs --headed demo/compare-two-versions.spec.mjs
import { test, expect, pickOption, FIXTURES } from './lib.mjs';
import { api, writes } from './flows-lib.mjs';
import { guardConfirm, openAs, reload, ensureLadder, throwaway, edge } from './bd-lib.mjs';
import { clearPointer } from './ui.mjs';

const ID = 'compare-two-versions';
const FLOW = 'bd02_compare';
const D = 'Throwaway flow for the demo Compare two versions. Never bound to a phone number.';
const human = { id: 'human', type: 'escalate', queue: 'general' };
const V1 = throwaway(FLOW, D);
const V2 = throwaway(FLOW, D, { nodes: [human], edges: [edge('help', 'timeout', 'human'), edge('help', 'max_turns', 'bye')] });
const V3 = throwaway(FLOW, D, { nodes: [human], edges: V2.edges, help: { max_turns: 50 } });

test(`${ID} compare the newest version with the one before and with the first`, async ({ kase }) => {
  test.skip(FIXTURES, 'live only: the fixture console has no bd02_compare flow');
  guardConfirm('this seeds a throwaway flow in the live flow store');
  const { context, page, n, csrf } = await openAs(kase, ID, 'admin', '/flows');
  const W = writes(kase.dir);
  try {
    const a = api(context, csrf);
    const ladder = await ensureLadder(a, W, [{ graph: V1 }, { graph: V2 }, { graph: V3 }]); // newest three versions, oldest first
    const first = ladder[0].version;
    await reload(page, '/flows'); // the page was opened before the seed
    await expect(page.getByRole('button', { name: `Show versions of ${FLOW}` })).toBeVisible({ timeout: 30000 });
    await n.marker();

    const toggle = page.getByRole('button', { name: `Show versions of ${FLOW}` });
    const link = page.getByRole('table', { name: `Versions of ${FLOW}` }).getByRole('link', { name: new RegExp(`^Open ${FLOW} v\\d+$`) }).first(); // newest first
    await n.show('title', toggle, async () => { await toggle.click(); await expect(link).toBeVisible(); }, { actAt: 2500 });

    const changesTab = page.getByRole('tablist', { name: 'View' }).getByRole('tab', { name: 'Changes' });
    await n.show('open', link, async () => {
      await clearPointer(page); await link.click();
      await expect(changesTab).toBeVisible({ timeout: 30000 });
      await changesTab.click();
    }, { actAt: 1600 });

    const title = page.getByRole('heading', { name: /^Changes from v\d+ to v\d+$/ });
    const summary = page.locator('.flows-changes .hint').first();
    await expect(title).toBeVisible();
    await expect(summary, 'one step changed against the previous version').toContainText(/^1 changed/);
    await n.point('latest', summary, { hold: 1200 });

    const compare = page.getByLabel('Compare with');
    await n.show('pick', compare, async () => { await pickOption(page, compare, first, { dwell: 900 }); }, { actAt: 1200 });
    await expect(summary).toContainText('1 step added');
    await expect(summary).toContainText('1 changed');
    await expect(summary).toContainText('1 connection added');
    await expect(summary).toContainText('1 connection removed');
    await n.point('result', summary, { hold: 1500 });

    const added = page.locator('.flows-changes button.flows-change').filter({ hasText: 'human' }).first();
    await expect(added).toBeVisible();
    await n.show('card', added, async () => { await clearPointer(page); await added.click(); await expect(page.getByRole('group', { name: 'Flow canvas' })).toBeVisible(); }, { actAt: 1800, hold: 1500 });
    await n.point('close', title, { hold: 800 });
  } finally {
    n.write();
  }
});
