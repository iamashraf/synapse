// Source material for a later journey demo: its narration folder was removed in the demo reset; see demos/README.md
// Demo 06: confirm then action in the flow editor. Show the seeded confirm (request_freeze) and action (freeze_card) steps, try to wire the freeze around the confirmation (the check refuses it, unsaved, undone), then change the line spoken on the confirm step's `unclear` edge and save a draft. Role: admin.
// Product differences from the plan: (1) steps cannot be added and saved yet (new ids like confirm-1 are refused by the server), so the chain is seeded; (2) the "This tool changes state. The guard check applies." hint only shows for a field named `tool`, and no live step type has one
// (confirm and action use a text field `action`), so the guard is shown through the check's error instead; (3) the confirm step names the tool request_freeze and the action step names the call action freeze_card.
// Starts from the starter shape (seeds a draft by API when the newest version differs; flows/ backup and writes.json first). Leaves one new Draft. Refuses without DEMO_CONFIRM=1. Output: $DEMO_OUT/06-flow-confirm/. See demos/06-flow-confirm/README.md.
import { test, expect, signIn, useRole, CONSOLE, FIXTURES, pickOption } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk } from './narrate.mjs';
import { api, writes, ensureShape, getFlow, newest, getVersion, openLatest, selectStep, inspector, saveDraft, saveButton, FLOW } from './flows-lib.mjs';
import { endState, sameShape } from './flows-graph.mjs';

const ID = '06-flow-confirm';

test(`${ID} confirm then action, and the check that guards a state change`, async ({ kase }) => {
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
    const showConfirm = await n.say('confirm', { wait: false });
    await selectStep(page, 'freeze_confirm');
    await expect(inspector(page).getByLabel('action', { exact: true })).toHaveValue('request_freeze');
    await expect(inspector(page).getByRole('group', { name: 'yes to freeze' })).toBeVisible();
    await showConfirm.done();
    const showAction = await n.say('action', { wait: false });
    await selectStep(page, 'freeze');
    await expect(inspector(page).getByLabel('action', { exact: true })).toHaveValue('freeze_card');
    await expect(inspector(page).getByRole('group', { name: 'ok to card' })).toBeVisible();
    await showAction.done();
    // the guard: reach the freeze without a confirmed yes (unsaved, undone below)
    await selectStep(page, 'help');
    const guarding = await n.say('guard', { wait: false });
    await inspector(page).getByRole('button', { name: 'Delete edge timeout to bye' }).click();
    await page.getByRole('group', { name: 'Side panel' }).getByRole('button', { name: 'Steps', exact: true }).click();
    await page.getByRole('treeitem', { name: /^help, / }).click();
    await page.getByRole('button', { name: 'Connect', exact: true }).click();
    const form = page.getByRole('form', { name: 'Connect this step' });
    await pickOption(page, form.getByLabel('Target step'), 'freeze');
    await pickOption(page, form.getByLabel('Event'), 'timeout');
    await form.getByRole('button', { name: 'Add connection' }).click();
    await selectStep(page, 'freeze');
    await expect(inspector(page).getByText(/changes state and is reachable without a confirmed yes/)).toBeVisible({ timeout: 15000 });
    await expect(saveButton(page)).toHaveAttribute('aria-disabled', 'true');
    await guarding.done();
    const undoing = await n.say('undo', { wait: false });
    for (let i = 0; i < 2; i += 1) await page.getByRole('button', { name: 'Undo, Ctrl+Z' }).click();
    await expect(page.getByText('No changes to save.')).toBeVisible();
    await expect(page.getByText('No errors')).toBeVisible({ timeout: 15000 });
    await undoing.done();
    await selectStep(page, 'freeze_confirm');
    const editing = await n.say('edit', { wait: false });
    const group = inspector(page).getByRole('group', { name: 'unclear to card' });
    await group.scrollIntoViewIfNeeded();
    await pickOption(page, group.getByLabel('Line', { exact: true }), 'FREEZE_ASK_AGAIN');
    await expect(page.getByRole('complementary', { name: 'Edge settings' }).getByLabel('Line', { exact: true })).toContainText('Freeze ask again');
    await editing.done();
    await expect(page.getByText('No errors')).toBeVisible({ timeout: 15000 });
    const saving = await n.say('save', { wait: false });
    W.guard();
    await saveDraft(page);
    await saving.done();
    const top = FIXTURES ? undefined : newest(await getFlow(a));
    if (top) {
      W.add({ what: 'UI save draft', flow: FLOW, version: top.version });
      expect(top.state).toBe('candidate');
      expect(sameShape((await getVersion(a, top.version)).graph, endState('06')), 'the unclear edge now speaks FREEZE_ASK_AGAIN').toBe(true);
    }
  } finally {
    n.write();
  }
});
