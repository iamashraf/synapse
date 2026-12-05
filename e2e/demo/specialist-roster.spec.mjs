// Demo specialist-roster: narrated, one seat (admin). The read-only Specialist agents page: one card per AI specialist, its prompt version,
// its tools, and the "Changes data" tag. Reads only: no write, no model call, nothing left behind. Storyboard: demos/specialist-roster/README.md.
// Written against the current console (features/agents/AgentsScreen.tsx), not run live. Refuses without DEMO_CONFIRM=1.
// Run (headed, from e2e/): DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/specialist-roster.spec.mjs
// Dry run offline: DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 (fixture console, README).
import { test, expect } from './lib.mjs';
import { nav } from './flows-lib.mjs';
import { guardConfirm, openAs } from './bd-lib.mjs';

const ID = 'specialist-roster';

test(`${ID} each AI specialist, its tools, and which ones change data`, async ({ kase }) => {
  guardConfirm('this drives the live console (read only)');
  const { page, n } = await openAs(kase, ID, 'admin', '/overview');
  try {
    await n.marker();
    await nav(page, 'Specialist agents'); // an in-app click keeps the Demo data tag and the page
    const h1 = page.getByRole('heading', { level: 1, name: 'Specialist agents' });
    await expect(h1).toBeVisible();
    const head = h1.locator('..'); // heading and subtitle together: a spotlight on the h1 alone cut the line under it
    await n.point('title', head);
    const readOnly = page.getByText(/Read only\./);
    await expect(readOnly).toBeVisible();
    await n.point('readonly', head);

    const cards = page.getByRole('main').getByRole('region'); // one Panel (a section) per agent
    await expect(cards.first()).toBeVisible();
    const first = cards.first();
    await n.point('card', first);
    await expect(first.getByText('Prompt version')).toBeVisible();
    await n.point('version', first.getByText('Prompt version').locator('..'), { pad: 3 });

    const withTools = cards.filter({ has: page.getByRole('list') }).first(); // a specialist that lists tools
    await expect(withTools).toBeVisible();
    await n.point('tools', withTools.getByRole('list').first());

    const tag = page.getByText('Changes data', { exact: true }).first();
    await expect(tag, 'at least one tool changes data').toBeVisible();
    await n.point('changes', page.getByRole('list').filter({ has: tag }).first()); // the whole list: the arrow lands beside it, not over a name
    await n.point('close', head);
  } finally {
    n.write();
  }
});
