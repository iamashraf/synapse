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

export function stackStatus(script = `${ROOT}/scripts/stack.sh`) {
  const r = spawnSync(script, ['status'], { encoding: 'utf8', timeout: 30000 });
  return { ok: r.status === 0, text: `${r.stdout ?? ''}${r.stderr ?? ''}${r.error ? `\n${r.error.message}` : ''}` };
}

export const serviceLogs = (service) => execFileSync(`${ROOT}/scripts/stack.sh`, ['logs', service], { encoding: 'utf8', timeout: 60000, maxBuffer: 256 << 20 });

export const composeContainers = () =>
  podman(['ps', '--filter', 'label=com.docker.compose.project=synapse', '--format', '{{.Names}}'], 30000).split('\n').filter(Boolean);
export const workerContainers = () => composeContainers().filter((n) => /-(front_door|lost_card|agent)-\d+$/.test(n));

export const podmanHealth = (name, timeout = 30000) => podman(['inspect', '--format', '{{.State.Health.Status}}', name], timeout).trim();
export const podmanStarted = (name, timeout = 30000) => Number(podman(['inspect', '--format', '{{.State.StartedAt.Unix}}', name], timeout).trim());

// Polls until every name reports healthy. health(name, probeTimeoutMs) may throw; the last error is kept for the rejection.
export async function waitHealthy(names, timeoutMs = 90000, health = podmanHealth) {
  const end = Date.now() + timeoutMs;
  for (;;) {
    const bad = [];
    for (const n of names) {
      try { if (health(n, Math.max(1, Math.min(30000, end - Date.now()))) !== 'healthy') bad.push(n); } catch (e) { bad.push(`${n} (${e.message})`); }
    }
    if (!bad.length) return;
    if (Date.now() >= end) throw new Error(`not healthy after ${timeoutMs} ms: ${bad.join(', ')}`);
    await sleep(Math.min(1000, Math.max(1, end - Date.now())));
  }
}

// A container counts as back only with a newer start time than before the restart, and healthy.
export async function restartContainers(names, d = {}) {
  const { restart = (n) => podman(['restart', n], 120000), started = podmanStarted, health = podmanHealth, timeoutMs = 90000 } = d;
  const before = Object.fromEntries(names.map((n) => [n, started(n)]));
  for (const n of names) restart(n);
  await waitHealthy(names, timeoutMs, (n, t) => (started(n, t) > before[n] ? health(n, t) : 'not restarted yet'));
}
// The bank is in this container's memory, so a restart returns it to seed data.
export const resetBank = () => restartContainers(['synapse-callstate-1']);

// The call-creation limits the call-state service enforces: the compose `callstate` environment, else the defaults in app.py.
// Throws naming a setting found in neither. `origin` is an allowed Origin for POST /calls.
export function callLimits(compose = readFileSync(`${ROOT}/deploy/compose.yaml`, 'utf8'), app = readFileSync(`${ROOT}/synapse/callstate/app.py`, 'utf8'),
  adr = readFileSync(`${ROOT}/docs/decisions/0019-protected-call-creation.md`, 'utf8')) {
  const block = compose.match(/^  callstate:\n([\s\S]*?)(?=^  \w[\w-]*:\s*$|(?![\s\S]))/m)?.[1] ?? '';
  const setting = (name) => {
    const v = block.match(new RegExp(`^\\s+${name}:\\s*"?([^"#\\n]*?)"?\\s*(?:#.*)?$`, 'm'))?.[1]
      ?? app.match(new RegExp(`env_setting\\("${name}", "([^"]*)"`))?.[1];
    if (v === undefined) throw new Error(`callLimits: setting ${name} is in neither the compose callstate environment nor app.py`);
    const sub = v.match(/^\$\{(\w+):-([^}$]*)\}$/); // ${VAR:-default}: the default unless VAR is set here
    if (sub) return process.env[sub[1]] || sub[2];
    if (v.includes('$')) throw new Error(`callLimits: setting ${name} uses an interpolation that cannot be resolved: "${v}"`);
    return v;
  };
  const num = (name) => {
    const v = setting(name), n = v.trim() === '' ? NaN : Number(v);
    if (!Number.isFinite(n) || n <= 0) throw new Error(`callLimits: setting ${name} must be a finite number above 0, got "${v}"`);
    return n;
  };
  const refusalStatus = Number(adr.match(/Refusal: (\d{3})/)?.[1]);
  if (!refusalStatus) throw new Error('callLimits: no "Refusal: <status>" line in decision record 0019');
  const origins = (block.match(/^\s+CALL_ALLOWED_ORIGINS:\s*"([^"]*)"/m)?.[1] ?? `http://127.0.0.1:${setting('CALLSTATE_PORT')}`).split(',');
  return { perWindow: num('CALL_RATE_LIMIT'), windowSeconds: num('CALL_RATE_WINDOW'), concurrent: num('MAX_CONCURRENT_CALLS'),
    perClient: num('MAX_CALLS_PER_CLIENT'), refusalStatus, origin: origins.find((o) => o.startsWith('http://127.0.0.1')) ?? origins[0] };
}

