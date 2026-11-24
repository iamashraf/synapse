// Source material for a later journey demo: its narration folder was removed in the demo reset; see demos/README.md
// Demo 11: reject a draft of demo_studio_flow with a reason (a reason is required). Role: admin.
// Needs a Draft as the newest version: when it is not, the spec first adds one by API (the same content again as a new version; flows/ backup and writes.json before any write).
// Leaves one Rejected version (versions cannot be deleted). Refuses without DEMO_CONFIRM=1. Output: $DEMO_OUT/11-flow-reject/. See demos/11-flow-reject/README.md.
import { test, expect, signIn, useRole, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk } from './narrate.mjs';
import { api, writes, ensureCandidate, getFlow, openLatest, FLOW } from './flows-lib.mjs';

const ID = '11-flow-reject';
const REASON = 'Demo: this draft is not needed.';

test(`${ID} reject a draft with a reason`, async ({ kase }) => {
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this rejects a version in the live flow store. Set DEMO_CONFIRM=1.');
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
    const reject = page.getByRole('button', { name: 'Reject…' });
    await expect(reject).toBeVisible();
    await n.marker();
    await n.say('intro');
    await reject.click();
    const dialog = page.getByRole('dialog').or(page.getByRole('alertdialog'));
    await expect(dialog.getByText(/is marked Rejected and cannot be published or bound to a phone number/)).toBeVisible();
    await n.say('dialog');
    const reasoning = await n.say('reason', { wait: false });
    await dialog.getByRole('button', { name: /^Reject v\d+$/ }).click(); // no reason yet: refused in the dialog
    await expect(dialog.getByText('Say why.')).toBeVisible();
    await dialog.getByLabel('Reason').fill(REASON);
    await reasoning.done();
    W.guard();
    const finishing = await n.say('done', { wait: false });
    await dialog.getByRole('button', { name: /^Reject v\d+$/ }).click();
    W.add({ what: 'UI reject clicked', flow: FLOW, version: draft?.version, reason: REASON });
    await expect(dialog).toBeHidden({ timeout: 20000 });
    await expect(page.getByText('Rejected', { exact: true }).first()).toBeVisible();
    await expect(page.getByRole('button', { name: 'Reject…' })).toHaveCount(0);
    if (draft) expect((await getFlow(a)).versions.find((v) => v.version === draft.version).state).toBe('rejected');
    await finishing.done();
  } finally {
    n.write();
  }
});
