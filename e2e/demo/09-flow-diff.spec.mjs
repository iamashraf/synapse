// Source material for a later journey demo: its narration folder was removed in the demo reset; see demos/README.md
// Demo 09: compare two versions of a live flow (Compare with). Read only: no writes, no model calls. Role: admin.
// Picks at run time the flow with the most versions and the newest older version whose steps or connections differ from the newest one.
// Refuses without DEMO_CONFIRM=1 (a fixture run against a local dev server may skip it). Output: $DEMO_OUT/09-flow-diff/. See demos/09-flow-diff/README.md.
import { test, expect, signIn, useRole, CONSOLE, FIXTURES, pickOption, pickOptionByIndex } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk } from './narrate.mjs';
import { api, newest, getVersion } from './flows-lib.mjs';
import { pickFlowWithVersions, sameShape } from './flows-graph.mjs';

const ID = '09-flow-diff';

test(`${ID} compare two versions of a flow`, async ({ kase }) => {
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this drives the live console. Set DEMO_CONFIRM=1.');
  const { context, page } = await kase.open('admin');
  const n = narrator(kase, loadLines(ID), { page });
  try {
    const csrf = await signIn(context, 'admin');
    let flow, older;
    if (!FIXTURES) {
      const a = api(context, csrf);
      flow = pickFlowWithVersions((await a.get('/api/flows')).json.items);
      expect(flow, 'a live flow with at least two versions').toBeTruthy();
      const top = newest(flow), topGraph = (await getVersion(a, top.version, flow.name)).graph;
      const before = [...flow.versions].filter((v) => v.version !== top.version).sort((x, y) => Number(y.version.slice(1)) - Number(x.version.slice(1)));
      for (const v of before) if (!sameShape((await getVersion(a, v.version, flow.name)).graph, topGraph)) { older = v.version; break; }
      older ??= before[0].version;
    }
    await page.goto(`${CONSOLE}/flows`);
    await useRole(page, 'admin');
    const toggle = flow ? page.getByRole('button', { name: `Show versions of ${flow.name}` }) : page.getByRole('button', { name: /^Show versions of / }).first();
    await expect(toggle).toBeVisible();
    await toggle.click();
    await page.getByRole('table', { name: /^Versions of / }).getByRole('link', { name: /^Open .+ v\d+$/ }).first().click();
    await expect(page.getByRole('button', { name: 'Add step' })).toBeVisible();
    await n.marker();
    await n.say('intro');
    // "Compare with" lives in the Changes view since the flow editor redesign: switch to it first.
    await page.getByRole('tablist', { name: 'View' }).getByRole('tab', { name: 'Changes' }).click();
    const compare = page.getByLabel('Compare with');
    await expect(compare).toBeVisible();
    await n.say('pick');
    await (older ? pickOption(page, compare, older) : pickOptionByIndex(page, compare, 1));
    const title = page.getByRole('heading', { name: /^Changes from v\d+ to v\d+$/ });
    await expect(title).toBeVisible();
    await title.scrollIntoViewIfNeeded();
    await n.say('result');
    await n.say('fields');
    // There is no "compare with nothing" option (ChangeList lists only older versions): leaving the comparison is the View tabs' Editor.
    await page.getByRole('tablist', { name: 'View' }).getByRole('tab', { name: 'Editor' }).click();
    await expect(title).toHaveCount(0);
    await n.say('outro');
  } finally {
    n.write();
  }
});
