// Source material for a later journey demo: its narration folder was removed in the demo reset; see demos/README.md
// Demo 18: a caller asks a question the approved document 16 answers; a supervisor then reads the answer on the Answers page (outcome, checks, passages).
// Needs demo 16 done (demo-holiday-hours approved, audience Everyone) and the main line on the live stack. Spends 1 to 3 model calls and leaves 1 chat. Writes nothing to flows/ or settings.
// One browser page: supervisor console, then the caller page, then the console again (the session cookie stays in the context). Video label: supervisor.
// Run (from e2e/): DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/18-answers.spec.mjs   (offline: DEMO_FIXTURES=1, demos/narration-kit.md)
// Not covered offline: whether the live agent answers from the document. The spec fails the take if the reply shows no sources.
import { test, expect, signIn, useRole, CALLER, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk } from './narrate.mjs';
import { pause, typeSlow } from './ui.mjs';

const ID = '18-answers';
const QUESTION = 'What are your opening hours on public holidays?';
const AGAIN = 'Please check your documents for the public holiday opening hours.';

test(`${ID} read the knowledge agent's answer`, async ({ kase }) => {
  test.setTimeout(10 * 60 * 1000);
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this spends model calls and starts a live chat. Set DEMO_CONFIRM=1.');
  const { context, page } = await kase.open('supervisor');
  const n = narrator(kase, loadLines(ID), { page });
  let chatOpen = false;
  const endChat = async () => {
    await page.getByRole('button', { name: 'End chat' }).first().click();
    await page.getByRole('alert').getByRole('button', { name: 'End chat' }).click();
    await expect(page.getByText('Chat ended')).toBeVisible({ timeout: 30000 });
    chatOpen = false;
  };
  try {
    await signIn(context, 'supervisor');
    await page.goto(`${CONSOLE}/knowledge/answers`);
    await useRole(page, 'supervisor');
    await expect(page.getByRole('heading', { name: 'Answers', level: 1 })).toBeVisible({ timeout: 30000 });
    const answersTable = page.getByRole('table', { name: 'Knowledge answers' });
    await expect(answersTable).toBeVisible({ timeout: 30000 });
    const holidayRows = () => answersTable.getByRole('row').filter({ hasText: 'public holiday' });
    const rowsBefore = await holidayRows().count(); // earlier takes leave rows; wait for a new one below
    await n.marker();
    await n.say('intro');

    // the caller page: public, no sign-in
    await page.goto(CALLER);
    await page.evaluate(() => { document.documentElement.style.zoom = '0.75'; });
    const tab = page.getByRole('tab', { name: 'Chat with us' }); // exists only on narrow viewports
    if (await tab.count()) await tab.click();
    await expect(page.getByRole('region', { name: 'Chat with us' })).toBeVisible({ timeout: 30000 });
    chatOpen = true;
    const typing = page.locator('.typing');
    const ask = async (text) => { await page.locator('#msg').click(); await typeSlow(page, text); await page.keyboard.press('Enter'); };
    const sources = page.getByRole('list', { name: 'Sources' }); // shown under a reply the agent grounded in a passage
    const grounded = async (ms) => { // true once a reply carries sources and the typing dots are gone
      try { await expect.poll(async () => (await sources.count()) > 0 && (await typing.count()) === 0, { timeout: ms, intervals: [500] }).toBe(true); return true; } catch { return false; }
    };

    const speakAsk = await n.say('ask', { wait: false });
    await ask(QUESTION);
    await speakAsk.done();
    const speakSearch = await n.say('search', { wait: false });
    // the front door may route to General help first; if no sourced reply comes, ask once more
    if (!(await grounded(90000))) { await ask(AGAIN); expect(await grounded(90000), 'a reply with sources: demo 16 must be done (document approved, audience Everyone)').toBe(true); }
    await page.evaluate(() => window.scrollTo(0, 0));
    await expect(sources.last()).toContainText('Holiday opening hours'); // the document's title, from the stored source line
    await speakSearch.done();

    const speakEnd = await n.say('ended', { wait: false });
    await endChat();
    await speakEnd.done();

    await page.goto(`${CONSOLE}/knowledge/answers`);
    await useRole(page, 'supervisor');
    await expect(page.getByRole('heading', { name: 'Answers', level: 1 })).toBeVisible({ timeout: 30000 });
    const row = holidayRows().first(); // newest first
    await expect(async () => { await page.reload(); await useRole(page, 'supervisor'); expect(await holidayRows().count()).toBeGreaterThan(rowsBefore); }).toPass({ timeout: 60000, intervals: [2000] });
    await expect(row).toContainText('Grounded');
    await n.say('list');

    await row.getByRole('cell').nth(1).click();
    await expect(page.getByRole('heading', { name: 'Checks' })).toBeVisible({ timeout: 30000 });
    await expect(page.getByText('Citation:')).toBeVisible();
    await n.say('detail');

    const passages = page.getByRole('table', { name: 'Passages shown' });
    await passages.scrollIntoViewIfNeeded();
    await expect(passages.getByText('Cited', { exact: true }).first(), 'a cited passage').toBeVisible();
    await expect(passages).toContainText('Holiday opening hours');
    await n.say('passages');

    await expect(page.getByText('Opening this answer is recorded in the audit log.').first()).toBeVisible();
    await page.evaluate(() => window.scrollTo(0, 0));
    await n.say('audit');
  } finally {
    if (chatOpen) await endChat().catch(() => {}); // leave no open chat behind
    n.write();
  }
});
