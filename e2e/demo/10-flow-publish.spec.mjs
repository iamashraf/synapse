// Source material for a later journey demo: its narration folder was removed in the demo reset; see demos/README.md
// Demo 10: publish a draft of demo_studio_flow and read the gate checks (validation, prompts_active, walk). Role: admin.
// Needs a Draft as the newest version: when it is not, the spec first adds one by API (the same content again as a new version; flows/ backup and writes.json before any write).
// Leaves the demo flow PUBLISHED (a version cannot be un-published; the next publish retires it). Nothing is bound to a phone number. Refuses without DEMO_CONFIRM=1.
// Output: $DEMO_OUT/10-flow-publish/. See demos/10-flow-publish/README.md.
import { test, expect, signIn, useRole, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk } from './narrate.mjs';
import { api, writes, ensureCandidate, getFlow, openLatest, FLOW } from './flows-lib.mjs';

const ID = '10-flow-publish';

test(`${ID} publish a draft and read the gate`, async ({ kase }) => {
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this publishes a version in the live flow store. Set DEMO_CONFIRM=1.');
  const { context, page } = await kase.open('admin');
  const n = narrator(kase, loadLines(ID), { page });
  const W = writes(kase.dir);
  try {
    const a = api(context, await signIn(context, 'admin'));
    W.guard(); // fails now, before the marker, unless DEMO_FLOWS_DIR points at the live flows/
    const draft = await ensureCandidate(a, W);
    await page.goto(`${CONSOLE}/flows`);
    await useRole(page, 'admin');
    await expect(page.getByRole('button', { name: `Show versions of ${FLOW}` })).toBeVisible();
    await openLatest(page);
    const publish = page.getByRole('button', { name: /^Publish v\d+$/ });
    await expect(publish).toBeVisible();
    await n.marker();
    await n.say('intro');
    await publish.click();
    const dialog = page.getByRole('dialog').or(page.getByRole('alertdialog'));
    await expect(dialog.getByText(/becomes the published version of/)).toBeVisible();
    await n.say('dialog');
    W.guard();
    const gate = await n.say('gate', { wait: false });
    await dialog.getByRole('button', { name: /^Publish v\d+$/ }).click();
    W.add({ what: 'UI publish clicked', flow: FLOW, version: draft?.version });
    const result = page.getByRole('dialog', { name: /^Published/ });
    await expect(result).toBeVisible({ timeout: 30000 });
    const checks = result.getByRole('list', { name: 'Gate checks' });
    for (const name of ['validation', 'prompts_active', 'walk']) await expect(checks.getByRole('listitem').filter({ hasText: name })).toBeVisible();
    await expect(checks.getByText('Passed')).toHaveCount(3);
    await gate.done();
    await n.say('result');
    await result.getByRole('button', { name: 'Close' }).click();
    if (draft) expect((await getFlow(a)).active, 'the draft is now the published version').toBe(draft.version);
    await expect(page.getByText('Published', { exact: true }).first()).toBeVisible();
    await n.say('after');
  } finally {
    n.write();
  }
});
