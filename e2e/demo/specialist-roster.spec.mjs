// Demo specialist-roster: narrated, one seat (admin). The read-only Specialist agents page: one card per AI specialist, its prompt version,
// its tools, and the "Changes data" tag. Reads only: no write, no model call, nothing left behind.
// Refuses without DEMO_CONFIRM=1.
import { test, expect } from './lib.mjs';
import { nav } from './flows-lib.mjs';
import { guardConfirm, openAs } from './bd-lib.mjs';

const ID = 'specialist-roster';

test(`${ID} each AI specialist, its tools, and which ones change data`, async ({ kase }) => {
  guardConfirm('this drives the live console (read only)');
  const { page, n } = await openAs(kase, ID, 'admin', '/overview');
  try {
    await n.marker();
    await nav(page, 'Specialist agents');
    const h1 = page.getByRole('heading', { level: 1, name: 'Specialist agents' });
    await expect(h1).toBeVisible();
    const head = h1.locator('..');
    await n.point('title', head);
    const readOnly = page.getByText(/Read only\./);
    await expect(readOnly).toBeVisible();
    await n.point('readonly', head);

    const cards = page.getByRole('main').getByRole('region');
    await expect(cards.first()).toBeVisible();
    const first = cards.first();
    await n.point('card', first);
    await expect(first.getByText('Prompt version')).toBeVisible();
    await n.point('version', first.getByText('Prompt version').locator('..'), { pad: 3 });

    const withTools = cards.filter({ has: page.getByRole('list') }).first();
    await expect(withTools).toBeVisible();
    await n.point('tools', withTools.getByRole('list').first());

    const tag = page.getByText('Changes data', { exact: true }).first();
    await expect(tag, 'at least one tool changes data').toBeVisible();
    await n.point('changes', page.getByRole('list').filter({ has: tag }).first());
    await n.point('close', head);
  } finally {
    n.write();
  }
});
