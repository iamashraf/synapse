// Demo flow-steps: narrated, one seat (admin). The step kinds of a flow in the editor: an AI step with the knowledge search, a confirm that guards a state
// change, an action, and a hand to a person. The live check refuses a route that reaches the action without a confirmed yes (unsaved, undone); the publish
// gate walks every route. Storyboard: demos/flow-steps/README.md. Written against the current console (features/flows), not run live.
// Rescoped from the plan ("each step proven by a test call"): a test call to the confirm step would freeze a demo card and one to the escalate step needs a
// person at a desk, so the proof is the live check and the gate's route walk (no model call, no customer). See the README.
// SEEDS (API, flows/ backed up first, logged in writes.json): bd05_steps, a copy of the lost-card starter, as a candidate. The take PUBLISHES it from the
// bar (the gate runs) and leaves it published and bound to no phone number. A retake seeds a new candidate on top.
// Refuses without DEMO_CONFIRM=1 and DEMO_FLOWS_DIR (the live stack's flows/).
// Run (headed, from e2e/): DEMO_CONFIRM=1 DEMO_FLOWS_DIR=<main>/flows npx playwright test -c demo/playwright.config.mjs --headed demo/flow-steps.spec.mjs
import { test, expect, pickOption, FIXTURES } from './lib.mjs';
import { api, writes, getFlow, newest, openLatest, selectStep, stepTab, connection, inspector, field, saveButton, noProblems } from './flows-lib.mjs';
import { STARTER } from './flows-graph.mjs';
import { guardConfirm, openAs, reload, ensureLadder } from './bd-lib.mjs';
import { clearPointer, pointAt } from './ui.mjs';

const ID = 'flow-steps';
const FLOW = 'bd05_steps';
const GRAPH = { ...STARTER, flow: FLOW, description: 'Throwaway flow for the demo Flow steps. Never bound to a phone number.' };

test(`${ID} knowledge, confirm and hand-to-a-person steps, the live check and the gate`, async ({ kase }) => {
  test.skip(FIXTURES, 'live only: the fixture console has no bd05_steps flow');
  guardConfirm('this seeds a throwaway flow and publishes a version in the live flow store');
  const { context, page, n, csrf } = await openAs(kase, ID, 'admin', '/flows');
  const W = writes(kase.dir);
  try {
    const a = api(context, csrf);
    await ensureLadder(a, W, [{ graph: GRAPH, state: 'candidate' }]);
    const draft = newest(await getFlow(a, FLOW));
    expect(draft.state, 'the newest version is a candidate').toBe('candidate');
    await reload(page, '/flows');
    await expect(page.getByRole('button', { name: `Show versions of ${FLOW}` })).toBeVisible({ timeout: 30000 });
    await openLatest(page, FLOW);
    await expect(noProblems(page)).toBeVisible({ timeout: 15000 });
    const canvas = page.getByRole('group', { name: 'Flow canvas' });
    const step = (id) => canvas.getByRole('button', { name: new RegExp(`^${id}, `) });
    // a beat whose action moves the layout (the dock opens, the toolbar shifts) drops the spotlight first and lights the result where it now is
    const relight = async (change, target) => { await clearPointer(page); await change(); await pointAt(page, target, { pad: 3 }); }; // tight: dock rows and toolbar pills sit close together
    await n.marker();

    await n.point('title', canvas, { hold: 600 });
    const knowledge = inspector(page).getByRole('group', { name: 'Tools', exact: true }).getByText(/knowledge/i).first();
    await n.show('ai', step('help'), () => relight(async () => {
      await selectStep(page, 'help'); await stepTab(page, 'Parameters');
      await expect(knowledge).toBeVisible();
    }, knowledge), { actAt: 1200, hold: 1500 });

    await n.show('confirm', step('freeze_confirm'), async () => {
      await selectStep(page, 'freeze_confirm');
      await expect(field(page, 'Action')).toHaveValue('request_freeze');
    }, { actAt: 1500, hold: 1200 });

    await n.show('action', step('freeze'), async () => {
      await selectStep(page, 'freeze_confirm'); await stepTab(page, 'Connections');
      await expect(connection(page, 'yes', 'freeze')).toBeVisible(); // the only way in is a confirmed yes
      await selectStep(page, 'freeze'); await stepTab(page, 'Parameters');
      await expect(field(page, 'Action')).toHaveValue('freeze_card');
    }, { actAt: 1800, hold: 1200 });

    // the guard: help's timeout goes straight to the freeze (unsaved, undone below)
    await selectStep(page, 'help'); await stepTab(page, 'Connections');
    await n.show('guard', inspector(page), async () => {
      await inspector(page).getByRole('button', { name: 'Delete edge timeout to bye' }).click();
      await inspector(page).getByRole('button', { name: 'Add connection', exact: true }).click();
      const form = inspector(page).getByRole('form', { name: 'Connect this step' });
      await pickOption(page, form.getByLabel('Target step'), 'freeze');
      await pickOption(page, form.getByLabel('Event'), 'timeout');
      await form.getByRole('button', { name: 'Add connection' }).click();
      await expect(connection(page, 'timeout', 'freeze')).toBeVisible();
    }, { actAt: 900, hold: 800 });
    await selectStep(page, 'freeze');
    const refusal = inspector(page).getByText(/changes state and is reachable without a confirmed yes/);
    await expect(refusal).toBeVisible({ timeout: 15000 });
    await expect(saveButton(page)).toHaveAttribute('aria-disabled', 'true');
    await n.point('blocked', inspector(page).locator('ul.flows-inspector-issues'), { hold: 1800, pad: 3 }); // both errors, not the first line only

    await n.show('undo', page.getByRole('button', { name: 'Undo, Ctrl+Z' }), () => relight(async () => {
      for (let i = 0; i < 2; i += 1) await page.getByRole('button', { name: 'Undo, Ctrl+Z' }).click();
      await expect(saveButton(page)).toHaveAccessibleDescription('No changes to save.');
      await expect(noProblems(page)).toBeVisible({ timeout: 15000 });
    }, noProblems(page)), { actAt: 1000, hold: 1200 });

    await n.show('human', step('human'), async () => {
      await selectStep(page, 'human'); await stepTab(page, 'Parameters');
      await expect(field(page, 'Queue')).toHaveValue('general');
    }, { actAt: 1500, hold: 1200 });

    const bar = page.getByRole('toolbar', { name: 'Flow' });
    const publish = bar.getByRole('button', { name: /^Publish v\d+$/ });
    const dialog = page.getByRole('dialog', { name: /^Publish .+ v\d+\?$/ });
    W.guard();
    W.add({ what: 'UI publish clicked', flow: FLOW, version: draft.version });
    await n.show('publish', publish, async () => {
      await clearPointer(page); await publish.click();
      await dialog.getByRole('button', { name: /^Publish v\d+$/ }).click();
      const result = page.getByRole('dialog', { name: /^Published/ });
      await expect(result).toBeVisible({ timeout: 30000 });
      const checks = result.getByRole('list', { name: 'Gate checks' });
      await expect(checks.getByText('Every route can be walked')).toBeVisible();
      await expect(checks.getByText('Passed', { exact: true }).first()).toBeVisible();
      await expect(checks.getByText('Failed', { exact: true })).toHaveCount(0);
    }, { actAt: 1800, hold: 3000 });
    expect((await getFlow(a, FLOW)).active, 'the seeded version is published').toBe(draft.version);
    await page.getByRole('dialog', { name: /^Published/ }).getByRole('button', { name: 'Close' }).click();
    await n.point('close', canvas, { hold: 800 });
  } finally {
    n.write();
  }
});
