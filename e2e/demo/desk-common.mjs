// Helpers shared by the desk demos 37 to 39 (area DK). Presence changes and the chat they start are logged to <case dir>/writes.json; no flow, tool or document is written.
import { readFileSync, writeFileSync, existsSync } from 'node:fs';
import { expect, pickOptionByLabel } from './lib.mjs';
import { pause, THINK } from './ui.mjs';

export function logWrite(dir, what) {
  const file = `${dir}/writes.json`;
  const rows = existsSync(file) ? JSON.parse(readFileSync(file, 'utf8')) : [];
  rows.push({ at: new Date().toISOString(), what });
  writeFileSync(file, JSON.stringify(rows, null, 2));
}

export const statusButton = (desk, name) => desk.getByRole('button', { name, exact: true });

// Click a status in the "Your status" group and wait until it is pressed. Away goes through its reason dialog.
export async function setStatus(desk, dir, name, reason) {
  if (name === 'Away') {
    await statusButton(desk, 'Away').click();
    const dialog = desk.getByRole('dialog');
    await expect(dialog.getByText('Why are you away')).toBeVisible();
    if (reason) await pickOptionByLabel(desk, dialog.getByLabel('Reason'), reason);
    await dialog.getByRole('button', { name: 'Go away' }).click();
  } else {
    await statusButton(desk, name).click();
  }
  await expect(statusButton(desk, name)).toHaveAttribute('aria-pressed', 'true');
  logWrite(dir, `desk status set to ${name}${reason ? ` (${reason})` : ''}`);
}

// The caller page: open the chat and press the "Talk to a person" topic button. The caller page has no desk logic; the assistant decides to hand the chat over.
export async function callerAsksForPerson(page, dir, url) {
  await page.goto(url);
  await page.evaluate(() => { document.documentElement.style.zoom = '0.75'; });
  const tab = page.getByRole('tab', { name: 'Chat with us' }); // tabs exist only on narrow viewports
  if (await tab.count()) await tab.click();
  await expect(page.getByRole('region', { name: 'Chat with us' })).toBeVisible();
  await page.getByRole('group', { name: 'Common topics' }).getByRole('button', { name: 'Talk to a person' }).click();
  await expect(page.locator('.msg.me .b').first()).toHaveText('I want to talk to a person.');
  logWrite(dir, 'one test chat started on the caller page');
}

// Waits for the chat offer on the desk. If the assistant only asked a question, the caller states the request once more.
export async function awaitOffer(desk, caller) {
  const offer = desk.getByRole('group', { name: 'Chat offer' });
  try {
    await expect(offer).toBeVisible({ timeout: 60000 });
  } catch (e) {
    if (!caller) throw e;
    await caller.locator('#msg').fill('Please connect me with a person.');
    await caller.keyboard.press('Enter');
    await expect(offer, 'the chat is offered on the desk').toBeVisible({ timeout: 90000 });
  }
  return offer;
}

// The text of one row of the offer card (Why, Trigger, Summary), without the "Untrusted text:" label.
export async function offerField(offer, label) {
  const text = await offer.locator('dt', { hasText: new RegExp(`^${label}$`) }).locator('xpath=following-sibling::dd[1]').innerText();
  return text.replace(/^Untrusted text:\s*/, '').trim();
}

// Ends the test chat from the caller side if it is still open; never throws.
export async function endCallerChat(page) {
  try {
    const end = page.getByRole('button', { name: 'End chat', exact: true });
    if (await end.isEnabled({ timeout: 2000 })) {
      await end.click();
      await page.getByRole('alert').getByRole('button', { name: 'End chat' }).click();
      await pause(page, THINK / 2);
    }
  } catch { /* already ended */ }
}
