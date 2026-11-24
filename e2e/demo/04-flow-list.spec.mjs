// Source material for a later journey demo: its narration folder was removed in the demo reset; see demos/README.md
// Demo 04: the call flows list, one flow's version history (states, SHA-256 fingerprint, copy) and opening a version. Read only: no writes, no model calls.
// Role: admin. Picks a live flow with at least two versions at run time. The clipboard is allowed for the console origin so the copy toast reads "Copied.".
// Refuses without DEMO_CONFIRM=1 (a fixture run against a local dev server may skip it). Output: $DEMO_OUT/04-flow-list/ (video, cues.json). See demos/04-flow-list/README.md.
import { test, expect, signIn, useRole, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk } from './narrate.mjs';
import { api } from './flows-lib.mjs';
import { pickFlowWithVersions } from './flows-graph.mjs';

const ID = '04-flow-list';

test(`${ID} the call flows list and a version history`, async ({ kase }) => {
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this drives the live console. Set DEMO_CONFIRM=1.');
  const { context, page } = await kase.open('admin');
  const n = narrator(kase, loadLines(ID), { page });
  try {
    const csrf = await signIn(context, 'admin');
    await context.grantPermissions(['clipboard-read', 'clipboard-write'], { origin: new URL(CONSOLE).origin });
    const pick = FIXTURES ? undefined : pickFlowWithVersions((await api(context, csrf).get('/api/flows')).json.items);
    if (!FIXTURES) expect(pick, 'a live flow with at least two versions').toBeTruthy();
    await page.goto(`${CONSOLE}/flows`);
    await useRole(page, 'admin');
    await expect(page.getByRole('heading', { name: 'Call flows', level: 1 })).toBeVisible();
    await n.marker();
    await n.say('intro');
    await expect(page.getByRole('table', { name: 'Call flows list' })).toBeVisible();
    for (const h of ['Published version', 'Phone numbers', 'Versions', 'Latest state']) await expect(page.getByRole('columnheader', { name: h })).toBeVisible();
    await n.say('list');
    const toggle = pick ? page.getByRole('button', { name: `Show versions of ${pick.name}` }) : page.getByRole('button', { name: /^Show versions of / }).first();
    await toggle.scrollIntoViewIfNeeded();
    const speaking = await n.say('expand', { wait: false });
    await toggle.click();
    await speaking.done();
    const history = page.getByRole('table', { name: /^Versions of / });
    await expect(history).toBeVisible();
    for (const h of ['Version', 'State', 'SHA-256', 'Created', 'By']) await expect(history.getByRole('columnheader', { name: h })).toBeVisible();
    await history.scrollIntoViewIfNeeded();
    await n.say('states');
    const copy = history.getByRole('button', { name: /^Copy full SHA-256 of v\d+$/ }).first();
    const sha = await n.say('sha', { wait: false });
    await copy.click();
    await expect(page.getByText('Copied.')).toBeVisible();
    await sha.done();
    const open = history.getByRole('link', { name: /^Open .+ v\d+$/ }).first();
    const opening = await n.say('open', { wait: false });
    await open.click();
    await expect(page.getByRole('button', { name: 'Add step' })).toBeVisible();
    await expect(page.getByRole('group', { name: 'Flow canvas' })).toBeVisible();
    await opening.done();
  } finally {
    n.write();
  }
});
