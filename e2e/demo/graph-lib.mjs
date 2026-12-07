// Shared by the two LangGraph demos (build-a-graph-flow, ai-agent-handles-a-call): the demo flow document, the phone number it is pointed at,
// the customer chat seat (lifted from the retired it-remembers-you), the memory store reads (counts and ids only, never text), and page masks.
import { readFileSync, writeFileSync, existsSync } from 'node:fs';
import { execFileSync } from 'node:child_process';
import { expect, ARTIFACTS } from './lib.mjs';
import { pause, clearPointer } from './ui.mjs';

const REPO = new URL('../..', import.meta.url).pathname;
export const DOC = JSON.parse(readFileSync(new URL('./graph-demo-flow.json', import.meta.url), 'utf8')); // checked by tests/test_demo_graph_flow.py
export const FLOW = DOC.flow;
export const LINE = process.env.DEMO_LINE ?? 'lost_card'; // the public number demo A points at the flow; demo B calls it
export const LINE_LABEL = 'Lost or stolen card';
export const CALLERS = process.env.DEMO_CALLERS ?? `${REPO}/.secrets/demo/seed-callers.env`;
export const STACK = process.env.DEMO_STACK_DIR ?? `${REPO}/results/stack`;
// demo A writes the line's binding before it moved; demo B (or the owner) puts it back from this file
const BINDING = `${ARTIFACTS}/graph-demo-line.json`;
export const saveBinding = (orig) => { if (!existsSync(BINDING)) writeFileSync(BINDING, JSON.stringify(orig)); };
export const loadBinding = () => (existsSync(BINDING) ? JSON.parse(readFileSync(BINDING, 'utf8')) : null);

// The seed's state without the key and the set that demo A adds by voice (or by hand: see its README), so the saved result equals DOC.
export function seed() {
  const g = JSON.parse(JSON.stringify(DOC));
  delete g.state.frozen;
  delete g.nodes.find((x) => x.id === 'freeze').set;
  return g;
}

export function personaFrom(text, name) {
  const v = {};
  for (const line of text.split('\n')) { const [key, who, value] = line.split('\t'); if (who === name && value) v[key] ??= value.trim(); }
  if (!v['customer-id'] || !v.dob) throw new Error(`persona "${name}" has no customer-id and dob in the callers file`);
  return { id: v['customer-id'], dob: v.dob };
}

const FENCE_MS = 60 * 60 * 1000;
const HEX = /^[0-9a-f]{32}$/;
export const memRows = (sql) => JSON.parse(execFileSync('sqlite3', ['-readonly', '-json', `${STACK}/memory/memory.db`, sql], { encoding: 'utf8' }) || '[]');
// when the 1-hour fence of an erasure lifts for this customer (0: none); the id is compared here, never put in the query
export const fenceLifts = (customerId) => {
  const row = memRows('SELECT customer_id, ts FROM forgotten').find((r) => r.customer_id === customerId);
  const until = row ? Date.parse(row.ts) + FENCE_MS : 0;
  return until > Date.now() ? until : 0;
};
export const factCount = (customerId, like) => memRows(`SELECT customer_id FROM mem WHERE text LIKE '%${like.replace(/[^a-z ]/gi, '')}%'`).filter((r) => r.customer_id === customerId).length;
export const jobQueued = (callId) => HEX.test(callId) && memRows(`SELECT count(*) AS n FROM jobs WHERE call_id='${callId}'`)[0].n > 0;
export const memAudit = (callId) => {
  const f = `${STACK}/memory/audit.jsonl`;
  if (!existsSync(f)) return [];
  return readFileSync(f, 'utf8').split('\n').filter(Boolean).map((l) => { try { return JSON.parse(l); } catch { return {}; } }).filter((r) => r.call_id === callId);
};

export const COVER = `document.addEventListener('DOMContentLoaded', () => { const c = document.createElement('div'); c.id = 'demo-card'; c.style.cssText = 'position:fixed;inset:0;z-index:2147483646;background:#F2F4F1'; document.body.append(c); });`;
export const BLUR_CODE = `new MutationObserver(() => { for (const el of document.querySelectorAll('.phone .code')) if (el.style.filter !== 'blur(8px)') el.style.filter = 'blur(8px)'; }).observe(document, { childList: true, subtree: true });`;
export const BIGGER = () => { const sh = new CSSStyleSheet(); sh.replaceSync('.pill{zoom:1.2}'); document.adoptedStyleSheets = [...document.adoptedStyleSheets, sh]; };

