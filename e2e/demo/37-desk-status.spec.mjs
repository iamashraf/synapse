// Source material for a later journey demo: its narration folder was removed in the demo reset; see demos/README.md
// Demo 37: an agent sets the desk status: Ready, Away with a reason, Offline. No call, no model spend.
// Changes one live thing: the staff user's presence (demo-agent-1). The spec ends with the status Offline. Refuses without DEMO_CONFIRM=1.
// Before the take: demo-agent-1 must be signed out of the desk elsewhere. Clips: scripts/demo_narration.sh 37-desk-status.
// Run (headed, from e2e/): DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/37-desk-status.spec.mjs
// Then: node scripts/demo_narrated_mux.mjs $DEMO_OUT/37-desk-status $DEMO_OUT/37-desk-status/agent.webm demos/37-desk-status/37-desk-status-demo.mp4
import { test, expect, signIn, useRole, CONSOLE, FIXTURES, pickOptionByLabel } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk } from './narrate.mjs';
import { setStatus, statusButton } from './desk-common.mjs';

const ID = '37-desk-status';

test(`${ID} desk status: Ready, Away with a reason, Offline`, async ({ kase }) => {
  test.setTimeout(5 * 60 * 1000);
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this drives the live console and changes a staff status. Set DEMO_CONFIRM=1.');
  const { context, page } = await kase.open('agent');
  const n = narrator(kase, loadLines(ID), { page });
  try {
    await signIn(context, 'agent');
    await page.goto(`${CONSOLE}/desk`);
    await useRole(page, 'agent');
    await expect(page.getByRole('heading', { name: 'Agent desk' })).toBeVisible();
    await n.marker();
    await n.say('intro');

    // start from Offline, whatever the last take left (a click on the pressed status does nothing)
    await setStatus(page, kase.dir, 'Offline');
    await expect(page.getByText('You are offline')).toBeVisible();
    await expect(page.getByText('Set your status to Ready to be offered calls and chats.')).toBeVisible();
    await n.say('offline');

    await setStatus(page, kase.dir, 'Ready');
    await expect(page.getByText('No one is waiting for you')).toBeVisible();
    await n.say('ready');

    await statusButton(page, 'Away').click();
    const dialog = page.getByRole('dialog');
    await expect(dialog.getByText('Why are you away')).toBeVisible();
    await expect(dialog.getByText('Pick a reason. Your supervisor sees it.')).toBeVisible();
    await n.say('away-dialog');
    await pickOptionByLabel(page, dialog.getByLabel('Reason'), 'Break');
    await dialog.getByRole('button', { name: 'Go away' }).click();
    await expect(statusButton(page, 'Away')).toHaveAttribute('aria-pressed', 'true');
    await expect(page.getByTestId('desk-away-reason')).toHaveText('Away: Break');
    await expect(page.getByText('You are away')).toBeVisible();
    await n.say('away');

    await setStatus(page, kase.dir, 'Offline');
    await expect(page.getByText('You are offline')).toBeVisible();
    await n.say('outro');
  } finally {
    n.write();
    // leave the staff user not Ready for the next take
    await statusButton(page, 'Offline').click({ timeout: 5000 }).catch(() => {});
  }
});
