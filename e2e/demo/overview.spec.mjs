// Demo overview (PL04): the admin Overview, one card per area, the seven-day cost included, and a card that opens its page.
// Narrated, one seat, read only: demo-admin-sup (an admin who is also a supervisor). CURRENT product: the cost card needs cost.read and the quality card reviews.read,
// both supervisor permissions (nav-by-roles.json), so a plain admin (demo-admin-1) would see neither card. Cards that a role may not read say so on their own.
// Changes nothing: page reads and one navigation. Refuses without DEMO_CONFIRM=1. Dry run offline: DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174.
// Clips: scripts/demo_narration.sh overview. Mux: node scripts/demo_narrated_mux.mjs $D $D/admin.webm $D/overview-demo.mp4
import { test, expect, signIn, useRole, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk } from './narrate.mjs';
import { card } from './cards.mjs';
import { pause, demoTag, clearPointer } from './ui.mjs';

const ID = 'overview';
const COVER = `document.addEventListener('DOMContentLoaded', () => { const c = document.createElement('div'); c.id = 'demo-card'; c.style.cssText = 'position:fixed;inset:0;z-index:2147483646;background:#F2F4F1'; document.body.append(c); });`;

test(`${ID} one card per area, the seven-day cost included`, async ({ kase }) => {
  test.setTimeout(5 * 60 * 1000);
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this signs in to the live console as demo-admin-sup. Set DEMO_CONFIRM=1.');
  const { context, page } = await kase.open('admin', { initScript: FIXTURES ? '' : COVER });
  page.setDefaultTimeout(30000);
  const n = narrator(kase, loadLines(ID), { page, dir: kase.dir, captionPos: { top: 12 }, tailMs: 1100, gap: 0 });
  try {
    await signIn(context, 'demo-admin-sup');
    await page.goto(`${CONSOLE}/overview`);
    await useRole(page, 'demo-admin-sup');
    await expect(page.getByRole('heading', { name: 'Overview', level: 1 })).toBeVisible({ timeout: 30000 });
    await demoTag(page);
    await n.marker();
    const cardOf = (title) => page.getByRole('region', { name: title, exact: true }); // a Panel is a section named by its h2

    await test.step('open', async () => {
      await card(page, { title: 'The overview', subtitle: 'Synapse Bank, its customers and its staff are fictional.', tag: 'Demo data' }, { n, say: ['cold-1', 'title'] });
    });

    await test.step('1 the cards', async () => {
      const intro = page.getByText('What is set up and what needs a look. Each card opens its page.', { exact: true });
      await expect(intro).toBeVisible();
      const health = page.getByText(/^Console API healthy/).first();
      await expect(health).toBeVisible();
      await n.point('open', health, { hold: 1500, pad: 4 });
      for (const t of ['Flows', 'Phone numbers', 'Specialist agents']) await expect(page.getByRole('heading', { name: t, level: 2 })).toBeVisible();
      await n.point('cards', cardOf('Flows'), { hold: 1800 });
      const cost = cardOf('LLM cost, last 7 days');
      await expect(cost, 'a price or "unpriced"').toContainText(/USD|unpriced/);
      await n.point('cost', cost, { hold: 2200 });
      const quality = cardOf('Quality');
      await expect(quality).toContainText(/to review/);
      await n.point('quality', quality, { hold: 2000 });
      const audit = cardOf('Recent audit');
      await expect(audit).toContainText(/Chain (intact|off|broken|unreadable)/);
      await kase.shot(page, '01-overview');
      await n.point('audit', audit, { hold: 2500 });
      const open = page.getByRole('link', { name: 'Open LLM cost' });
      await n.show('click', open, async () => { await clearPointer(page); await open.click(); }, { actAt: 1800, hold: 1200 });
      await expect(page).toHaveURL(/\/cost$/);
      await card(page, { title: 'The overview', subtitle: 'One card per area, read only. Not shown: the card for a role that may not read it.', tag: 'Demo data' }, { n, say: ['limits'], keep: true });
      await pause(page, 800);
    });
  } finally {
    n.write();
  }
});
