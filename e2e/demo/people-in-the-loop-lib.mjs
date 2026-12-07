// Desk and audit helpers for people-in-the-loop. Copied and trimmed from the retired desk-common.mjs and transfer-and-coach.spec.mjs
// (git show 38a20bea9:e2e/demo/desk-common.mjs).
import { expect, pickOption, pickOptionByLabel } from './lib.mjs';
import { pause } from './ui.mjs';

export const SILENT_MIC = `(() => { if (window.top !== window) return; const ctx = new AudioContext(); const d = ctx.createMediaStreamDestination(); const k = ctx.createConstantSource(); k.offset.value = 0; k.connect(d); k.start();
  navigator.mediaDevices.getUserMedia = async () => { await ctx.resume().catch(() => {}); return d.stream.clone(); }; })();`;

export const statusButton = (desk, name) => desk.getByRole('button', { name, exact: true });

export async function setStatus(desk, name) {
  if (name === 'Away') {
    await statusButton(desk, 'Away').click();
    const dialog = desk.getByRole('dialog');
    await pickOptionByLabel(desk, dialog.getByLabel('Reason'), 'Break');
    await dialog.getByRole('button', { name: 'Go away' }).click();
  } else await statusButton(desk, name).click();
  await expect(statusButton(desk, name)).toHaveAttribute('aria-pressed', 'true');
}

export async function openDesk(page, consoleUrl) {
  await page.goto(`${consoleUrl}/desk`);
  await expect(page.getByRole('heading', { name: 'Agent desk' })).toBeVisible({ timeout: 30000 });
  await expect(page.getByTestId('desk-offer'), 'no offer on the desk').toHaveCount(0, { timeout: 15000 });
  if (await statusButton(page, 'Offline').getAttribute('aria-pressed') !== 'true') await setStatus(page, 'Offline');
}

export const offerValue = (offer, label) => offer.locator('dt', { hasText: new RegExp(`^${label}$`) }).locator('xpath=following-sibling::dd[1]');

// Hands back if still on a call, saves the wrap-up, goes Offline and proves it. DOM clicks: a kept end card may cover the page.
export async function closeDesk(desk) {
  if (!desk || desk.isClosed() || !desk.url().includes('/desk')) return;
  const save = desk.getByRole('button', { name: 'Save wrap-up' });
  await desk.getByRole('button', { name: 'Hand back to AI', exact: true }).evaluate((el) => el.click(), null, { timeout: 2000 }).catch(() => {});
  if (await save.waitFor({ state: 'visible', timeout: 3000 }).then(() => true, () => false)) {
    await pickOption(desk, desk.getByRole('combobox', { name: 'How did it end' }), 'resolved').catch(() => {});
    await save.evaluate((el) => el.click(), null, { timeout: 5000 }).catch(() => {});
    await expect(save).toHaveCount(0, { timeout: 15000 }).catch(() => {});
  }
  await statusButton(desk, 'Offline').evaluate((el) => el.click(), null, { timeout: 5000 });
  await expect(statusButton(desk, 'Offline')).toHaveAttribute('aria-pressed', 'true', { timeout: 15000 });
}

// Ends the chat on the customer page off camera; never throws.
export async function quietEndChat(page) {
  try {
    const end = page.getByRole('button', { name: 'End chat', exact: true }).first();
    if (await end.isEnabled({ timeout: 2000 })) {
      await end.click();
      await page.getByRole('alert').getByRole('button', { name: 'End chat' }).click();
      await pause(page, 1000);
    }
  } catch { /* already ended */ }
}

// The Audit log filtered by one action; returns the first matching row.
export async function auditRow(page, action) {
  const form = page.getByRole('search', { name: 'Filter the audit log' });
  await form.getByLabel('Action', { exact: true }).fill(action);
  await form.getByRole('button', { name: 'Apply filters' }).click();
  const row = page.getByRole('table', { name: 'Audit log' }).getByRole('row').filter({ hasText: action }).first();
  await expect(row, `the audit log has a ${action} row`).toBeVisible({ timeout: 20000 });
  return row;
}
