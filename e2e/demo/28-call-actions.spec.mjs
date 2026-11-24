// Source material for a later journey demo: its narration folder was removed in the demo reset; see demos/README.md
// Demo 28: the Account actions panel of an ended lost-card call: freeze read back, caller confirmed, card frozen. Role: supervisor. Read only: no call, no model spend, no write.
// Needs an ended call on the main or lost_card line whose card freeze ran (run demo 01 or 02 first, or set DEMO_CALL_ID). Opening a call's actions writes one audit row each time (the detail page does it too), so the search is limited to those lines and 6 checks.
// Run (headed, from e2e/): DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/28-call-actions.spec.mjs   (clips first: scripts/demo_narration.sh 28-call-actions)
// Then: node scripts/demo_narrated_mux.mjs $DEMO_OUT/28-call-actions $DEMO_OUT/28-call-actions/supervisor.webm demos/28-call-actions/28-call-actions-demo.mp4
import { test, expect, signIn, useRole, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines } from './narrate.mjs';
import { guard, begin, getJson, pickEnded } from './sv-lib.mjs';

const ID = '28-call-actions';

test(`${ID} call actions: freeze read back, confirmed, frozen`, async ({ kase }) => {
  guard({ fixtures: FIXTURES, consoleUrl: CONSOLE });
  const { context, page } = await kase.open('supervisor');
  const n = narrator(kase, loadLines(ID), { page });
  begin(kase.dir);
  try {
    await signIn(context, 'supervisor');
    const cid = FIXTURES ? process.env.DEMO_CALL_ID : await pickEnded(context, CONSOLE, {
      what: 'ended lost-card call with a card freeze', max: 6, filter: (c) => ['main', 'lost_card'].includes(c.line),
      accept: async (c) => (await getJson(context, CONSOLE, `/api/calls/${c.id}/actions`)).items.some((a) => a.action === 'freeze_card' && a.outcome === 'done'),
    });
    await page.goto(`${CONSOLE}/wall/${cid}`);
    await useRole(page, 'supervisor');
    const panel = page.getByTestId('call-actions');
    await expect(page.getByRole('heading', { name: 'Account actions' })).toBeVisible();
    await n.marker();
    await n.say('intro');
    await panel.scrollIntoViewIfNeeded();
    await expect(page.getByRole('columnheader', { name: 'Outcome' })).toBeVisible();
    await n.say('what');
    for (const action of ['request_freeze', 'confirm_freeze', 'freeze_card']) await expect(panel.locator(`[data-testid="call-actions-row"][data-action="${action}"]`), action).toHaveCount(1);
    for (const action of ['request_freeze', 'confirm_freeze', 'freeze_card']) await expect(panel.locator(`[data-action="${action}"][data-outcome="done"]`), `${action} is done`).toBeVisible();
    await expect(panel.getByText('Freeze read back')).toBeVisible();
    await expect(panel.getByText('Caller confirmed the freeze')).toBeVisible();
    await expect(panel.getByText('Card frozen')).toBeVisible();
    await n.say('freeze');
    await expect(panel.locator('[data-outcome="refused"]'), 'every action is done').toHaveCount(0);
    await expect(panel.getByRole('button'), 'the panel is read only').toHaveCount(0);
    await n.say('outcomes');
    await expect(page.getByText('Not a live card status.')).toBeVisible();
    await n.say('footer');
    await n.say('private');
    await n.say('end');
  } finally {
    n.write();
  }
});
