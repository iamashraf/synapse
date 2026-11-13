// Shared steps and state control for the live specs. Child processes all pass a timeout.
import { execFileSync, spawnSync } from 'node:child_process';
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { setTimeout as sleep } from 'node:timers/promises';
import { ROOT, say, waitQuiet } from './caller.mjs';
import { STACK, hasPin, stackLogFiles, stackLogs } from './stack.mjs';

const podman = (args, timeout) => execFileSync('podman', args, { encoding: 'utf8', timeout });
const esc = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

// Keypad credentials from the call-state seed data. Never printed.
export function creds(customerId) {
  const seed = readFileSync(`${ROOT}/synapse/callstate/app.py`, 'utf8');
  const pin = seed.match(new RegExp(`\\("${esc(customerId)}", "(\\d+)"\\)`))?.[1];
  const card = seed.match(new RegExp(`"(CARD-[^"]*)", "${esc(customerId)}", "(\\d{4})", "debit"`));
  if (!pin || !card) throw new Error(`customer ${customerId} not found in the call-state seed data`);
  return { id: customerId, pin, last4: card[2], debit: card[1] };
}

export function stackStatus() {
  const r = spawnSync(`${ROOT}/scripts/stack.sh`, ['status'], { encoding: 'utf8', timeout: 30000 });
  return { ok: r.status === 0, text: `${r.stdout ?? ''}${r.stderr ?? ''}` };
}

export const serviceLogs = (service) => execFileSync(`${ROOT}/scripts/stack.sh`, ['logs', service], { encoding: 'utf8', timeout: 60000, maxBuffer: 256 << 20 });

export const composeContainers = () =>
  podman(['ps', '--filter', 'label=com.docker.compose.project=synapse', '--format', '{{.Names}}'], 30000).split('\n').filter(Boolean);
export const workerContainers = () => composeContainers().filter((n) => /-(front_door|lost_card|agent)-\d+$/.test(n));

export const podmanHealth = (name) => podman(['inspect', '--format', '{{.State.Health.Status}}', name], 30000).trim();

export async function waitHealthy(names, timeoutMs = 90000, health = podmanHealth) {
  const end = Date.now() + timeoutMs;
  let bad = names;
  for (;;) {
    bad = names.filter((n) => { try { return health(n) !== 'healthy'; } catch { return true; } });
    if (!bad.length) return;
    if (Date.now() >= end) throw new Error(`not healthy after ${timeoutMs} ms: ${bad.join(', ')}`);
    await sleep(Math.min(1000, Math.max(1, end - Date.now())));
  }
}

export async function restartContainers(names) {
  for (const n of names) podman(['restart', n], 120000);
  await waitHealthy(names);
}
// The bank is in this container's memory, so a restart returns it to seed data.
export const resetBank = () => restartContainers(['synapse-callstate-1']);

export function parsePorts(psText) {
  return [...psText.matchAll(/([^\s,]+):(\d+)->\d+\/(\w+)/g)].map((m) => ({ host: m[1], port: Number(m[2]), proto: m[3] }));
}

// Status codes of uvicorn access lines for `<method> /calls/<id>/memory`, with or without a query, in log order.
export function memoryAccess(logText, callId, method = 'GET') {
  const re = new RegExp(`"${method} /calls/${esc(callId)}/memory(?:\\?\\S*)? HTTP/[\\d.]+" (\\d{3})`);
  return logText.split('\n').map((l) => l.match(re)?.[1]).filter(Boolean).map(Number);
}

export const PLACES = ['bakery', 'pharmacy', 'library', 'cinema', 'museum', 'garage', 'stadium', 'airport', 'florist', 'bookshop',
  'barber', 'butcher', 'theatre', 'harbour', 'aquarium', 'orchard'];
const DAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];
const mentions = (text, word) => new RegExp(`\\b${word}\\b`, 'i').test(String(text ?? ''));
const when = (r) => Date.parse(r?.ts) || 0;
// the candidate whose latest mention in rows is oldest (never mentioned = oldest), ties to list order
function leastRecent(candidates, rows) {
  const last = (c) => rows.filter((r) => mentions(r?.text, c)).reduce((m, r) => Math.max(m, when(r)), -Infinity);
  return candidates.reduce((best, c) => (last(c) < last(best) ? c : best));
}
export const pickPlace = (rows) => leastRecent(PLACES, rows ?? []);
export function pickWeekday(rows, place) {
  const about = (rows ?? []).filter((r) => mentions(r?.text, place));
  return leastRecent(DAYS, about);
}

const defaultSources = () => ({ 'container logs': stackLogs(), 'audit log': readFileSync(`${STACK}/callstate/audit.jsonl`, 'utf8'),
  ...Object.fromEntries(Object.entries(stackLogFiles()).map(([f, t]) => [`results/stack/${f}`, t])) });

// Names (never values) of where the PIN or a token was found.
export function secretHits({ pin, tokens, profile, consoleLines }, sources = defaultSources()) {
  const all = { ...sources, 'Chrome console': consoleLines.join('\n') };
  for (const f of readdirSync(profile, { recursive: true })) {
    const p = `${profile}/${f}`;
    if (statSync(p, { throwIfNoEntry: false })?.isFile()) all[`browser profile ${f}`] = readFileSync(p, 'latin1');
  }
  const needles = [['PIN', (x) => hasPin(x, pin)],
    ...tokens.map((t, i) => [`token ${i + 1}`, (x) => x.includes(t) || x.includes(encodeURIComponent(t))])];
  const hits = [];
  for (const [what, has] of needles)
    for (const [src, text] of Object.entries(all))
      text.split('\n').forEach((l, i) => { if (has(l)) hits.push(`${what} in ${src} line ${i + 1}`); });
  return hits;
}

export async function callAgain(page) {
  await page.goto('http://127.0.0.1:8800/?test=1');
  const postAt = Date.now();
  const [res] = await Promise.all([
    page.waitForResponse((r) => r.url().endsWith('/calls') && r.request().method() === 'POST'),
    page.click('#call'),
  ]);
  const call = await res.json();
  await page.waitForFunction(() => window.__synapse.error || typeof window.__say === 'function', null, { timeout: 30000 });
  return { call, postAt };
}

export async function hangUp(page) {
  await page.click('#hangup');
  await page.waitForFunction(() => !!window.__synapse.ended, null, { timeout: 10000 });
}

export async function keypadVerify(page, c) {
  await page.evaluate(([i, p, l]) => {
    document.getElementById('cust').value = i; document.getElementById('pin').value = p; document.getElementById('last4').value = l;
  }, [c.id, c.pin, c.last4]);
  await page.click('#verify');
  const cleared = await page.evaluate(() => ['cust', 'pin', 'last4'].every((id) => document.getElementById(id).value === ''));
  await page.waitForFunction(() => ['s-verified', 's-refused'].some((id) => document.getElementById(id).classList.contains('on')), null, { timeout: 15000 });
  const on = (id) => page.evaluate((x) => document.getElementById(x).classList.contains('on'), id);
  return { verified: await on('s-verified'), refused: await on('s-refused'), cleared };
}

export async function toLostCard(page, call, wavLost) {
  await page.waitForFunction(() => document.getElementById('s-agent').classList.contains('on'), null, { timeout: 30000 });
  await waitQuiet(page, 0);
  const fdId = (await page.evaluate(() => window.__synapse)).agents[0];
  const t = await say(page, wavLost);
  await page.waitForFunction((fd) => { const a = window.__synapse.agents; return a.length === 1 && a[0] !== fd; }, fdId, { timeout: 60000 });
  await waitQuiet(page, t.end, [fdId]);
  const lcId = (await page.evaluate(() => window.__synapse)).agents[0];
  return { fdId, lcId, t };
}
