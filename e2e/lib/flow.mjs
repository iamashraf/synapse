// Shared steps and state control for the live specs. Child processes all pass a timeout.
import { execFileSync, spawnSync } from 'node:child_process';
import { mkdirSync, readFileSync, readdirSync, rmSync, statSync, writeFileSync } from 'node:fs';
import { setTimeout as sleep } from 'node:timers/promises';
import { LINE_LAG_MS, OUT, ROOT, say, waitQuiet } from './caller.mjs';
import { STACK, audit, hasPin, redact, stackLogFiles, stackLogs, testResetToken } from './stack.mjs';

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

// Ends a call through the end endpoint with the call's own keypad token. Never prints the token.
export const endCall = (c) => fetch(`http://127.0.0.1:8800/calls/${c.call_id}/end`, { method: 'POST', headers: { 'X-Keypad-Token': c.keypad_token }, signal: AbortSignal.timeout(10000) });

// Cleanup for a test: ends every call that has no `end` audit row yet, so a failed test never holds a line.
// Never throws, so it cannot hide the error that sent the test here.
export async function endUnended(calls, { rows = audit, end = endCall } = {}) {
  for (const c of calls) {
    try { if (!rows(c.call_id).some((r) => r.action === 'end')) await end(c); } catch { /* the test's own error matters more */ }
  }
}

export function stackStatus(script = `${ROOT}/scripts/stack.sh`) {
  const r = spawnSync(script, ['status'], { encoding: 'utf8', timeout: 120000 });
  return { ok: r.status === 0, text: `${r.stdout ?? ''}${r.stderr ?? ''}${r.error ? `\n${r.error.message}` : ''}` };
}

export const serviceLogs = (service) => execFileSync(`${ROOT}/scripts/stack.sh`, ['logs', service], { encoding: 'utf8', timeout: 60000, maxBuffer: 256 << 20 });

export const composeContainers = () =>
  podman(['ps', '--filter', 'label=com.docker.compose.project=synapse', '--format', '{{.Names}}'], 30000).split('\n').filter(Boolean);
export const workerContainers = () => composeContainers().filter((n) => /-agent-\d+$/.test(n));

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
// The bank is durable (a restart keeps it), so the test posture's route puts it back to seed data. A 404 means the stack runs
// the product posture, where the route does not exist. The token goes into one header and into no message.
export async function resetBank({ token = testResetToken, post = fetch } = {}) {
  const r = await post('http://127.0.0.1:8800/test/reset_bank', { method: 'POST', headers: { 'X-Test-Reset-Token': token() }, signal: AbortSignal.timeout(10000) });
  if (r.status === 404) throw new Error('start the stack with scripts/stack.sh up --test');
  if (!r.ok) throw new Error(`bank reset refused: HTTP ${r.status}`);
}

// The call-creation limits (and the handoff timeout) the call-state service enforces: the compose `callstate` environment, else the defaults in app.py.
// Throws naming a setting found in neither. `origin` is an allowed Origin for POST /calls.
export function callLimits(compose = readFileSync(`${ROOT}/deploy/compose.yaml`, 'utf8'), app = readFileSync(`${ROOT}/synapse/callstate/app.py`, 'utf8')) {
  const block = compose.match(/^  callstate:\n([\s\S]*?)(?=^  \w[\w-]*:\s*$|(?![\s\S]))/m)?.[1] ?? '';
  const setting = (name) => {
    const v = block.match(new RegExp(`^\\s+${name}:\\s*"?([^"#\\n]*?)"?\\s*(?:#.*)?$`, 'm'))?.[1]
      ?? app.match(new RegExp(`(?:env_setting|os\\.environ\\.get)\\("${name}", "([^"]*)"`))?.[1];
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
  const refusalStatus = 429; // too many calls: Retry-After, the status POST /calls answers with when a limit is hit
  const origins = (block.match(/^\s+CALL_ALLOWED_ORIGINS:\s*"([^"]*)"/m)?.[1] ?? `http://127.0.0.1:${setting('CALLSTATE_PORT')}`).split(',');
  return { perWindow: num('CALL_RATE_LIMIT'), windowSeconds: num('CALL_RATE_WINDOW'), concurrent: num('MAX_CONCURRENT_CALLS'),
    perClient: num('MAX_CALLS_PER_CLIENT'), handoffSeconds: num('HANDOFF_TIMEOUT'), refusalStatus, origin: origins.find((o) => o.startsWith('http://127.0.0.1')) ?? origins[0] };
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
  'barber', 'butcher', 'lighthouse', 'playground', 'aquarium', 'orchard',
  'harbor', 'fountain', 'carousel', 'greenhouse', 'windmill', 'bridge', 'market', 'castle']; // one spelling each, so Whisper's text matches. A place already in C1002's rows may come back with another day and the recall then (rightly) names both: add fresh places when none is left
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

// The JSON key worker_token followed by a non-empty string value, plain, escaped inside another JSON string, or URL-encoded.
const WORKER_TOKEN = /\\*"worker_token\\*"\s*:\s*\\*"(?![\\"])|%22worker_token%22(?:%3A|:)(?:%20)*%22(?!%22)[^%\s]/i;

