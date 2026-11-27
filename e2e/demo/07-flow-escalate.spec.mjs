// Source material for a later journey demo: its narration folder was removed in the demo reset; see demos/README.md
// Demo 07: send a failure edge to a person. Delete the timeout connection of the AI step `help`, connect timeout to the seeded Hand-to-a-person step `human` (queue general), save a draft. Role: admin.
// The escalate step comes from the seeded starter and the demo re-points an edge to it (j7 adds the step on camera instead). Selectors follow the redesigned editor.
// Starts from the starter shape (seeds a draft by API when the newest version differs; flows/ backup and writes.json first). Leaves one new Draft. Refuses without DEMO_CONFIRM=1.
// Output: $DEMO_OUT/07-flow-escalate/. See demos/07-flow-escalate/README.md.
import { test, expect, signIn, useRole, CONSOLE, FIXTURES, pickOption } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk } from './narrate.mjs';
import { api, writes, ensureShape, getFlow, newest, getVersion, openLatest, selectStep, stepTab, connection, inspector, field, saveDraft, FLOW, DEMO_FLOW, sid, noProblems } from './flows-lib.mjs';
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
    await expect(page.getByRole('button', { name: `Show versions of ${DEMO_FLOW}` })).toBeVisible();
    await openLatest(page);
    await expect(noProblems(page)).toBeVisible({ timeout: 15000 });
    await n.marker();
    await n.say('intro');
    const help = sid('help');
    const showing = await n.say('human', { wait: false });
    await selectStep(page, 'human');
    const queue = field(page, 'Queue');
    await (FIXTURES ? expect(queue).toContainText('general') : expect(queue).toHaveValue('general')); // live: a text box (queue is a free name); fixture: a Select
    await showing.done();
    await selectStep(page, help);
    await stepTab(page, 'Connections');
    const deleting = await n.say('delete', { wait: false });
    await inspector(page).getByRole('button', { name: 'Delete edge timeout to bye' }).click();
    if (!FIXTURES) await expect(page.getByRole('button', { name: /^\d+ problems?$/ })).toBeVisible({ timeout: 15000 }); // a missing timeout target is a server check (event_missing); the fixture validator does not run it
    await deleting.done();
    const connecting = await n.say('connect', { wait: false });
    await inspector(page).getByRole('button', { name: 'Add connection', exact: true }).click();
    const form = inspector(page).getByRole('form', { name: 'Connect this step' });
    await pickOption(page, form.getByLabel('Target step'), 'human');
    await pickOption(page, form.getByLabel('Event'), 'timeout');
    await form.getByRole('button', { name: 'Add connection' }).click();
    await expect(page.getByText(`Edge added: ${help} to human`)).toBeAttached();
    await expect(connection(page, 'timeout', 'human')).toBeVisible();
    await connecting.done();
    await expect(noProblems(page)).toBeVisible({ timeout: 15000 });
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
