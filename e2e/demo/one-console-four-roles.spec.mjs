// Demo one-console-four-roles (PL01): each role sees only its own pages, and any other page says "Not available".
// Narrated, five seats: demo-agent-1, demo-sup-1, a fresh flow designer, demo-admin-1, and demo-admin-sup (an admin who is also a supervisor: stacked roles).
// CURRENT product: the console has agent, supervisor, flow designer and admin (plus the owner's superuser), and roles stack (ADR 0157). The demo roster has NO
// flow-designer login, so demo-admin-1 creates one (POST /api/users, roles ["flow_designer"], authz.CREATES), the spec activates it off camera, and disables it at the end.
// What is asserted comes from synapse/console/web/src/api/nav-by-roles.json (e2e/demo/roles.mjs): the nav links per role, and the gate on a page outside the role.
// Writes: one made-up flow designer (users never get deleted; disabled at the end). Otherwise sign-ins and page reads only (each sign-in is one audit row). Refuses without DEMO_CONFIRM=1. Dry run offline: DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174.
// Clips: scripts/demo_narration.sh one-console-four-roles.
// Mux: node scripts/demo_narrated_mux.mjs $D $D/one-console-four-roles-demo.mp4 --seat agent=$D/agent.webm --seat supervisor=$D/supervisor.webm --seat designer=$D/designer.webm --seat admin=$D/admin.webm --seat stacked=$D/stacked.webm
import { request } from '@playwright/test';
import { test, expect, signIn, useRole, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { pause, demoTag, clearPointer, pointAt } from './ui.mjs';
import { navPaths } from './roles.mjs';
import { freshName, strongPassword, createUser, activate, disableUser, loginAs } from './platform-lib.mjs';

const ID = 'one-console-four-roles';
const COVER = `document.addEventListener('DOMContentLoaded', () => { const c = document.createElement('div'); c.id = 'demo-card'; c.style.cssText = 'position:fixed;inset:0;z-index:2147483646;background:#F2F4F1'; document.body.append(c); });`;
// seat label, console role (nav-by-roles.json key), login (roster user; null: the made-up flow designer), fixture role, a page outside the role (null: the roles together cover it), its narration lines
const SEATS = [
  { seat: 'agent', role: 'agent', login: 'agent', fix: 'agent', gate: '/flows', lines: { nav: 'agent-nav', gate: 'agent-gate' } },
  { seat: 'supervisor', role: 'supervisor', login: 'supervisor', fix: 'supervisor', gate: '/tools', lines: { nav: 'sup-nav', gate: 'sup-gate' } },
  { seat: 'designer', role: 'flow_designer', login: null, fix: 'flow_designer', gate: '/users', lines: { nav: 'fd-nav', gate: 'fd-gate' } },
  { seat: 'admin', role: 'admin', login: 'admin', fix: 'admin', gate: '/wall', lines: { nav: 'admin-nav', gate: 'admin-gate' } },
  { seat: 'stacked', role: 'admin+supervisor', login: 'demo-admin-sup', fix: 'demo-admin-sup', gate: null, lines: { nav: 'both-nav', gate: 'both-end' } },
];

test(`${ID} each role sees only its own work`, async ({ kase }) => {
  test.setTimeout(10 * 60 * 1000);
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this signs in to the live console as four logins. Set DEMO_CONFIRM=1.');
  const lines = loadLines(ID);
  const log = { marker: 0, cues: [] };
  let first = true, last = null;
  const api = FIXTURES ? null : await request.newContext();
  let csrf = '', fd = null;
  const password = strongPassword(), name = freshName('one-console');
  if (!FIXTURES) { // a flow designer has no roster login: demo-admin-1 makes one, off camera
    csrf = await signIn({ request: api }, 'admin');
    fd = await createUser({ request: api }, csrf, name, ['flow_designer']);
    const bare = await request.newContext();
    await activate({ request: bare }, name, fd.code, password);
    await bare.dispose();
  }
  try {
    for (const s of SEATS.filter((x) => !(FIXTURES && x.login === null))) { // the fixture role switcher has no flow designer
      const { context, page } = await kase.open(s.seat, { initScript: FIXTURES ? '' : COVER });
      page.setDefaultTimeout(30000);
      const n = last = narrator(kase, lines, { page, seat: s.seat, dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 });
      if (s.login === null) await loginAs(context, name, password); else await signIn(context, s.login);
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
      // the line names pages below the fold of a long nav: scroll it while the words play, as a user would
      const said = await n.say(s.lines.nav, { wait: false });
      await pointAt(page, nav, { pad: 4 });
      await pause(page, 2200);
      await nav.locator('a').last().evaluate((a) => a.scrollIntoView({ behavior: 'smooth', block: 'center' }));
      await said.done();
      await pause(page, 600);
      await clearPointer(page);
      await kase.shot(page, `${s.seat}-nav`);
      if (s.gate) {
        await page.goto(`${CONSOLE}${s.gate}`);
        await useRole(page, s.fix);
        const gated = page.getByRole('status').filter({ hasText: 'Not available' });
        await expect(gated, `${s.gate} is not available to ${s.role}`).toBeVisible({ timeout: 15000 });
        await page.evaluate(() => document.getElementById('demo-card')?.remove()); // the init script covers every new document
        await demoTag(page);
        await n.point(s.lines.gate, gated, { hold: 2500 });
        await kase.shot(page, `${s.seat}-gate`);
      } else {
        await expect(nav.locator('a[href="/wall"]'), 'the stacked persona has the supervisor pages').toHaveCount(1);
        await expect(nav.locator('a[href="/tools"]'), 'and the admin pages').toHaveCount(1);
        await n.point(s.lines.gate, nav, { hold: 2000, pad: 4 });
        await card(page, { title: 'One console, four roles', subtitle: 'The role decides the pages. Not shown: the superuser, who is the owner only.', tag: 'Demo data' }, { n, say: ['limits'], keep: true });
        await pause(page, 800);
      }
      await clearPointer(page, { remove: true });
    }
  } finally {
    last?.write(); // one shared cue log for every seat
    if (fd) await disableUser({ request: api }, csrf, fd.id).catch(() => {}); // no login left behind
    await api?.dispose();
  }
});