export function parsePorts(psText) {
  // a range such as 0.0.0.0:9000-9010->9000-9010/tcp becomes one mapping per host port
  return [...psText.matchAll(/([^\s,]+):(\d+)(?:-(\d+))?->\d+(?:-\d+)?\/(\w+)/g)].flatMap((m) =>
    Array.from({ length: Number(m[3] ?? m[2]) - Number(m[2]) + 1 }, (_, i) => ({ host: m[1], port: Number(m[2]) + i, proto: m[4] })));
}

// Status codes of uvicorn access lines for `<method> /calls/<id>/memory`, with or without a query, in log order.
export function memoryAccess(logText, callId, method = 'GET') {
  const re = new RegExp(`"${method} /calls/${esc(callId)}/memory(?:\\?\\S*)? HTTP/[\\d.]+" (\\d{3})`);
  return logText.split('\n').map((l) => l.match(re)?.[1]).filter(Boolean).map(Number);
}

export const PLACES = ['bakery', 'pharmacy', 'library', 'cinema', 'museum', 'garage', 'stadium', 'airport', 'florist', 'laundry',
  'barber', 'butcher', 'lighthouse', 'playground', 'aquarium', 'orchard']; // one spelling each, so Whisper's text matches
const DAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];
const mentions = (text, word) => new RegExp(`\\b${esc(word)}\\b`, 'i').test(String(text ?? ''));
const when = (r) => Date.parse(r?.ts) || 0;
// the candidate whose latest mention in rows is oldest (never mentioned = oldest), ties to list order
function leastRecent(candidates, rows) {
  const last = (c) => rows.filter((r) => mentions(r?.text, c)).reduce((m, r) => Math.max(m, when(r)), -Infinity);
  return candidates.reduce((best, c) => (last(c) < last(best) ? c : best));
}
const list = (rows) => (Array.isArray(rows) ? rows : []);
export const pickPlace = (rows) => leastRecent(PLACES, list(rows));
// the weekday least recently named in any of the customer's rows (a day named nowhere comes first)
export const pickWeekday = (rows) => leastRecent(DAYS, list(rows));
// true when text names `day` and no other weekday (whole words, any case)
export const namesOnlyDay = (text, day) => mentions(text, day) && DAYS.every((d) => d === day || !mentions(text, d));

const defaultSources = () => ({ 'container logs': stackLogs(), 'audit log': readFileSync(`${STACK}/callstate/audit.jsonl`, 'utf8'),
  ...Object.fromEntries(Object.entries(stackLogFiles()).map(([f, t]) => [`results/stack/${f}`, t])) });

// Names (never values) of where the PIN or a token was found.
export function secretHits({ pin, tokens, profile, consoleLines }, sources = defaultSources()) {
  const all = { ...sources, 'Chrome console': consoleLines.join('\n') };
  for (const f of readdirSync(profile, { recursive: true })) {
    const p = `${profile}/${f}`;
    if (statSync(p, { throwIfNoEntry: false })?.isFile()) all[`browser profile ${f}`] = readFileSync(p, 'latin1');
  }
  if (tokens.some((t) => !t)) throw new Error('secretHits: an empty token would match every line');
  const needles = [['PIN', (x) => hasPin(x, pin)],
    ...tokens.map((t, i) => [`token ${i + 1}`, (x) => x.includes(t) || x.toLowerCase().includes(encodeURIComponent(t).toLowerCase())])];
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
  const err = await page.evaluate(() => window.__synapse.error);
  if (err) throw new Error(`page error: ${err}`);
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
  // #s-verified is never cleared by the page, so only this click's own /verify response tells the outcome
  const reply = page.waitForResponse((r) => r.url().endsWith('/verify') && r.request().method() === 'POST', { timeout: 15000 });
  await page.click('#verify');
  const cleared = await page.evaluate(() => ['cust', 'pin', 'last4'].every((id) => document.getElementById(id).value === ''));
  const ok = (await reply).ok();
  const id = ok ? 's-verified' : 's-refused'; // the page sets the flag just after the response
  await page.waitForFunction((x) => document.getElementById(x).classList.contains('on'), id, { timeout: 15000 });
  return { verified: ok, refused: !ok, cleared };
}

// `call` is unused: the signature is kept so piece 4 can use it for the one-session flow.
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
