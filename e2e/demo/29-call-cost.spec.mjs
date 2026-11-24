// Source material for a later journey demo: its narration folder was removed in the demo reset; see demos/README.md
// Demo 29: the LLM cost panel on an ended call, then the LLM cost page. Role: supervisor. No call, no model spend, no write. The detail page also reads the call's actions, which writes an audit row.
// Needs an ended call with a cost record (run demo 01 or 02 first, or set DEMO_CALL_ID). Leaves behind audit rows only.
// Run (headed, from e2e/): DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/29-call-cost.spec.mjs   (clips first: scripts/demo_narration.sh 29-call-cost)
// Then: node scripts/demo_narrated_mux.mjs $DEMO_OUT/29-call-cost $DEMO_OUT/29-call-cost/supervisor.webm demos/29-call-cost/29-call-cost-demo.mp4
import { test, expect, signIn, useRole, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines } from './narrate.mjs';
import { guard, begin, getJson, pickEnded } from './sv-lib.mjs';

const ID = '29-call-cost';

test(`${ID} call cost: the panel on one call, then the cost page`, async ({ kase }) => {
  guard({ fixtures: FIXTURES, consoleUrl: CONSOLE });
  const { context, page } = await kase.open('supervisor');
  const n = narrator(kase, loadLines(ID), { page });
  begin(kase.dir);
  try {
    await signIn(context, 'supervisor');
    const cid = FIXTURES ? process.env.DEMO_CALL_ID : await pickEnded(context, CONSOLE, { what: 'ended call with a cost record', accept: async (c) => (await getJson(context, CONSOLE, `/api/calls/${c.id}/cost`)).roles.length > 0 });
    await page.goto(`${CONSOLE}/wall/${cid}`);
    await useRole(page, 'supervisor');
    const cost = page.getByRole('heading', { name: 'LLM cost' });
    await expect(cost).toBeVisible();
    // blur the call id, its short form and the trace ids so none reaches the video
    await page.evaluate(() => { for (const el of document.querySelectorAll('h1, h2, span, code, div, td')) if (!el.children.length && (/[0-9a-f]{12,}/.test(el.textContent) || /^Call [0-9a-f]{4}$/.test(el.textContent.trim()))) el.style.filter = 'blur(8px)'; });
    await n.marker();
    await n.say('intro');
    const table = page.getByRole('table', { name: 'Cost by role' });
    await expect(table).toBeVisible();
    await table.scrollIntoViewIfNeeded();
    await expect(table.getByRole('columnheader', { name: 'Input tokens' })).toBeVisible();
    await expect(table.getByRole('columnheader', { name: 'Cost (USD)' })).toBeVisible();
    await n.say('panel');
    await expect(page.getByTestId('cost-total')).toContainText('Total:');
    await n.say('total');
    await n.say('scope');
    const nav = page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'LLM cost' });
    const going = await n.say('nav', { wait: false });
    await nav.click();
    await going.done();
    await expect(page.getByRole('heading', { name: 'LLM cost' })).toBeVisible();
    await expect(page.getByRole('group', { name: 'Period' }).getByRole('button', { name: 'Last 7 days' })).toHaveAttribute('aria-pressed', 'true');
    const talking = await n.say('page', { wait: false });
    await page.getByRole('group', { name: 'Period' }).getByRole('button', { name: 'Last 30 days' }).click();
    await expect(page.getByRole('group', { name: 'Period' }).getByRole('button', { name: 'Last 30 days' })).toHaveAttribute('aria-pressed', 'true');
    await talking.done();
    await expect(page.getByRole('columnheader', { name: 'Calls' })).toBeVisible();
    await expect(page.getByTestId('cost-total')).toContainText('Total:');
    await n.say('calls');
    await n.say('end');
  } finally {
    n.write();
  }
});
