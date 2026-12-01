// Demo reject-a-draft: narrated, one seat (admin). A candidate version of the throwaway flow `bd03_reject` is rejected from the editor bar: the dialog
// refuses an empty reason, the admin types one, the version becomes Rejected and loses its Publish button. Storyboard: demos/reject-a-draft/README.md.
// Written against the current console (features/flows: PublishControls, messages.reject), not run live.
// SEEDS (API, flows/ backed up first, logged in writes.json): bd03_reject with a newest version that is a candidate. A retake seeds a new one, because a
// rejected version stays rejected. Leaves: one Rejected version per take. Refuses without DEMO_CONFIRM=1 and DEMO_FLOWS_DIR (the live stack's flows/).
// Run (headed, from e2e/): DEMO_CONFIRM=1 DEMO_FLOWS_DIR=<main>/flows npx playwright test -c demo/playwright.config.mjs --headed demo/reject-a-draft.spec.mjs
import { readFileSync } from 'node:fs';
import { test, expect, FIXTURES } from './lib.mjs';
import { api, writes, getFlow, newest, openLatest, FLOWS_DIR } from './flows-lib.mjs';
import { guardConfirm, openAs, reload, ensureLadder, throwaway } from './bd-lib.mjs';
import { clearPointer } from './ui.mjs';

const ID = 'reject-a-draft';
const FLOW = 'bd03_reject';
const REASON = 'Not needed: the front step already covers it.';
const GRAPH = throwaway(FLOW, 'Throwaway flow for the demo Reject a draft. Never bound to a phone number.');

test(`${ID} reject a draft with a reason`, async ({ kase }) => {
  test.skip(FIXTURES, 'live only: the fixture console has no bd03_reject flow');
  guardConfirm('this seeds a throwaway flow and rejects a version in the live flow store');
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
    const reject = page.getByRole('button', { name: 'Reject…' });
    await expect(reject).toBeVisible();
    await n.marker();

    await n.point('title', page.getByRole('toolbar', { name: 'Flow' }), { hold: 600 });
    const dialog = page.getByRole('dialog').or(page.getByRole('alertdialog'));
    await n.show('reject', reject, async () => { await clearPointer(page); await reject.click(); await expect(dialog).toBeVisible(); }, { actAt: 1800 });
    const effect = dialog.getByText(/is marked Rejected and cannot be published or bound to a phone number/);
    await expect(effect).toBeVisible();
    await n.point('dialog', effect, { hold: 1500 });

    const confirm = dialog.getByRole('button', { name: /^Reject v\d+$/ });
    await n.show('empty', confirm, async () => { await clearPointer(page); await confirm.click(); await expect(dialog.getByText('Say why.')).toBeVisible(); }, { actAt: 1500, hold: 1500 });
    const reasonBox = dialog.getByLabel('Reason');
    await n.show('reason', reasonBox, async () => { await reasonBox.click(); await reasonBox.pressSequentially(REASON, { delay: 40 }); }, { actAt: 1200 });

    W.guard();
    W.add({ what: 'UI reject clicked', flow: FLOW, version: draft.version, reason: REASON });
    await n.show('confirm', confirm, async () => { await clearPointer(page); await confirm.click(); await expect(dialog).toBeHidden({ timeout: 20000 }); }, { actAt: 1000 });

    const pill = page.getByText('Rejected', { exact: true }).first();
    await expect(pill).toBeVisible();
    await expect(page.getByRole('button', { name: 'Reject…' })).toHaveCount(0);
    await expect(page.getByRole('button', { name: /^Publish v\d+$/ })).toHaveCount(0);
    expect(newest(await getFlow(a, FLOW)).state).toBe('rejected');
    await n.point('state', pill, { hold: 1500 });

    // the reason is in the flow's own audit record (flows/audit.jsonl), not in the console's closed-code audit rows
    const rows = readFileSync(`${FLOWS_DIR}/audit.jsonl`, 'utf8').trim().split('\n').map((l) => JSON.parse(l));
    expect(rows.findLast((r) => r.action === 'reject' && r.flow === FLOW)?.reason, 'the reason is kept in flows/audit.jsonl').toBe(REASON);
    const back = page.getByRole('tablist', { name: 'View' }).getByRole('tab', { name: 'Versions' });
    await n.show('versions', back, async () => {
      await clearPointer(page); await back.click();
      await expect(page.getByRole('table', { name: `Versions of ${FLOW}` }).getByText('Rejected').first()).toBeVisible();
    }, { actAt: 1500, hold: 2200 });
  } finally {
    n.write();
  }
});
