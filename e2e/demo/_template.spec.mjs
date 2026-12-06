// Template for a narrated demo spec. Copy to e2e/demo/<id>.spec.mjs and edit. Never run as is: playwright.config.mjs ignores files starting with "_".
import { test, expect, signIn, useRole, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk } from './narrate.mjs';

const ID = 'xx-template';

test(`${ID} what this demo shows`, async ({ kase }) => {
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this drives the live console. Set DEMO_CONFIRM=1.');
  const { context, page } = await kase.open('admin');
  const n = narrator(kase, loadLines(ID), { page });
  try {
    await signIn(context, 'admin');
    await page.goto(`${CONSOLE}/overview`);
    await useRole(page, 'admin');
    await n.marker();
    await n.say('intro');
    await expect(page.getByRole('main')).toBeVisible();
    const speaking = await n.say('look-at-cards', { wait: false });
    await page.getByRole('main').hover();
    await speaking.done();
  } finally {
    n.write();
  }
});
