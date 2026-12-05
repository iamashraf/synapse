// Demo every-screen-state (PL19): the console's Panel states page, one panel in every state (loading, empty, error, disconnected, permission denied, live data by role, hidden or disabled, masked reveal, feedback).
// Narrated, one seat: the fixture console. The /states route exists only in the fixture build (VITE_FIXTURES=1, app/routes.ts), so this demo always runs against the local fixture server, never the live console:
//   cd synapse/console/web && npm run dev:shots     then     DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 npx playwright test -c demo/playwright.config.mjs demo/every-screen-state.spec.mjs
// Storyboard: demos/every-screen-state/README.md. No stack, no login, no model credit, no state to reset: the fixture API is in memory.
// Refuses unless DEMO_FIXTURES=1 and DEMO_CONSOLE is a local dev server (not port 8900).
// Clips: scripts/demo_narration.sh every-screen-state (needs the tts service; the take itself does not)
// UNVERIFIED until a fixture take: see the README.
import { test, expect, useRole, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk } from './narrate.mjs';
import { demoTag } from './ui.mjs';

const ID = 'every-screen-state';

test(`${ID} every UI state on one screen`, async ({ kase }) => {
  test.setTimeout(5 * 60 * 1000);
  if (!fixtureRunOk(FIXTURES, CONSOLE)) throw new Error('refused: /states exists only in the fixture build. Start `npm run dev:shots` and set DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174.');
  const { page } = await kase.open('operator');
  page.setDefaultTimeout(30000);
  const n = narrator(kase, loadLines(ID), { page, dir: kase.dir, tailMs: 1100, gap: 0 });
  try {
    await page.goto(`${CONSOLE}/states`);
    await useRole(page, 'supervisor');
    await expect(page.getByRole('heading', { name: 'Panel states', level: 1 })).toBeVisible();
    const panels = page.locator('.states-grid > *');
    await expect(panels).toHaveCount(9);
    await page.evaluate(() => { document.body.style.paddingBottom = '64px'; }); // the caption sits at the bottom: the role switcher is at the top
    await demoTag(page);
    await n.marker();

    const header = page.getByRole('heading', { name: 'Panel states', level: 1 }).locator('xpath=..'); // title and subtitle
    await n.point('cold', header, { hold: 800, pad: 3 });
    await n.point('title', header, { hold: 800, pad: 3 });

    await expect(panels.nth(0).getByRole('status', { name: 'Loading recent calls' })).toBeVisible();
    await n.point('loading', panels.nth(0), { hold: 1200 });
    await expect(panels.nth(1)).toContainText('No calls in the last hour');
    await n.point('empty', panels.nth(1), { hold: 1200 });
    await expect(panels.nth(2)).toContainText('Could not load recent calls.');
    await expect(panels.nth(2)).toContainText('Your data is unchanged.');
    await n.point('error', panels.nth(2), { hold: 1200 });
    await expect(panels.nth(3)).toContainText('Live updates paused.');
    await n.point('disconnected', panels.nth(3), { hold: 1200 });
    await expect(panels.nth(4)).toContainText('Not available');
    await n.point('denied', panels.nth(4), { hold: 1200 });
    await kase.shot(page, '01-states');

    await expect(panels.nth(5).getByRole('table')).toBeVisible();
    await n.point('live', panels.nth(5), { hold: 1200 });
    await useRole(page, 'agent');
    await expect(panels.nth(5)).toContainText('Not available');
    await expect(panels.nth(5)).toContainText('Your role is agent');
    await n.point('agent', panels.nth(5), { hold: 1500 });

    await expect(panels.nth(6)).toContainText('Needs level 2. Caller is level 1.');
    await expect(panels.nth(6)).toContainText('Take over is not shown.');
    await expect(panels.nth(6).getByRole('button', { name: /Take over/ })).toHaveCount(0);
    await n.point('hidden', panels.nth(6), { hold: 1200 });
    await useRole(page, 'supervisor');
    const takeOver = panels.nth(6).getByRole('button', { name: /Take over/ });
    await expect(takeOver).toBeVisible();
    await expect(panels.nth(5).getByRole('table')).toBeVisible(); // the table above grows when it loads: scroll after, not before
    await takeOver.evaluate((el) => el.scrollIntoView({ block: 'center' }));
    await n.point('sup', takeOver, { hold: 1000 });

    const masked = panels.nth(7);
    await expect(masked).not.toContainText('4000 0000 0000 1111');
    await n.show('masked', masked, async () => { await masked.getByRole('button', { name: 'Reveal' }).click(); }, { actAt: 2500, hold: 1500 });
    await expect(masked).toContainText('Written to the audit log');
    await kase.shot(page, '02-reveal');

    const feedback = panels.nth(8);
    await n.show('toast', feedback.getByRole('button', { name: 'Show a toast' }), async () => { await feedback.getByRole('button', { name: 'Show a toast' }).click(); await expect(page.getByText('Cards line v7 is active.')).toBeVisible(); }, { actAt: 1500, hold: 1500 });
    await n.point('limits', header, { hold: 800, pad: 3 });
    await n.point('close', header, { hold: 1200, pad: 3 });
  } finally {
    n.write(); // $DEMO_OUT/every-screen-state/cues.json
  }
});
