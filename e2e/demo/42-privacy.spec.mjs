// Source material for a later journey demo: its narration folder was removed in the demo reset; see demos/README.md
// Demo 42: a superuser erases one demo customer (memory, voiceprint, consent) and finds the audit row.
// IRREVERSIBLE for that persona: reseed afterwards with DEMO_RESEED_CONFIRM=1 scripts/demo_reseed.sh (demos/reseed-demo-callers.md).
// Run: DEMO_CONFIRM=1 DEMO_ERASE_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/42-privacy.spec.mjs   (offline: DEMO_FIXTURES=1)
import { writeFileSync } from 'node:fs';
import { test, expect, signIn, useRole, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk } from './narrate.mjs';
import { typeSlow } from './ui.mjs';

const ID = '42-privacy';
const PERSONA = process.env.DEMO_ERASE_CUSTOMER ?? 'C2003'; // only a demo persona C2001 to C2003: never a real customer id

test(`${ID} erase one customer`, async ({ kase }) => {
  if (!fixtureRunOk(FIXTURES, CONSOLE) && (process.env.DEMO_CONFIRM !== '1' || process.env.DEMO_ERASE_CONFIRM !== '1')) throw new Error('refused: this erases a customer on the live console for good. Set DEMO_CONFIRM=1 and DEMO_ERASE_CONFIRM=1.');
  if (!/^C200[1-3]$/.test(PERSONA)) throw new Error('DEMO_ERASE_CUSTOMER must be a demo persona: C2001, C2002 or C2003');
  const { context, page } = await kase.open('superuser');
  const n = narrator(kase, loadLines(ID), { page });
  const writes = [];
  const logWrite = (what) => { writes.push({ at: new Date().toISOString(), what }); writeFileSync(`${kase.dir}/writes.json`, JSON.stringify(writes, null, 2)); }; // no flows/ write here: nothing to back up
  const counts = async () => Object.fromEntries(await Promise.all(['Enrolled', 'Opted out', 'Erased'].map(async (k) => [k, Number((await page.locator('.privacy-counts div').filter({ hasText: k }).locator('dd').textContent()).trim())])));
  try {
    await signIn(context, 'superuser');
    await page.goto(`${CONSOLE}/`);
    await useRole(page, 'superuser');
    await expect(page.getByRole('navigation', { name: 'Main' })).toBeVisible();
    await n.marker();

    await page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'Privacy' }).click(); // in-app click, not goto
    await expect(page.getByRole('heading', { level: 1, name: 'Privacy' })).toBeVisible();
    await n.say('intro');
    await expect(page.getByRole('heading', { name: 'Preview: voice consent today' })).toBeVisible();
    await expect(page.locator('.privacy-counts dd').first()).toBeVisible();
    const before = await counts();
    await n.say('counts');

    const typing = await n.say('type-id', { wait: false });
    await page.getByLabel('Customer id').click();
    await typeSlow(page, PERSONA);
    await typing.done();
    await page.getByRole('button', { name: 'Erase customer' }).click();
    const dialog = page.getByRole('dialog', { name: 'Erase this customer?' });
    await expect(dialog.getByText('Memory, voiceprint and consent are deleted. This cannot be undone.')).toBeVisible();
    const go = dialog.getByRole('button', { name: 'Erase for good' });
    await expect(go).toHaveAttribute('aria-disabled', 'true'); // locked until the id is typed again
    await expect(dialog.getByText('Type the same customer id again to enable this.')).toBeVisible();
    await n.say('twice');

    await dialog.getByLabel('Type the customer id again').click();
    await typeSlow(page, PERSONA);
    await expect(go).not.toHaveAttribute('aria-disabled', 'true');
    logWrite(`erase persona ${PERSONA}`);
    await go.click();
    await expect(page.getByText('Erased.', { exact: true })).toBeVisible(); // a partial erase would show "Only partly erased." and fail the take
    await expect(page.getByText('is erased.')).toBeVisible();
    await expect(page.getByLabel('Customer id')).toHaveValue('');
    const after = await counts();
    logWrite(`consent counts before ${JSON.stringify(before)} after ${JSON.stringify(after)}`);
    await n.say('erased');

    await page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'Audit log' }).click();
    await expect(page.getByRole('heading', { level: 1, name: 'Audit log' })).toBeVisible();
    const auditRow = page.getByRole('table', { name: 'Audit log' }).getByRole('row').filter({ hasText: 'erasure.run' }).first();
    await expect(auditRow).toBeVisible();
    await expect(auditRow).toContainText(`C**${PERSONA.slice(-2)}`); // masked tail only
    await n.say('audit');
    await n.say('outro');
  } finally {
    n.write(); // nothing to restore: an erase cannot be undone. Reseed the demo callers before the next take.
  }
});
