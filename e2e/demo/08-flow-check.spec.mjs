// Source material for a later journey demo: its narration folder was removed in the demo reset; see demos/README.md
// Demo 08: live validation in the flow editor. Delete a connection of an AI step (an event with no target), see the problem count and the step's error, undo, see "No errors". Nothing is saved.
// Role: admin. Works on the newest version of demo_studio_flow; if the flow does not exist yet, the spec first seeds the starter by API (backup of flows/ and writes.json before that write).
// The edit is undone in the page and never saved, so no cleanup is needed. Refuses without DEMO_CONFIRM=1. Output: $DEMO_OUT/08-flow-check/. See demos/08-flow-check/README.md.
import { test, expect, signIn, useRole, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk } from './narrate.mjs';
import { api, writes, getFlow, ensureShape, openLatest, selectStep, stepTab, inspector, saveButton, DEMO_FLOW, sid, noProblems } from './flows-lib.mjs';

const ID = '08-flow-check';

test(`${ID} live validation in the flow editor`, async ({ kase }) => {
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this drives the live console. Set DEMO_CONFIRM=1.');
  const { context, page } = await kase.open('admin');
  const n = narrator(kase, loadLines(ID), { page });
  const W = writes(kase.dir);
  try {
    const a = api(context, await signIn(context, 'admin'));
    if (!FIXTURES && !(await getFlow(a))) await ensureShape(a, W);
    await page.goto(`${CONSOLE}/flows`);
    await useRole(page, 'admin');
    await expect(page.getByRole('button', { name: `Show versions of ${DEMO_FLOW}` })).toBeVisible();
    await openLatest(page);
    await expect(noProblems(page)).toBeVisible({ timeout: 15000 });
    await n.marker();
    await n.say('intro');
    const help = sid('help');
    await selectStep(page, help);
    await stepTab(page, 'Connections');
    const edge = inspector(page).getByRole('button', { name: /^Delete edge timeout to / });
    const breaking = await n.say('break', { wait: false });
    await edge.click();
    await breaking.done();
    // a missing timeout target is a server check (event_missing): the fixture validator does not run it, so a fixture run only drives the clicks
    const pill = page.getByRole('button', { name: /^\d+ problems?$/ });
    if (!FIXTURES) {
      await expect(pill).toBeVisible({ timeout: 15000 });
      await expect(saveButton(page)).toHaveAttribute('aria-disabled', 'true');
      await expect(saveButton(page)).toHaveAccessibleDescription(/^Fix \d+ errors? before saving\.$/); // the Save reason is a tooltip now
    }
    await n.say('problems');
    if (!FIXTURES) {
      await pill.click(); // the Problems list opens at the top of the dock; each row jumps to its step
      await expect(page.getByRole('button', { name: `Go to ${help}` }).first()).toBeVisible();
      await stepTab(page, 'Parameters');
      await expect(inspector(page).getByText('Error', { exact: true }).first()).toBeVisible();
      await expect(inspector(page).getByText(/needs a target for timeout/).first()).toBeVisible();
    }
    await n.say('step');
    const fixing = await n.say('fix', { wait: false });
    await page.getByRole('button', { name: 'Undo, Ctrl+Z' }).click();
    await fixing.done();
    await expect(noProblems(page)).toBeVisible({ timeout: 15000 });
    await expect(saveButton(page)).toHaveAccessibleDescription('No changes to save.');
    await n.say('ok');
    await n.say('outro');
  } finally {
    n.write();
  }
});
