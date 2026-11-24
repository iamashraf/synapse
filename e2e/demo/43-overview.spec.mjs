// Source material for a later journey demo: its narration folder was removed in the demo reset; see demos/README.md
// Demo 43: the Overview page: one card per area, and the recent audit rows. Read only.
// Run: DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/43-overview.spec.mjs   (offline: DEMO_FIXTURES=1)
import { test, expect, signIn, useRole, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk } from './narrate.mjs';

const ID = '43-overview';

test(`${ID} overview cards and recent audit`, async ({ kase }) => {
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this drives the live console. Set DEMO_CONFIRM=1.');
  // admin+supervisor: a plain admin has no cost, quality or audit permission, so those cards would be missing
  const { context, page } = await kase.open('admin');
  const n = narrator(kase, loadLines(ID), { page });
  try {
    await signIn(context, 'demo-admin-sup');
    await page.goto(`${CONSOLE}/overview`);
    await useRole(page, 'demo-admin-sup');
    await expect(page.getByRole('heading', { level: 1, name: 'Overview' })).toBeVisible();
    await expect(page.getByText('Console API healthy')).toBeVisible();
    // actor ids (staff ids) never show in clear on video
    await page.evaluate(() => { new MutationObserver(() => { for (const el of document.querySelectorAll('table[aria-label="Recent audit rows"] td:nth-child(2), table[aria-label="Audit log"] td:nth-child(2)')) el.style.filter = 'blur(6px)'; }).observe(document.body, { childList: true, subtree: true }); });
    await n.marker();
    await n.say('intro');

    for (const [title, line] of [['Flows', 'flows'], ['Phone numbers', 'lines'], ['Specialist agents', 'agents'], ['LLM cost, last 7 days', 'cost'], ['Quality', 'quality']]) {
      const h = page.getByRole('heading', { level: 2, name: title });
      await expect(h).toBeVisible();
      await h.scrollIntoViewIfNeeded();
      await h.hover();
      await n.say(line);
    }

    const audit = page.getByRole('heading', { level: 2, name: 'Recent audit' });
    await audit.evaluate((el) => el.scrollIntoView({ block: 'start' }));
    await expect(page.getByText(/^Chain (intact|off|broken|unreadable)$/)).toBeVisible();
    await expect(page.getByRole('table', { name: 'Recent audit rows' })).toBeVisible();
    await n.say('audit');

    await page.getByRole('link', { name: 'Open audit log' }).click(); // in-app click: the card's own link
    await expect(page.getByRole('heading', { level: 1, name: 'Audit log' })).toBeVisible();
    await expect(page.getByRole('table', { name: 'Audit log' })).toBeVisible();
    await page.waitForTimeout(1500);
    await n.say('outro');
  } finally {
    n.write();
  }
});
