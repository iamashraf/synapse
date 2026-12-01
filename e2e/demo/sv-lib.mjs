// Helpers shared by the supervisor-area demo specs (26 to 34, 36). Area-owned: the shared kit is not touched. Pure parts are tested in e2e/tests/sv-lib.test.mjs.
import { cpSync, existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { fixtureRunOk } from './narrate.mjs';
import { expect, pickOptionByLabel } from './lib.mjs';

const REPO = resolve(import.meta.dirname, '../..');
export const origin = (consoleUrl) => new URL(consoleUrl).origin;

// The DEMO_CONFIRM guard. A console-only spec may skip it in a local fixture run; a spec that opens the caller page (:8901) never may.
export function guardOk({ fixtures, consoleUrl, confirm, caller = false }) {
  if (confirm === '1') return true;
  return !caller && fixtureRunOk(fixtures, consoleUrl);
}
export function guard(opts) {
  if (!guardOk({ ...opts, confirm: process.env.DEMO_CONFIRM })) throw new Error('refused: this drives the live console' + (opts.caller ? ' and the live caller page' : '') + '. Set DEMO_CONFIRM=1.');
}

// ids that are in `after` but not in `before`
export const newIds = (before, after) => after.filter((id) => !before.includes(id));

// Before the first write: copy flows/ (the live stack writes it) to <dir>/flows-backup and start <dir>/writes.json. These demos never write flows; the copy is a safety net.
export function begin(dir, flowsDir = process.env.DEMO_FLOWS_DIR ?? `${REPO}/flows`) {
  mkdirSync(dir, { recursive: true });
  if (existsSync(flowsDir)) cpSync(flowsDir, `${dir}/flows-backup`, { recursive: true });
  const file = `${dir}/writes.json`;
  const writes = [];
  writeFileSync(file, '[]');
  return (what) => { writes.push({ at: new Date().toISOString(), what }); writeFileSync(file, JSON.stringify(writes, null, 2)); };
}

// JSON read through the signed-in browser context. Never logs a body.
export async function getJson(context, consoleUrl, path) {
  const r = await context.request.get(`${consoleUrl}${path}`);
  if (!r.ok()) throw new Error(`GET ${path} answered ${r.status()}`);
  return r.json();
}
export async function putJson(context, consoleUrl, path, csrf, data) {
  const r = await context.request.put(`${consoleUrl}${path}`, { data, headers: { 'x-csrf-token': csrf, origin: origin(consoleUrl) } });
  if (!r.ok()) throw new Error(`PUT ${path} answered ${r.status()}`);
  return r.json();
}
const IGNORE_LIVE = (process.env.DEMO_IGNORE_LIVE ?? '').split(',').filter(Boolean); // ids of an orphan chat that nobody can end (a chat with no accepted line is never idled out)
export const liveIds = async (context, consoleUrl) => (await getJson(context, consoleUrl, '/api/calls?state=live')).items.map((c) => c.id).filter((id) => !IGNORE_LIVE.includes(id));

// The first ended call that passes `filter` (a plain check on the list row, free) and then `accept(call)` (may read per call, so capped at `max` and an error counts as no). DEMO_CALL_ID overrides. Throws a plain message when none.
export async function pickEnded(context, consoleUrl, { filter = () => true, accept = async () => true, max = 8, what = 'an ended call' } = {}) {
  if (process.env.DEMO_CALL_ID) return process.env.DEMO_CALL_ID;
  const items = (await getJson(context, consoleUrl, '/api/calls?state=ended')).items.filter(filter);
  for (const c of items.slice(0, max)) if (await accept(c).catch(() => false)) return c.id;
  throw new Error(`no ${what} found: run demo 01 or 02 first, or set DEMO_CALL_ID`);
}

// Agent desk helpers (the Ready / Away / Offline toggle is a Segmented group of buttons with aria-pressed)
export const presenceBtn = (page, name) => page.getByRole('button', { name, exact: true });
export async function setReady(page) {
  await presenceBtn(page, 'Ready').click();
  await presenceBtn(page, 'Ready').waitFor();
}
export async function setOffline(page) {
  await presenceBtn(page, 'Offline').click();
}
// Final cleanup: leave the agent Offline and prove it, so a refused toggle fails the take instead of leaving the agent Ready. Does nothing if the desk was never opened.
export async function leaveOffline(page) {
  if (!page.url().includes('/desk')) return;
  await setOffline(page);
  await expect(presenceBtn(page, 'Offline')).toHaveAttribute('aria-pressed', 'true', { timeout: 15000 });
}
export async function setAway(page) {
  await presenceBtn(page, 'Away').click();
  await pickOptionByLabel(page, page.getByLabel('Reason'), 'Break');
  await page.getByRole('button', { name: 'Go away', exact: true }).click();
}

// Caller page chat (CALLER, the live :8901 page). Selectors as in demo 01. A voice-less chat: one or two model calls.
import { CALLER } from './lib.mjs';
import { typeSlow } from './ui.mjs';
export async function openChat(page) {
  await page.goto(CALLER);
  await page.evaluate(() => { document.documentElement.style.zoom = '0.75'; }); // CSSOM is allowed by the page's CSP
  const tab = page.getByRole('tab', { name: 'Chat with us' }); // tabs exist only on narrow viewports
  if (await tab.count()) await tab.click();
  await page.getByRole('region', { name: 'Chat with us' }).waitFor();
}
export async function chatSend(page, text) { await page.locator('#msg').click(); await typeSlow(page, text); await page.keyboard.press('Enter'); }
export async function endChat(page) { // the header button, then the confirm in the alert
  await page.getByRole('button', { name: 'End chat', exact: true }).first().click();
  await page.getByRole('alert').filter({ hasText: 'End this chat?' }).getByRole('button', { name: 'End chat' }).click();
}
// the id of the call that appears in the live list after `before` was read, polled up to `timeout` ms
export async function newLiveCall(context, consoleUrl, before, timeout = 60000) {
  const end = Date.now() + timeout;
  while (Date.now() < end) {
    const fresh = newIds(before, await liveIds(context, consoleUrl));
    if (fresh.length === 1) return fresh[0];
    if (fresh.length > 1) throw new Error('more than one new call appeared: another caller is on the stack, retry later');
    await new Promise((r) => setTimeout(r, 1500));
  }
  throw new Error('no new call appeared on the live list');
}
