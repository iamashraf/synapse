// Source material for a later journey demo: its narration folder was removed in the demo reset; see demos/README.md
// Demo 21: the connector registry on the Tools page, and the refused attempt to add a host (owner only, audited).
// Live side effect: one audit row (connectors.add, refused). Nothing is added to the registry. Refuses without DEMO_CONFIRM=1.
// The Host column is blurred on screen (hostnames are not shown). Still check the frames before commit (demos plan, gate 3).
// Run (headed, from e2e/): DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/21-connectors.spec.mjs
// Before the take: scripts/demo_narration.sh 21-connectors. After: node scripts/demo_narrated_mux.mjs $DEMO_OUT/21-connectors $DEMO_OUT/21-connectors/admin.webm demos/21-connectors/21-connectors-demo.mp4
import { writeFileSync } from 'node:fs';
import { test, expect, signIn, useRole, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk } from './narrate.mjs';

const ID = '21-connectors';
const ASK = { id: 'demo_host', host: 'example.invalid', port: '443' }; // fixed throwaway request; it is refused, so nothing is stored

test(`${ID} connector registry and the refused add`, async ({ kase }) => {
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this drives the live console and writes an audit row. Set DEMO_CONFIRM=1.');
  const { context, page } = await kase.open('admin');
  const n = narrator(kase, loadLines(ID), { page });
  const writes = [];
  try {
    await signIn(context, 'admin');
    await page.goto(`${CONSOLE}/overview`);
    await useRole(page, 'admin');
    // blur the Host column (2nd cell of each row) before the first frame, so no hostname reaches the video
    await page.evaluate(() => { const b = () => { for (const el of document.querySelectorAll('[aria-label="Connector registry"] tbody td:nth-child(2)')) el.style.filter = 'blur(8px)'; }; new MutationObserver(b).observe(document.body, { childList: true, subtree: true }); b(); }); // CSP forbids an inline style tag
    await n.marker();
    await page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'Tools' }).click();
    await expect(page.getByRole('heading', { level: 1, name: 'Tools' })).toBeVisible();
    const registry = page.getByRole('region', { name: 'Connector registry' });
    await expect(registry.getByRole('table', { name: 'Connector registry' })).toBeVisible();
    const before = await registry.getByRole('row').count();
    await registry.scrollIntoViewIfNeeded();
    await n.say('intro');
    await expect(registry.getByText('Connectors are registered by the owner from the shell.')).toBeVisible();
    await n.say('owner');

    const asking = await n.say('ask', { wait: false });
    await registry.getByRole('button', { name: 'Add a host…' }).click();
    const dialog = page.getByRole('dialog', { name: 'Add a host?' });
    await dialog.getByLabel('Name', { exact: true }).fill(ASK.id);
    await dialog.getByLabel('Host', { exact: true }).fill(ASK.host);
    await expect(dialog.getByText('Administrators cannot add hosts.')).toBeVisible();
    await asking.done();

    const refused = await n.say('refused', { wait: false });
    writes.push({ at: Date.now(), what: 'add host request, refused (audit row only)', ...ASK });
    await dialog.getByRole('button', { name: 'Ask to add this host' }).click();
    await expect(dialog.getByText('Not added. Only the owner can register hosts.')).toBeVisible();
    await expect(dialog.getByText('egress_owner_only')).toBeVisible();
    await refused.done();

    await dialog.getByRole('button', { name: 'Cancel' }).click();
    await expect(dialog).toBeHidden();
    await expect(registry.getByRole('row'), 'the registry must not change').toHaveCount(before);
    await expect(page.getByRole('list', { name: 'Actions in this session' }).getByText('Adding a host was refused')).toBeVisible();
    await n.say('trail');
  } finally {
    n.write();
    writeFileSync(`${kase.dir}/writes.json`, JSON.stringify(writes, null, 2)); // flows/ is not touched, so no backup of it is made
  }
});
