// Demo one-console-four-roles (PL01): each role sees only its own pages, and any other page says "Not available".
// Narrated, four seats, read only: demo-agent-1, demo-sup-1, demo-admin-1, and demo-admin-sup (an admin who is also a supervisor: stacked roles).
// CURRENT product: the console has agent, supervisor, flow designer and admin (plus the owner's superuser), and roles stack (ADR 0157). The demo roster has NO
// flow-designer login, so the fourth seat shows a stacked persona instead. A flow-designer seat is BLOCKED-PRODUCT (README): seed one demo login.
// What is asserted comes from synapse/console/web/src/api/nav-by-roles.json (e2e/demo/roles.mjs): the nav links per role, and the gate on a page outside the role.
// Changes nothing: sign-ins and page reads only (each sign-in is one audit row). Refuses without DEMO_CONFIRM=1. Dry run offline: DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174.
// Clips: scripts/demo_narration.sh one-console-four-roles.
// Mux: node scripts/demo_narrated_mux.mjs $D $D/one-console-four-roles-demo.mp4 --seat agent=$D/agent.webm --seat supervisor=$D/supervisor.webm --seat admin=$D/admin.webm --seat stacked=$D/stacked.webm
import { test, expect, signIn, useRole, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { pause, demoTag, clearPointer } from './ui.mjs';
import { navPaths } from './roles.mjs';

const ID = 'one-console-four-roles';
const COVER = `document.addEventListener('DOMContentLoaded', () => { const c = document.createElement('div'); c.id = 'demo-card'; c.style.cssText = 'position:fixed;inset:0;z-index:2147483646;background:#F2F4F1'; document.body.append(c); });`;
// seat label, console role (nav-by-roles.json key), login (roster user), fixture role, a page outside the role (null: the roles together cover it), its narration lines
const SEATS = [
  { seat: 'agent', role: 'agent', login: 'agent', fix: 'agent', gate: '/flows', lines: { nav: 'agent-nav', gate: 'agent-gate' } },
  { seat: 'supervisor', role: 'supervisor', login: 'supervisor', fix: 'supervisor', gate: '/tools', lines: { nav: 'sup-nav', gate: 'sup-gate' } },
  { seat: 'admin', role: 'admin', login: 'admin', fix: 'admin', gate: '/wall', lines: { nav: 'admin-nav', gate: 'admin-gate' } },
  { seat: 'stacked', role: 'admin+supervisor', login: 'demo-admin-sup', fix: 'demo-admin-sup', gate: null, lines: { nav: 'both-nav', gate: 'both-end' } },
];

test(`${ID} each role sees only its own work`, async ({ kase }) => {
  test.setTimeout(10 * 60 * 1000);
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this signs in to the live console as four logins. Set DEMO_CONFIRM=1.');
  const lines = loadLines(ID);
  const log = { marker: 0, cues: [] };
  let first = true, last = null;
  try {
    for (const s of SEATS) {
      const { context, page } = await kase.open(s.seat, { initScript: FIXTURES ? '' : COVER });
      page.setDefaultTimeout(30000);
      const n = last = narrator(kase, lines, { page, seat: s.seat, dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 });
      await signIn(context, s.login);
      await page.goto(`${CONSOLE}/`);
      await useRole(page, s.fix);
      const nav = page.getByRole('navigation', { name: 'Main' });
      await expect(nav).toBeVisible({ timeout: 30000 });
      await demoTag(page);
      await page.bringToFront();
      await n.marker();
      if (first) {
        await card(page, { title: 'One console, four roles', subtitle: 'Synapse Bank, its customers and its staff are fictional.', tag: 'Demo data' }, { n, say: ['cold-1', 'title'] });
        first = false;
      } else await chapterCard(page, n, { title: `Signed in as ${s.seat}` });

      const hrefs = await nav.locator('a').evaluateAll((as) => as.map((a) => new URL(a.href).pathname));
      for (const p of navPaths(s.role)) expect(hrefs, `${s.role} sees ${p}`).toContain(p);
      if (s.gate) expect(hrefs, `${s.role} does not see ${s.gate}`).not.toContain(s.gate);
      await n.point(s.lines.nav, nav, { hold: 2500, pad: 4 });
      await kase.shot(page, `${s.seat}-nav`);
      if (s.gate) {
        await page.goto(`${CONSOLE}${s.gate}`);
        await useRole(page, s.fix);
        const gated = page.getByRole('status').filter({ hasText: 'Not available' });
        await expect(gated, `${s.gate} is not available to ${s.role}`).toBeVisible({ timeout: 15000 });
        await n.point(s.lines.gate, gated, { hold: 2500 });
        await kase.shot(page, `${s.seat}-gate`);
      } else {
        await expect(nav.locator('a[href="/wall"]'), 'the stacked persona has the supervisor pages').toHaveCount(1);
        await expect(nav.locator('a[href="/tools"]'), 'and the admin pages').toHaveCount(1);
        await n.point(s.lines.gate, nav, { hold: 2000, pad: 4 });
        await card(page, { title: 'One console, four roles', subtitle: 'The role decides the pages. Not shown: a flow designer (no demo login yet).', tag: 'Demo data' }, { n, say: ['limits'], keep: true });
        await pause(page, 800);
      }
      await clearPointer(page, { remove: true });
    }
  } finally {
    last?.write(); // one shared cue log for every seat
  }
});
