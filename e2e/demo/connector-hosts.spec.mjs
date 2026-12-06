// Demo connector-hosts: narrated, one seat (admin). An admin who asks to add a connector host is refused (owner only), and the refusal is a row in the Audit log.
// The Host column is blurred before the first frame, so no host name reaches the video.
// Live side effect: one audit row (connectors.add, refused). Nothing is added to the registry. Refuses without DEMO_CONFIRM=1.
import { writeFileSync } from 'node:fs';
import { test, expect } from './lib.mjs';
import { nav } from './flows-lib.mjs';
import { guardConfirm, openAs } from './bd-lib.mjs';
import { pointAt } from './ui.mjs';

const ID = 'connector-hosts';
const ASK = { id: 'demo_host', host: 'example.invalid', port: '443' };

test(`${ID} connector registry and the refused add`, async ({ kase }) => {
  guardConfirm('this drives the live console and writes one audit row');
  const { page, n } = await openAs(kase, ID, 'admin', '/overview');
  const writes = [];
  try {
    await page.evaluate(() => { const b = () => { for (const el of document.querySelectorAll('[aria-label="Connector registry"] tbody td:nth-child(2)')) el.style.filter = 'blur(8px)'; }; new MutationObserver(b).observe(document.body, { childList: true, subtree: true }); b(); });
    await n.marker();
    await nav(page, 'Tools');
    await expect(page.getByRole('heading', { level: 1, name: 'Tools' })).toBeVisible();
    const registry = page.getByRole('region', { name: 'Connector registry' });
    await expect(registry.getByRole('table', { name: 'Connector registry' })).toBeVisible();
    const before = await registry.getByRole('row').count();
    await n.point('title', registry);
    const note = registry.getByText('Connectors are registered by the owner from the shell.');
    await expect(note).toBeVisible();
    await n.point('owner', note);

    const add = registry.getByRole('button', { name: 'Add a host…' });
    const dialog = page.getByRole('dialog', { name: 'Add a host?' });
    await n.show('ask', add, async () => {
      await add.click();
      await dialog.getByLabel('Name', { exact: true }).fill(ASK.id);
      await dialog.getByLabel('Host', { exact: true }).fill(ASK.host);
      await expect(dialog.getByText('Administrators cannot add hosts.')).toBeVisible();
    }, { actAt: 1200, hold: 1200 });

    const confirm = dialog.getByRole('button', { name: 'Ask to add this host' });
    await n.show('refused', confirm, async () => {
      writes.push({ at: Date.now(), what: 'add host request, refused (audit row only)', ...ASK });
      await confirm.click();
      await expect(dialog.getByText('Not added. Only the owner can register hosts.')).toBeVisible();
      await expect(dialog.getByText('egress_owner_only')).toBeVisible();
      await pointAt(page, dialog);
    }, { actAt: 1500, hold: 1500 });

    await dialog.getByRole('button', { name: 'Cancel' }).click();
    await expect(dialog).toBeHidden();
    await expect(registry.getByRole('row'), 'the registry must not change').toHaveCount(before);
    await expect(page.getByRole('list', { name: 'Actions in this session' }).getByText('Adding a host was refused')).toBeVisible();
    await n.point('same', registry, { hold: 800 });

    const audit = page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: /^Audit log/ });
    await n.show('audit', audit, async () => {
      await audit.click();
      const filters = page.getByRole('search', { name: 'Filter the audit log' });
      await filters.getByLabel('Action', { exact: true }).fill('connectors.add');
      await filters.getByRole('button', { name: 'Apply filters' }).click();
      const row = page.getByRole('table', { name: 'Audit log' }).getByRole('row').filter({ hasText: `connector:${ASK.id}` }).first();
      await expect(row, 'the refused add is a row').toContainText('refused');
      await pointAt(page, row, { pad: 4 });
    }, { actAt: 1800, hold: 2500 });
  } finally {
    n.write();
    writeFileSync(`${kase.dir}/writes.json`, JSON.stringify(writes, null, 2));
  }
});
