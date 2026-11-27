// Source material for a later journey demo: its narration folder was removed in the demo reset; see demos/README.md
// Demo 05: edit the AI step of demo_studio_flow in the flow editor (Opening line, Turn limit), see the Tools checklist, save a draft. Role: admin.
// Selectors follow the redesigned editor (canvas card click, dock Parameters tab, friendly field labels). Folded into j7 chapter "Add a step".
// Starts from the starter shape: when the newest version differs, the spec first seeds a draft with the starter graph by API (flows/ backup and writes.json before any write). Leaves one new Draft version.
// Refuses without DEMO_CONFIRM=1. Output: $DEMO_OUT/05-flow-knowledge/. See demos/05-flow-knowledge/README.md.
import { test, expect, signIn, useRole, CONSOLE, FIXTURES, pickOption } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk } from './narrate.mjs';
import { api, writes, ensureShape, getFlow, newest, getVersion, openLatest, selectStep, inspector, saveDraft, FLOW, DEMO_FLOW, sid } from './flows-lib.mjs';
import { endState, sameShape } from './flows-graph.mjs';

const ID = '05-flow-knowledge';

test(`${ID} edit an AI step and save a draft`, async ({ kase }) => {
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
    await n.marker();
    await expect(page.getByRole('group', { name: 'Flow canvas' })).toBeVisible();
    await n.say('intro');
    const selecting = await n.say('select', { wait: false });
    await selectStep(page, sid('help'));
    await selecting.done();
    const panel = inspector(page);
    const choosing = await n.say('line', { wait: false });
    await pickOption(page, panel.getByLabel('Opening line', { exact: true }), 'GREETING');
    await expect(panel.getByText(/Hello, you.re through to /)).toBeVisible();
    await choosing.done();
    const limit = panel.getByLabel('Turn limit', { exact: true });
    await limit.scrollIntoViewIfNeeded();
    const typing = await n.say('limit', { wait: false });
    await limit.fill('50');
    await limit.press('Tab'); // the value commits on blur
    await expect(panel.getByText('Between 1 and 500.')).toBeVisible();
    await typing.done();
    // Tools is a checklist now (was a read-only JSON box): the agent's own tools first, a count "N of M".
    await expect(panel.getByRole('group', { name: 'Tools', exact: true })).toBeVisible();
    await expect(panel.getByText(/^\d+ of \d+$/)).toBeVisible();
    await n.say('tools');
    await expect(page.getByText('Unsaved changes')).toBeVisible();
    await expect(page.getByText('No problems', { exact: true })).toBeVisible({ timeout: 15000 });
    const saving = await n.say('save', { wait: false });
    W.guard();
    await saveDraft(page);
    await saving.done();
    const top = FIXTURES ? undefined : newest(await getFlow(a));
    if (top) {
      W.add({ what: 'UI save draft', flow: FLOW, version: top.version });
      expect(top.state).toBe('candidate');
      expect(sameShape((await getVersion(a, top.version)).graph, endState('05')), 'the saved draft has the edited entry line and turn limit').toBe(true);
    }
    await expect(page.getByText('Draft', { exact: true }).first()).toBeVisible();
    await n.say('saved');
  } finally {
    n.write();
  }
});
