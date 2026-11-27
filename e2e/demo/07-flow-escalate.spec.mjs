// Source material for a later journey demo: its narration folder was removed in the demo reset; see demos/README.md
// Demo 07: send a failure edge to a person. Delete the timeout connection of the AI step `help`, connect timeout to the seeded Hand-to-a-person step `human` (queue general), save a draft. Role: admin.
// Product difference from the plan: a step cannot be added and saved yet (the editor's new step ids like escalate-1 are refused by the server), so the escalate step comes from the seeded starter and the demo re-points an edge to it.
// Starts from the starter shape (seeds a draft by API when the newest version differs; flows/ backup and writes.json first). Leaves one new Draft. Refuses without DEMO_CONFIRM=1.
// Output: $DEMO_OUT/07-flow-escalate/. See demos/07-flow-escalate/README.md.
import { test, expect, signIn, useRole, CONSOLE, FIXTURES, pickOption } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk } from './narrate.mjs';
import { api, writes, ensureShape, getFlow, newest, getVersion, openLatest, selectStep, inspector, saveDraft, FLOW } from './flows-lib.mjs';
import { endState, sameShape } from './flows-graph.mjs';

const ID = '07-flow-escalate';

test(`${ID} send a timeout to a person and save a draft`, async ({ kase }) => {
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this writes a draft to the live flow store. Set DEMO_CONFIRM=1.');
  const { context, page } = await kase.open('admin');
  const n = narrator(kase, loadLines(ID), { page });
  const W = writes(kase.dir);
  try {
    const a = api(context, await signIn(context, 'admin'));
    W.guard(); // fails now, before the marker, unless DEMO_FLOWS_DIR points at the live flows/
    await ensureShape(a, W);
    await page.goto(`${CONSOLE}/flows`);
    await useRole(page, 'admin');
    await expect(page.getByRole('button', { name: `Show versions of ${FLOW}` })).toBeVisible();
    await openLatest(page);
    await expect(page.getByText('No errors')).toBeVisible({ timeout: 15000 });
    await n.marker();
    await n.say('intro');
    const showing = await n.say('human', { wait: false });
    await selectStep(page, 'human');
    await expect(inspector(page).getByLabel('queue', { exact: true })).toHaveValue('general');
    await showing.done();
    await selectStep(page, 'help');
    const deleting = await n.say('delete', { wait: false });
    await inspector(page).getByRole('button', { name: 'Delete edge timeout to bye' }).click();
    await expect(page.getByText(/^\d+ problems?$/)).toBeVisible({ timeout: 15000 });
    await deleting.done();
    const connecting = await n.say('connect', { wait: false });
    await page.getByRole('group', { name: 'Side panel' }).getByRole('button', { name: 'Steps', exact: true }).click();
    await page.getByRole('treeitem', { name: /^help, / }).click();
    await page.getByRole('button', { name: 'Connect', exact: true }).click();
    const form = page.getByRole('form', { name: 'Connect this step' });
    await pickOption(page, form.getByLabel('Target step'), 'human');
    await pickOption(page, form.getByLabel('Event'), 'timeout');
    await form.getByRole('button', { name: 'Add connection' }).click();
    await expect(page.getByText('Edge added: help to human')).toBeAttached();
    await connecting.done();
    await expect(page.getByText('No errors')).toBeVisible({ timeout: 15000 });
    await n.say('check');
    const saving = await n.say('save', { wait: false });
    W.guard();
    await saveDraft(page);
    await saving.done();
    const top = FIXTURES ? undefined : newest(await getFlow(a));
    if (top) {
      W.add({ what: 'UI save draft', flow: FLOW, version: top.version });
      expect(top.state).toBe('candidate');
      expect(sameShape((await getVersion(a, top.version)).graph, endState('07')), 'help timeout now goes to human').toBe(true);
    }
  } finally {
    n.write();
  }
});
