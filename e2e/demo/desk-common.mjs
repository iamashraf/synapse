// Helpers shared by the desk demos 37 to 39 (area DK). Presence changes and the chat they start are logged to <case dir>/writes.json; no flow, tool or document is written.
import { readFileSync, writeFileSync, existsSync } from 'node:fs';
import { expect, pickOption, pickOptionByLabel } from './lib.mjs';
import { pause, THINK, clearPointer } from './ui.mjs';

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
export async function callerAsksForPerson(page, dir, url, { line } = {}) {
  await page.goto(url);
  await page.evaluate(() => { document.documentElement.style.zoom = '0.75'; });
  const tab = page.getByRole('tab', { name: 'Chat with us' }); // tabs exist only on narrow viewports
  if (await tab.count()) await tab.click();
  await expect(page.getByRole('region', { name: 'Chat with us' })).toBeVisible();
  // on the Main line the request went to general help and never queued; { line: 'person' } picks the Talk to a person line first
  if (line === 'person') await page.getByRole('radio', { name: /^Talk to a person/ }).check();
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

// The caller presses "Talk to a person" on camera: the narrator's clip `id` points at the chip and the press lands under it.
// The caller's first bubble is checked, and the chat start is logged as `what`.
export async function callerAsksOnCamera(c, nc, dir, id, what) {
  const tab = c.getByRole('tab', { name: 'Chat with us' }); // tabs exist only on narrow viewports
  if (await tab.count()) await tab.click();
  const topic = c.getByRole('group', { name: 'Common topics' }).getByRole('button', { name: 'Talk to a person' });
  await nc.show(id, topic, async () => { await clearPointer(c); await topic.click(); }, { actAt: 2200 });
  await expect(c.locator('.msg.me .b').first()).toHaveText('I want to talk to a person.');
  logWrite(dir, what);
}

// Closes an agent desk page: hands back if still on a chat, saves the wrap-up, goes Offline; proven Offline, so a refused toggle fails the take.
// DOM clicks, because a kept end card may cover the page. keepCall also presses "Keep the call" first (an offered call).
export async function closeDesk(desk, { keepCall = false } = {}) {
  if (!desk || desk.isClosed() || !desk.url().includes('/desk')) return;
  const saveBtn = desk.getByRole('button', { name: 'Save wrap-up' });
  if (keepCall) await desk.getByRole('button', { name: 'Keep the call' }).evaluate((el) => el.click(), null, { timeout: 1000 }).catch(() => {});
  await desk.getByRole('button', { name: 'Hand back to AI', exact: true }).evaluate((el) => el.click(), null, { timeout: 2000 }).catch(() => {});
  if (await saveBtn.waitFor({ state: 'visible', timeout: 3000 }).then(() => true, () => false)) {
    await pickOption(desk, desk.getByRole('combobox', { name: 'How did it end' }), 'resolved').catch(() => {});
    await saveBtn.evaluate((el) => el.click(), null, { timeout: 5000 }).catch(() => {});
    await expect(saveBtn).toHaveCount(0, { timeout: 15000 }).catch(() => {});
  }
  await statusButton(desk, 'Offline').evaluate((el) => el.click(), null, { timeout: 5000 });
  await expect(statusButton(desk, 'Offline')).toHaveAttribute('aria-pressed', 'true', { timeout: 15000 });
}