// The customer page's chat: pick a line, type, verify with ID, date of birth and the demo phone's one-time code, end the chat.
export function chatSeat(page, n, persona) {
  const chat = page.getByRole('region', { name: 'Chat with us' });
  const bots = page.locator('.msg.bot .b');
  const typing = page.locator('.typing');
  const composer = page.locator('#msg').locator('xpath=ancestor::*[contains(@class,"comp")][1]');
  const secretForm = page.locator('#secret').locator('xpath=ancestor::*[contains(@class,"comp")][1]');
  const status = page.getByRole('status', { name: 'Verification status' });
  const settle = async () => {
    for (let seen = -1; ;) {
      await expect(typing).toHaveCount(0, { timeout: 120000 });
      const c = await bots.count();
      if (c === seen) return;
      seen = c;
      await pause(page, 1000);
    }
  };
  const reply = async (re, what, after, timeout = 120000) => {
    await expect.poll(async () => (await bots.count()) > after && re.test((await bots.last().innerText().catch(() => '')).trim()) && (await typing.count()) === 0,
      { message: what, timeout, intervals: [200] }).toBe(true);
    await settle();
    return (await bots.last().innerText()).trim();
  };
  const typed = async (id, target, sel, text, o = { hold: 600 }) => {
    await n.show(id, target, async () => { await page.locator(sel).click(); await page.locator(sel).pressSequentially(text, { delay: 60 }); }, o);
    await page.keyboard.press('Enter');
  };
  const field = (label) => expect(page.getByLabel(label, { exact: true }), `the ${label} field appears`).toBeVisible({ timeout: 120000 });
  const pickLine = async (id, label) => {
    const radio = page.getByRole('radio', { name: new RegExp(`^${label}`) });
    await expect(radio, `the line ${label} is offered`).toBeVisible({ timeout: 30000 });
    await n.show(id, radio.locator('xpath=ancestor::label[1]'), () => radio.check(), { actAt: 1800, hold: 1000, pad: 4 });
    await expect(radio).toBeChecked();
  };
  const ask = async (id, text) => { const before = await bots.count(); await typed(id, composer, '#msg', text); return before; };
  const endChat = async (id) => {
    const endBtn = chat.locator('header').getByRole('button', { name: 'End chat', exact: true });
    await n.show(id, endBtn, async () => {
      await endBtn.click();
      await clearPointer(page);
      await page.getByRole('alert').filter({ hasText: 'End this chat?' }).getByRole('button', { name: 'End chat' }).click();
    }, { actAt: 900, hold: 1500 });
    await expect(chat.getByText('Chat ended'), 'the chat ended').toBeVisible({ timeout: 30000 });
  };
  let lastCode = '';
  const enter = async (id, text, o) => { if (id) return typed(id, secretForm, '#secret', text, o); await page.locator('#secret').pressSequentially(text, { delay: 60 }); await page.keyboard.press('Enter'); };
  const verify = async (ids) => {
    await field('Customer ID');
    await typed(ids.id, secretForm, '#secret', persona.id);
    await expect(page.getByText('[customer ID withheld]').last()).toBeVisible({ timeout: 30000 });
    await settle();
    await field('Date of birth');
    await enter(ids.dob, persona.dob);
    await expect(page.getByText('[date of birth withheld]').last()).toBeVisible({ timeout: 30000 });
    await settle();
    const phone = page.getByRole('group', { name: /^Demo phone/ });
    await expect(phone, 'the demo phone panel is missing: the customer bundle must be the STACK_DEMO=1 build').toBeVisible({ timeout: 120000 });
    const code = page.locator('.phone .code');
    let digits = '';
    await expect.poll(async () => { digits = (await code.innerText().catch(() => '')).trim(); return /^\d{4,8}$/.test(digits) && digits !== lastCode; },
      { message: 'the demo phone shows a new code', timeout: 120000, intervals: [500] }).toBe(true);
    expect(await code.evaluate((el) => el.style.filter), 'the code is blurred').toBe('blur(8px)');
    lastCode = digits;
    await field('One-time code');
    await enter(ids.code, digits, { hold: 1200 });
    await expect(status.getByText('We have confirmed it is you'), 'the chat is verified').toBeVisible({ timeout: 120000 });
    await expect(page.getByText(digits), 'the code is not echoed in the chat').toHaveCount(0);
    for (const v of [persona.id, persona.dob]) await expect(chat.getByText(v), 'no typed secret is shown in the chat').toHaveCount(0);
    if (ids.verified) { await status.evaluate((el) => el.scrollIntoView({ block: 'center' })); await n.point(ids.verified, status, { hold: 2500 }); }
  };
  return { chat, bots, status, reply, settle, pickLine, ask, endChat, verify };
}
