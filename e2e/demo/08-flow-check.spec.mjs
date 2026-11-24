// Source material for a later journey demo: its narration folder was removed in the demo reset; see demos/README.md
// Demo 08: live validation in the flow editor. Delete a connection of an AI step (an event with no target), see the problem count and the step's error, undo, see "No errors". Nothing is saved.
// Role: admin. Works on the newest version of demo_studio_flow; if the flow does not exist yet, the spec first seeds the starter by API (backup of flows/ and writes.json before that write).
// The edit is undone in the page and never saved, so no cleanup is needed. Refuses without DEMO_CONFIRM=1. Output: $DEMO_OUT/08-flow-check/. See demos/08-flow-check/README.md.
import { test, expect, signIn, useRole, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk } from './narrate.mjs';
import { api, writes, getFlow, ensureShape, openLatest, selectStep, inspector, saveButton, FLOW } from './flows-lib.mjs';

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
    await expect(page.getByRole('button', { name: `Show versions of ${FLOW}` })).toBeVisible();
    await openLatest(page);
    await expect(page.getByText('No errors')).toBeVisible({ timeout: 15000 });
    await n.marker();
    await n.say('intro');
    await selectStep(page, 'help');
    const edge = inspector(page).getByRole('button', { name: /^Delete edge timeout to / });
    const breaking = await n.say('break', { wait: false });
    await edge.click();
    await breaking.done();
    await expect(page.getByText(/^\d+ problems?$/)).toBeVisible({ timeout: 15000 });
    await expect(page.getByText(/Fix \d+ errors? before saving\./)).toBeVisible();
    await expect(saveButton(page)).toHaveAttribute('aria-disabled', 'true');
    await n.say('problems');
    await selectStep(page, 'help');
    await expect(inspector(page).getByText('Error', { exact: true })).toBeVisible();
    await expect(inspector(page).getByText(/needs a target for timeout/)).toBeVisible();
    await n.say('step');
    const fixing = await n.say('fix', { wait: false });
    await page.getByRole('button', { name: 'Undo, Ctrl+Z' }).click();
    await fixing.done();
    await expect(page.getByText('No errors')).toBeVisible({ timeout: 15000 });
    await expect(page.getByText('No changes to save.')).toBeVisible();
    await n.say('ok');
    await n.say('outro');
  } finally {
    n.write();
  }
});
