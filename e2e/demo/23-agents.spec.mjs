// Source material for a later journey demo: its narration folder was removed in the demo reset; see demos/README.md
// Demo 23: the read-only Specialist agents page: roster, each agent's tools, the "Changes data" tag.
// Reads only. Writes nothing and leaves nothing behind. Refuses without DEMO_CONFIRM=1.
// Run (headed, from e2e/): DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/23-agents.spec.mjs
// Before the take: scripts/demo_narration.sh 23-agents. After: node scripts/demo_narrated_mux.mjs $DEMO_OUT/23-agents $DEMO_OUT/23-agents/admin.webm demos/23-agents/23-agents-demo.mp4
import { test, expect, signIn, useRole, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk } from './narrate.mjs';

const ID = '23-agents';

test(`${ID} agent roster and each agent's tools`, async ({ kase }) => {
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this drives the live console. Set DEMO_CONFIRM=1.');
  const { context, page } = await kase.open('admin');
  const n = narrator(kase, loadLines(ID), { page });
  try {
    await signIn(context, 'admin');
    await page.goto(`${CONSOLE}/overview`);
    await useRole(page, 'admin');
    await n.marker();
    await page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'Specialist agents' }).click();
    await expect(page.getByRole('heading', { level: 1, name: 'Specialist agents' })).toBeVisible();
    await expect(page.getByText('Read only.')).toBeVisible();
    const cards = page.getByRole('main').getByRole('region'); // one Panel (section) per agent
    await expect(cards.first()).toBeVisible();
    const h1 = page.getByRole('heading', { level: 1, name: 'Specialist agents' });
    await n.point('title', h1);
    await n.point('readonly', page.getByText('Read only.'));

    const first = cards.first();
    await n.point('card', first);
    await expect(first.getByText('Prompt version')).toBeVisible();
    await n.point('version', first.getByText('Prompt version').first());

    const withTools = cards.filter({ has: page.getByRole('list') }).first(); // an agent that lists tools
    await expect(withTools).toBeVisible();
    await n.point('tools', withTools.getByRole('list').first());

    const tag = page.getByText('Changes data', { exact: true }).first();
    await expect(tag, 'at least one tool changes data').toBeVisible();
    await n.point('changes', page.getByRole('list').filter({ has: tag }).first()); // the whole tool list, so the arrow lands beside it, not over a tool name
    await n.point('close', h1);
  } finally {
    n.write();
  }
});
