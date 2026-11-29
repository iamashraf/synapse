// Demo my-calls: narrated, one seat (demo-agent-1), read only. Desk, then My calls from the Main nav: the intro, the table "Calls you handled",
// the "How it ended" column, the Call column (last 4 characters only), the Summary column, and no link or button in the table.
// Changes no call and no status: one GET of /api/agent/calls (features/desk/myCalls.ts); the Desk page's presence heartbeats run while it is open. Storyboard and owner steps: demos/my-calls/README.md.
// Live: refuses without DEMO_CONFIRM=1, when the agent has no handled call, or when the agent is not Offline (an offer could arrive on camera).
// Dry run offline (fixture console, its 8 sample rows): DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 (see demos/narration-kit.md).
import { test, expect, signIn, useRole, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk } from './narrate.mjs';
import { card } from './cards.mjs';
import { pause, demoTag, clearPointer } from './ui.mjs';
import { statusButton } from './desk-common.mjs';
import { getJson } from './sv-lib.mjs';

const ID = 'my-calls';
const COVER = `document.addEventListener('DOMContentLoaded', () => { const c = document.createElement('div'); c.id = 'demo-card'; c.style.cssText = 'position:fixed;inset:0;z-index:2147483646;background:#F2F4F1'; document.body.append(c); });`;

test(`${ID} my calls: an agent's own handled calls, read only`, async ({ kase }) => {
  test.setTimeout(5 * 60 * 1000);
  // keep this guard: only a fixture run against a local dev server (not the live console) may skip DEMO_CONFIRM
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this signs in to the live console as a desk agent. Set DEMO_CONFIRM=1.');
  const { context, page } = await kase.open('agent', { initScript: FIXTURES ? '' : COVER });
  page.setDefaultTimeout(30000);
  const n = narrator(kase, loadLines(ID), { page, dir: kase.dir, captionPos: { top: 12 }, tailMs: 1100, gap: 0 });
  try {
    await signIn(context, 'agent');
    if (!FIXTURES) {
      const mine = await getJson(context, CONSOLE, '/api/agent/calls?offset=0');
      if (!mine.total) throw new Error('refused: demo-agent-1 has no handled call yet. Record a desk demo first (README, owner steps). Nothing was changed.');
    }
    await page.goto(`${CONSOLE}/desk`);
    await useRole(page, 'agent');
    await expect(page.getByRole('heading', { name: 'Agent desk' })).toBeVisible({ timeout: 30000 });
    if (!FIXTURES && await statusButton(page, 'Offline').getAttribute('aria-pressed') !== 'true') throw new Error('refused: demo-agent-1 is not Offline, so an offer could arrive on camera. Press Offline first. Nothing was changed.');
    await page.evaluate(() => { document.body.style.paddingBottom = '64px'; });
    await demoTag(page);
    await n.marker();

    await test.step('open', async () => {
      await card(page, { title: 'My calls', subtitle: 'Synapse Bank, its customers and its staff are fictional.', tag: 'Demo data' }, { n, say: ['cold-1', 'title'] });
      expect(await page.evaluate(() => getComputedStyle(document.getElementById('demo-caption')).fontSize), 'captions are 22 px').toBe('22px');
    });

    await test.step('1 my calls', async () => {
      const link = page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'My calls', exact: true });
      await n.show('nav', link, async () => { await clearPointer(page); await link.click(); }, { actAt: 1500, hold: 1000 });
      await expect(page).toHaveURL(/\/desk\/calls$/);
      await expect(page.getByRole('heading', { name: 'My calls' })).toBeVisible();
      const intro = page.getByText('Calls and chats you handled, newest first. Only your own. Read only.', { exact: true });
      await expect(intro).toBeVisible();
      await n.point('intro', intro, { hold: 1500, pad: 4 });
      const table = page.getByRole('table', { name: 'Calls you handled' });
      await expect(table, 'the agent has handled calls').toBeVisible({ timeout: 15000 });
      const rows = table.locator('tbody tr');
      expect(await rows.count(), 'at least one row').toBeGreaterThan(0);
      await kase.shot(page, '01-my-calls');
      await n.point('table', table, { hold: 1500 });
      const endedHead = table.getByRole('columnheader', { name: 'How it ended' });
      await expect(endedHead).toBeVisible();
      await n.point('ended', endedHead, { hold: 1500 });
      const callCell = rows.first().getByLabel(/^Call ending /);
      await expect(callCell, 'the call id is cut to its last 4').toHaveText(/^…[0-9a-f]{4}$/);
      await n.point('callid', callCell, { hold: 1500 });
      const summaryHead = table.getByRole('columnheader', { name: 'Summary' });
      await expect(summaryHead).toBeVisible();
      await n.point('summary', summaryHead, { hold: 1500 });
      await expect(table.getByRole('link'), 'no link in the table').toHaveCount(0);
      await expect(table.getByRole('button'), 'no button in the table').toHaveCount(0);
      const url = page.url();
      await rows.first().click(); // a row opens nothing
      await pause(page, 500);
      expect(page.url(), 'a row click goes nowhere').toBe(url);
      await n.point('readonly', table, { hold: 1500 });
      await card(page, { title: 'My calls', subtitle: 'An agent\'s own handled calls, read only. Try it: GUIDE.md', tag: 'Demo data' }, { n, say: ['limits'], keep: true });
      await pause(page, 800);
    });
  } finally {
    n.write(); // $DEMO_OUT/my-calls/cues.json
  }
});