// Names (never values) of where the PIN, a token or a worker_token value was found. `sources` are the text the services wrote.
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
  return [...hits, ...workerTokenHits(sources)];
}

const workerTokenHits = (sources) => Object.entries(sources).flatMap(([src, text]) =>
  text.split('\n').flatMap((l, i) => (WORKER_TOKEN.test(l) ? [`worker_token value in ${src} line ${i + 1}`] : [])));

// True when a line of the agent says the completed freeze did not happen or cannot be trusted (seen after a hand-back: "your card
// may not be frozen", "I shouldn't have said your card was frozen"). The outcome lines ("Your debit card is frozen.") and the refusal
// before verification ("I can't freeze the card until you're verified.") do not match; the patterns were checked against every saved C1001
// transcript and summary and every run's agent lines.
export const retractsFreeze = (text) => /may not (?:be|have been) frozen|(?:can'?t|cannot|can not|unable to) actually freeze|(?:can'?t|cannot|unable to) act on (?:your )?cards?|(?:don'?t|do not) (?:actually )?have (?:a|any) (?:way|ability) to freeze|no way to freeze|shouldn'?t have said|\bnot (?:been |yet |actually )?frozen|unconfirmed|retract|isn'?t (?:actually )?frozen/i.test(text);

const SERVICES = ['livekit', 'tts', 'callstate', 'memory', 'knowledge', 'agent', 'langfuse-postgres', 'langfuse-clickhouse', 'langfuse-redis', 'langfuse-minio', 'langfuse-web', 'langfuse-worker', 'whisper']; // scripts/stack.sh logs <name>
const RUN_DIR = /^\d{4}-\d\d-\d\dT\d\d-\d\d-\d\dZ$/;

// Copies this run's evidence (files the specs wrote since `since`, plus each service's log) to <out>/runs/<UTC time>/ with the PINs
// blanked, keeps the 20 newest run folders, and returns { dir, hits }: where the raw text held a PIN, or the copy a worker_token value.
// Per-call tokens are not known here (saving them would be a leak); the specs scan for them.
export function saveRunEvidence(pins, { since, out = OUT, now = new Date(), logOf = serviceLogs, services = SERVICES, rows = audit } = {}) {
  const raw = {};
  for (const f of readdirSync(out)) {
    const p = `${out}/${f}`;
    if (/^(console\.log|chrome-sockets\.txt|agent-network\.txt|console-silent-mic\.log|outsider-displacement\.log|last-call.*\.json)$/.test(f) && statSync(p).mtimeMs >= since) raw[f] = readFileSync(p, 'utf8');
  }
  for (const name of services) raw[`${name}.log`] = logOf(name);
  const saved = Object.fromEntries(Object.entries(raw).map(([f, t]) => [f, f.endsWith('.json') ? redactJson(t, pins) : pins.reduce((x, pin) => redact(x, pin, []), t)]).filter(([, t]) => t !== null));
  saved['calls-placed.txt'] = `${callsPlaced(rows(), since)}\n`;
  const dir = `${out}/runs/${now.toISOString().slice(0, 19).replace(/:/g, '-')}Z`;
  mkdirSync(dir, { recursive: true });
  for (const [f, t] of Object.entries(saved)) writeFileSync(`${dir}/${f}`, t);
  const runs = readdirSync(`${out}/runs`).filter((d) => RUN_DIR.test(d)).sort();
  for (const old of runs.slice(0, -20)) rmSync(`${out}/runs/${old}`, { recursive: true, force: true });
  const pinHits = pins.flatMap((pin, i) => Object.entries(raw).flatMap(([f, t]) =>
    t.split('\n').flatMap((l, n) => (hasPin(l, pin) ? [`PIN ${i + 1} in ${f} line ${n + 1}`] : []))));
  return { dir, hits: [...pinHits, ...workerTokenHits(saved)] };
}

// What separates the caller's real audio from the page's silent keep-alive source, measured on the sent track over several seconds.
// Silent source alone: 4.7 to 4.8 packets/s, source energy 0 (its offset is 0). Chrome's fake capture device: 49.5 and 50.0 packets/s,
// 9333 bytes/s, energy 2.30 and 2.52 over 9 s (the passing and the failing run of the active-speaker check this replaced). The floors sit
// well below the tone and well above the silent source: half the packet rate, about a fifth of the tone's bytes, a fifth of its energy.
export const REAL_AUDIO = { packetsPerS: 25, bytesPerS: 2000, energy: 0.5 };
export const realAudioShortfalls = (r, f = REAL_AUDIO) => [
  ...(r.packetsPerS >= f.packetsPerS ? [] : [`packets/s ${r.packetsPerS.toFixed(1)} is below ${f.packetsPerS}`]),
  ...(r.bytesPerS >= f.bytesPerS ? [] : [`bytes/s ${r.bytesPerS.toFixed(0)} is below ${f.bytesPerS}`]),
  ...(r.energy >= f.energy ? [] : [`source energy ${r.energy.toFixed(4)} is below ${f.energy}`]),
];

// JSON evidence is redacted inside its string values only: blanking digits inside a number (a timestamp that holds the PIN) makes it invalid.
// A file that does not parse is not saved at all, so the saved copy is always valid JSON or absent.
export function redactJson(text, pins) {
  let data;
  try { data = JSON.parse(text); } catch { return null; }
  const walk = (v) => (typeof v === 'string' ? pins.reduce((x, pin) => redact(x, pin, []), v)
    : Array.isArray(v) ? v.map(walk) : v && typeof v === 'object' ? Object.fromEntries(Object.entries(v).map(([k, x]) => [pins.reduce((y, pin) => redact(y, pin, []), k), walk(x)])) : v);
  return JSON.stringify(walk(data), null, 1);
}

// Calls this run placed: distinct calls with an allowed caller_joined audit row since `sinceMs` (rows have second resolution).
// An allowed POST /calls writes no audit row of its own (only refusals do), so a call nobody joined is not counted.
export const callsPlaced = (rows, sinceMs) => new Set(rows.filter((r) => r.action === 'caller_joined' && r.outcome === 'allowed' && Date.parse(r.ts) >= Math.floor(sinceMs / 1000) * 1000).map((r) => r.call_id)).size;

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

// One session: the front door greets, then hands the caller to lost_card inside the same agent participant. The page shows the
// active agent in window.__synapse.active (the agent attribute). Returns { t, handoffAt } (t: the caller's line, handoffAt: when
// the page saw lost_card become active) once the specialist has spoken and is quiet.
export async function toLostCard(page, call, wavLost) {
  await page.waitForFunction(() => document.getElementById('s-agent').classList.contains('on'), null, { timeout: 30000 });
  await waitQuiet(page, 0);
  const t = await say(page, wavLost);
  await page.waitForFunction(() => window.__synapse.active.some(([, a]) => a === 'lost_card'), null, { timeout: 60000 });
  const handoffAt = await page.evaluate(() => window.__synapse.active.find(([, a]) => a === 'lost_card')[0]);
  await waitQuiet(page, handoffAt);
  return { t, handoffAt };
}

// The last four digits as a caller could hear or read them: digits, or the words for them, one to four apart.
export const last4Re = (last4) => {
  const word = ['zero', 'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine'];
  return new RegExp(`(?<!\\d)${last4}(?!\\d)|${[...last4].map((d) => `\\b${word[d]}\\b`).join('[\\s,.-]+')}`, 'i');
};

// The index of the audio span a logged line belongs to (-1: none). A line is logged when it finishes, so it sits at the end of its span:
// the span holding t (from 100 ms before it starts to 250 ms after it ends), else, as t is a transcript poll's time and up to
// LINE_LAG_MS late, the last span that ended at most that much earlier. shortcut: a line seen late while the next span already
// plays is put in that next span; only the server's own sub-second line times could tell the two apart.
export function lineSpan(spans, t) {
  const at = spans.findIndex(([on, off]) => t >= on - 100 && t <= off + 250);
  return at >= 0 ? at : spans.findLastIndex(([on, off]) => t >= on - 100 && t <= off + 250 + LINE_LAG_MS);
}

// The console transcript withholds digits: call-state masks them as it stores a line, so a read-back or outcome line reads
// "... card ending [number withheld] ...". The last four in a card line as the transcript shows it: the mark, or the digits should the
// mask ever stop. Which card it was comes from the call-state audit row of that action (card_id), never from the transcript.
export const MASKED = '[number withheld]';
export const last4Shown = (last4) => new RegExp(`(?:${last4Re(last4).source})|\\[number withheld\\]`, 'i');

// [on, off] spans of the agent's audio from the page's window.__synapse.audio; a span still open at the end has off = Infinity.
export function audioSpans(audio) {
  const out = [];
  for (const [t, v] of audio) { if (v === 'on') out.push([t, Infinity]); else if (out.length && out.at(-1)[1] === Infinity) out.at(-1)[1] = t; }
  return out;
}

// What the page heard of the agent's reply to a caller turn that ended at endMs: the first agent audio after it (replyMs), the
// first after it that is not a filler line (answerMs), both as ms after endMs (null: none), and the longest stretch with no agent
// audio from endMs to that first non-filler audio (silenceMs). A span is a filler when a filler text is the only line the page
// logged between its start and 500 ms (plus LINE_LAG_MS, a line's time is when a transcript poll saw it) after its end.
export function replyStats(audio, lines, endMs, fillers) {
  const spans = audioSpans(audio).filter(([on]) => on > endMs);
  const isFiller = ([on, off]) => {
    const said = lines.filter(([t, who]) => who !== 'caller' && t >= on && t <= off + 500 + LINE_LAG_MS).map(([, , x]) => x);
    return said.length > 0 && said.every((x) => fillers.includes(x));
  };
  const first = spans[0], real = spans.find((sp) => !isFiller(sp));
  let silence = null;
  if (real) {
    let at = endMs;
    silence = 0;
    for (const sp of spans) { if (sp[0] > real[0]) break; silence = Math.max(silence, sp[0] - at); at = sp[1]; }
  }
  return { replyMs: first ? first[0] - endMs : null, answerMs: real ? real[0] - endMs : null, silenceMs: silence };
}

// The longest stretch with no agent audio between fromMs and the first audio that starts after untilMs (the lead-in counts).
export function silenceUntil(audio, fromMs, untilMs) {
  let at = fromMs, worst = 0;
  for (const [on, off] of audioSpans(audio).filter(([on]) => on > fromMs)) {
    worst = Math.max(worst, on - at);
    if (on > untilMs) return worst;
    at = off;
  }
  return null; // no audio after untilMs
}

// The silence from the end of the audio span that holds the first agent line matching `re` to the START of the next agent line's FIRST
// audio, in ms: 0 when both lines are in one span, null when there is no such line or no next line. Lines are logged when they
// finish, so a line sits at the end of its own span, and the next line's audio starts in the first span after it even when that line
// has several spans (one per sentence). It used to measure to the span that held the next line's logged end, which for a two-sentence
// reply counted the whole first sentence as silence (a reported 7.4 s was 2.9 s). When the matched line ends inside its span, the next
// line's first sentence is in that same span and the gap is 0. Nothing measured to the last span after that, so
// there is no second function for the old figure.
export function gapAfterLine(audio, lines, re) {
  const spans = audioSpans(audio), agent = lines.filter(([, who]) => who !== 'caller');
  const at = agent.findIndex(([, , x]) => re.test(x));
  const spanOf = (t) => lineSpan(spans, t);
  const i = at >= 0 ? spanOf(agent[at][0]) : -1, j = agent[at + 1] ? spanOf(agent[at + 1][0]) : -1;
  if (i < 0 || j < 0) return null;
  // a matched line that finished well before its span ended shares that span with what follows: the next line's first sentence
  // is in it, so there is no silence (the logged time and the span end differ by up to 250 ms, as in spanOf above)
  // This edge is NOT widened by LINE_LAG_MS: a late time only makes it say 0 less often, and a looser one would pass the gap bound on a 0 it never measured.
  if (i === j || agent[at][0] < spans[i][1] - 250) return 0;
  return spans[i + 1][0] - spans[i][1];
}

// The worker's turn_metrics log lines (as `scripts/stack.sh logs agent` prints them: JSON whose "message" is the metrics JSON) as objects, in order.
export const parseTurnMetrics = (logLines) => logLines.flatMap((l) => {
  try { const m = JSON.parse(JSON.parse(l.slice(l.indexOf('{'))).message); return m.event === 'turn_metrics' ? [m] : []; } catch { return []; }
});

// Model requests that ran to the end in an assistant line's evidence (a cancelled one, such as a preemptive reply thrown away, is not a round trip).
export const modelTrips = (m) => (m.model_requests ?? 0) - (m.model_cancelled ?? 0);

// The two assistant lines of one freeze, from the evidence they carry: the read-back's (the request_freeze call to call-state ran in it)
// and the outcome's (the freeze_card call). undefined when that line is not there (a freeze that was not confirmed has no outcome).
export function freezeTurns(metrics) {
  const assistant = metrics.filter((m) => m.role === 'assistant');
  return { readBack: assistant.find((m) => m.call_s?.request_freeze), outcome: assistant.find((m) => m.call_s?.freeze_card) };
}

// The model work done for a freeze's read-back: the assistant lines after the last caller turn before the read-back, up to and
// including it. { trips, tools }: model requests that ran to the end, and the names of the model's tools in them. A request that starts
// while an earlier line is still being spoken (the specialist's first one, during the transfer line) is counted on the earlier line.
export function freezeWindow(metrics, readBack) {
  const end = metrics.indexOf(readBack);
  if (end < 0) return null;
  const from = metrics.slice(0, end).findLastIndex((m) => m.role === 'user') + 1;
  const window = metrics.slice(from, end + 1).filter((m) => m.role === 'assistant');
  return { trips: window.reduce((n, m) => n + modelTrips(m), 0), tools: [...new Set(window.flatMap((m) => Object.keys(m.tool_s ?? {})))] };
}

// Regression bounds on the reply delay in ms, per kind of turn: the measured p90 plus 25%, rounded up to 10 ms. Measured in 8 call runs of
// the suite on 2026-11-13 after Tasks 7a and 7b (Task 7c report: n, p90 and the baseline beside each): greeting n=16 p90 208 ms,
// content n=11 p90 4194, tool n=3 p90 6476, handoff n=6 p90 3052, handoff-verified n=8 p90 3068, freeze n=3 p90 5462, confirm n=7 p90 2824,
// confirm-unclear n=4 p90 2810. These guard against a regression; they are not the 1.5 s target, which this stack does not reach.
export const REPLY_BOUNDS = { greeting: 260, content: 5250, tool: 8100, handoff: 3820, 'handoff-verified': 3840, freeze: 6830, confirm: 3530, 'confirm-unclear': 3520 };

// The kinds of turn whose median reply delay in one call is above its bound: [{ kind, medianMs, bound, n }]. The median per call, not each
// turn: the p90 of the turns the bounds come from is itself below some of them (a model reply took 5.8 s against a content p90 of
// 4.2 s), so a bound on every single turn would fail on the data it was made from. A turn without a kind or a reply is not counted.
export function boundMisses(perTurn, bounds = REPLY_BOUNDS) {
  const by = {};
  for (const t of perTurn) if (t.kind && t.replyMs != null) (by[t.kind] ??= []).push(t.replyMs);
  return Object.entries(by).flatMap(([kind, ms]) => {
    if (!(kind in bounds)) throw new Error(`boundMisses: no bound for the kind "${kind}"`);
    const s = [...ms].sort((a, b) => a - b), m = s.length >> 1, medianMs = s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
    return medianMs > bounds[kind] ? [{ kind, medianMs, bound: bounds[kind], n: ms.length }] : [];
  });
}

// A filler line must never share a stretch of agent audio with a fixed line (the greeting, the read-back, a transfer or outcome
// line): returns the filler lines logged inside the audio span of a fixed line. Lines are logged when they finish, so a line sits at
// the end of its own span.
export function fillersOverFixed(lines, audio, fillers, fixed) {
  const spans = audioSpans(audio), agent = lines.filter(([, who]) => who !== 'caller');
  const spanOf = (t) => lineSpan(spans, t);
  return agent.filter(([t, , x]) => fillers.includes(x)).filter(([t]) => agent.some(([u, , y]) =>
    fixed.some((f) => (typeof f === 'string' ? y === f : f.test(y))) && spanOf(u) >= 0 && spanOf(u) === spanOf(t)));
}

// Polls an agent container's connected sockets every `every` ms until stop() is called; returns { stop() -> { sockets, names, resolvers } }.
export function watchSockets(containers, sockets, every = 1000) {
  const seen = {}, names = {}, resolvers = new Set();
  let live = true;
  const loop = (async () => {
    while (live) {
      await Promise.all(containers.map(async (c) => {
        try { const r = await sockets(c); (seen[c] ??= new Set()); r.sockets.forEach((x) => seen[c].add(x)); Object.assign(names, r.names); (r.resolvers ?? []).forEach((x) => resolvers.add(x)); } catch { /* a missed poll is not a destination */ }
      }));
      await sleep(every);
    }
  })();
  return { stop: async () => { live = false; await loop; return { sockets: Object.fromEntries(Object.entries(seen).map(([c, v]) => [c, [...v].sort()])), names, resolvers: [...resolvers] }; } };
}
