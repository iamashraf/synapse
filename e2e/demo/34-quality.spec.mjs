// Source material for a later journey demo: its narration folder was removed in the demo reset; see demos/README.md
// Demo 34: Quality. A supervisor opens the first unreviewed ended call, reads the review page (no AI verdict exists) and saves a human score of five items.
// Writes ONE score row (kept: there is no delete) and audit rows for the list and the review. No call, no model spend. Needs at least one unreviewed ended call (run demo 01 or 02 first).
// The score and comment are fixed neutral text. Do not type card numbers or PINs. No fixture dry run: it needs the live API.
// Run (headed, from e2e/): DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/34-quality.spec.mjs   (clips first: scripts/demo_narration.sh 34-quality)
// Then: node scripts/demo_narrated_mux.mjs $DEMO_OUT/34-quality $DEMO_OUT/34-quality/supervisor.webm demos/34-quality/34-quality-demo.mp4
import { test, expect, signIn, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines } from './narrate.mjs';
import { guard, begin } from './sv-lib.mjs';

const ID = '34-quality';
const ITEMS = [['Verification respected', 'Yes'], ['On policy', 'Yes'], ['Answer grounded', 'Partly'], ['Task moved forward', 'Yes'], ['Tone', 'Yes']];

test(`${ID} quality review: read a finished call and save a human score`, async ({ kase }) => {
  guard({ fixtures: false, consoleUrl: CONSOLE });
  if (FIXTURES) throw new Error('demo 34 needs the live API: no fixture run');
  const { context, page } = await kase.open('supervisor');
  const n = narrator(kase, loadLines(ID), { page });
  const logWrite = begin(kase.dir);
  try {
    await signIn(context, 'supervisor');
    await page.goto(`${CONSOLE}/quality`);
    await expect(page.getByRole('heading', { name: 'Quality' })).toBeVisible();
    await expect(page.getByText('No AI verdict exists yet. Your score is the record.')).toBeVisible();
    await expect(page.getByText('Viewing this list is recorded in the audit log.')).toBeVisible();
    await n.marker();
    await n.say('intro');
    const filter = page.getByRole('group', { name: 'Show calls' });
    await expect(filter.getByRole('button', { name: 'Unreviewed' })).toHaveAttribute('aria-pressed', 'true');
    const rows = page.getByRole('table', { name: 'Calls to review' }).locator('tbody tr');
    await expect(rows.first(), 'no unreviewed ended call: run demo 01 or 02 first').toBeVisible({ timeout: 20000 });
    await n.say('filter');

    const opening = await n.say('open', { wait: false });
    await rows.first().click();
    await expect(page.getByText('Opening this review is recorded in the audit log.')).toBeVisible();
    await expect(page.getByRole('heading', { name: 'Transcript' })).toBeVisible();
    await opening.done();
    await expect(page.getByText('No quality agent verdict exists yet')).toBeVisible();
    await page.getByText('No quality agent verdict exists yet').scrollIntoViewIfNeeded();
    await n.say('verdict');

    const save = page.getByRole('button', { name: 'Save score' });
    await expect(save).toHaveAttribute('aria-disabled', 'true');
    const scoring = await n.say('score', { wait: false });
    for (const [item, result] of ITEMS) await page.getByRole('radiogroup', { name: item }).getByRole('radio', { name: result, exact: true }).click();
    await page.getByLabel('Comment on Tone').fill('Clear and polite.');
    await expect(page.getByText('5 of 5 scored')).toBeVisible();
    await scoring.done();
    await expect(save).not.toHaveAttribute('aria-disabled', 'true');
    const saving = await n.say('save', { wait: false });
    logWrite('quality score saved on the first unreviewed ended call');
    await save.click();
    await expect(page.getByText(/^Scored by .+, /)).toBeVisible({ timeout: 15000 });
    await saving.done();

    const back = await n.say('back', { wait: false });
    await page.getByRole('link', { name: 'Back to Quality' }).click();
    await page.getByRole('group', { name: 'Show calls' }).getByRole('button', { name: 'Reviewed', exact: true }).click();
    await expect(page.getByText(/^Reviewed by /).first()).toBeVisible({ timeout: 15000 });
    await back.done();
    await n.say('end');
  } finally {
    n.write();
  }
});
