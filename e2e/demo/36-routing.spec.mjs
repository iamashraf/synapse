// Source material for a later journey demo: its narration folder was removed in the demo reset; see demos/README.md
// Demo 36: the Call routing panel on Settings: read the mode, switch it after a confirm, switch it back. Role: demo-admin-sup (the plain supervisor has no Settings link in its nav).
// Writes the routing mode twice (audited by the server) and restores it on screen, and again by API in `finally` if the page failed half way. No model spend, no call.
// Run (headed, from e2e/): DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/36-routing.spec.mjs   (clips first: scripts/demo_narration.sh 36-routing)
// Then: node scripts/demo_narrated_mux.mjs $DEMO_OUT/36-routing $DEMO_OUT/36-routing/admin.webm demos/36-routing/36-routing-demo.mp4
import { test, expect, signIn, useRole, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines } from './narrate.mjs';
import { guard, begin, getJson, putJson } from './sv-lib.mjs';

const ID = '36-routing';
const NAMES = { 0: 'Round robin', 1: 'Rules', 2: 'Scored, rules as fallback' };

test(`${ID} routing mode: switch it, confirm, switch it back`, async ({ kase }) => {
  guard({ fixtures: FIXTURES, consoleUrl: CONSOLE });
  const { context, page } = await kase.open('admin');
  const n = narrator(kase, loadLines(ID), { page });
  const logWrite = begin(kase.dir);
  let csrf = '', original;
  const radio = (mode) => page.locator(`input[name="routing-mode"][value="${mode}"]`);
  const current = async () => Number(await page.locator('input[name="routing-mode"]:checked').getAttribute('value'));
  const change = async (to) => {
    await radio(to).check();
    await page.getByRole('button', { name: 'Change routing mode' }).click();
  };
  try {
    csrf = await signIn(context, 'demo-admin-sup');
    await page.goto(`${CONSOLE}/settings`);
    await useRole(page, 'demo-admin-sup');
    const panel = page.getByRole('heading', { name: 'Call routing' });
    await expect(panel).toBeVisible();
    await panel.evaluate((el) => el.scrollIntoView({ block: 'start' })); // the panel is below the fold on load
    await n.marker();
    await n.say('intro');
    original = await current();
    await expect(page.getByText(`${NAMES[original]}`, { exact: false }).first()).toBeVisible();
    await expect(page.getByText('(Current)')).toHaveCount(1);
    await n.say('modes');
    await n.say('scope');

    const target = original === 0 ? 1 : 0;
    const talking = await n.say('pick', { wait: false });
    await change(target);
    const dialog = page.getByRole('dialog');
    await expect(dialog.getByText(`Routing changes from ${NAMES[original]} to ${NAMES[target]}.`)).toBeVisible();
    await talking.done();
    logWrite(`routing mode ${original} -> ${target}`);
    const saved = await n.say('saved', { wait: false });
    await dialog.getByRole('button', { name: `Switch to ${NAMES[target]}` }).click();
    await expect(page.getByText(`Routing mode is now ${NAMES[target]}.`)).toBeAttached();
    expect(await current()).toBe(target);
    await expect(page.getByText(/Last changed by .+ on /)).toBeVisible();
    await saved.done();

    const back = await n.say('restore', { wait: false });
    await change(original);
    logWrite(`routing mode ${target} -> ${original}`);
    await page.getByRole('dialog').getByRole('button', { name: `Switch to ${NAMES[original]}` }).click();
    await expect(page.getByText(`Routing mode is now ${NAMES[original]}.`)).toBeAttached();
    expect(await current()).toBe(original);
    await back.done();
    await n.say('end');
  } finally {
    n.write();
    if (!FIXTURES && original !== undefined && csrf) { // the page may have failed half way: put the mode back by API with a fresh version
      const now = await getJson(context, CONSOLE, '/api/routing/mode');
      if (now.mode !== original) { await putJson(context, CONSOLE, '/api/routing/mode', csrf, { mode: original, version: now.version }); logWrite(`finally: routing mode ${now.mode} -> ${original}`); }
      expect((await getJson(context, CONSOLE, '/api/routing/mode')).mode, 'routing mode restored').toBe(original);
    }
  }
});
