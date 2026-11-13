// Checks of the suite's own helpers. They need no stack: run alone with `npx playwright test tests/lib.spec.mjs`.
import { test, expect } from '@playwright/test';
import { spawn } from 'node:child_process';
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { createServer } from 'node:net';
import { saysDebitFrozen, trimWav } from '../lib/caller.mjs';
import { hasPin, lsof, redact } from '../lib/stack.mjs';
import { PLACES, callLimits, creds, memoryAccess, parsePorts, namesOnlyDay, pickPlace, pickWeekday, restartContainers, secretHits, stackStatus, waitHealthy } from '../lib/flow.mjs';

test('lsof keeps the lines of a status-1 exit and treats empty output as none', async () => {
  const fail = (stdout, status = 1) => () => { throw Object.assign(new Error('exit'), { status, stdout }); };
  const line = 'gvproxy 4321 me 7u IPv4 0x1 0t0 TCP *:8800 (LISTEN)';
  expect(lsof([], fail(`COMMAND PID USER FD TYPE DEVICE SIZE/OFF NODE NAME\n${line}\n`))).toEqual([line]);
  expect(lsof([], fail(''))).toEqual([]);
  expect(() => lsof([], fail('', 2))).toThrow();
  expect(() => lsof([], () => { throw Object.assign(new Error('spawn lsof ENOENT'), { code: 'ENOENT' }); })).toThrow();

  // the real thing: one live pid with a listener and one pid that has exited
  const server = createServer().listen(0, '127.0.0.1');
  await new Promise((r) => server.once('listening', r));
  const gone = spawn('true');
  await new Promise((r) => gone.once('exit', r));
  try {
    const lines = lsof(['-a', '-p', `${process.pid},${gone.pid}`, '-iTCP', '-sTCP:LISTEN']);
    expect(lines.some((l) => l.includes(`127.0.0.1:${server.address().port}`))).toBe(true);
  } finally {
    server.close();
  }
});

test('saysDebitFrozen accepts only a statement that the debit card is or was already frozen', () => {
  for (const yes of [
    '1. **Debit card (CARD-1001-A)**: already frozen.', // run B
    'Since the debit card is already frozen, I assume you want the credit card frozen.', // run B
    'Your debit card is frozen.', 'Your debit card was already frozen on an earlier call.', 'The debit card has been frozen.',
    'Your debit card is still frozen, and your credit card is active.',
  ]) expect(saysDebitFrozen(yes), yes).toBe(true);
  for (const no of [
    'Your debit card is no longer frozen.', 'Once confirmed, your debit card will be frozen.', 'Is your debit card frozen?',
    "Your debit card isn't frozen yet.", 'Your debit card is not frozen.', 'Your debit card was never frozen.',
    'Your debit card was unfrozen yesterday.', 'I am going to have your debit card frozen.', 'If you say yes, the debit card is frozen.',
    'Your credit card is frozen and your debit card is active.', 'Your debit card and credit card: the credit card is frozen.',
    'Which card do you want frozen, the debit card?', 'Your debit card is active.', 'The debit card you want frozen ends in 1111.',
  ]) expect(saysDebitFrozen(no), no).toBe(false);
});

test('trimWav cuts trailing silence to 30 ms and keeps a valid header', () => {
  const rate = 24000, tone = rate / 2, silence = rate; // 0.5 s tone, then 1 s of silence
  const wav = Buffer.alloc(44 + 2 * (tone + silence));
  wav.write('RIFF', 0); wav.writeUInt32LE(wav.length - 8, 4); wav.write('WAVEfmt ', 8); wav.writeUInt32LE(16, 16);
  wav.writeUInt16LE(1, 20); wav.writeUInt16LE(1, 22); wav.writeUInt32LE(rate, 24); wav.writeUInt32LE(rate * 2, 28);
  wav.writeUInt16LE(2, 32); wav.writeUInt16LE(16, 34); wav.write('data', 36); wav.writeUInt32LE(2 * (tone + silence), 40);
  for (let i = 0; i < tone; i++) wav.writeInt16LE(Math.round(8000 * Math.sin(i / 5)) || 1000, 44 + 2 * i);
  const { buf, trimmedMs } = trimWav(wav);
  expect(trimmedMs).toBe(970);
  expect(buf.readUInt32LE(40)).toBe(2 * (tone + rate * 0.03));
  expect(buf.readUInt32LE(4)).toBe(buf.length - 8);
});

test('redact removes the PIN anywhere, both tokens plain and URL-encoded, and ice-pwd values', () => {
  const tok = 'ab+c/d=e.f';
  const text = `pin 9876 x9876y ${tok} ${encodeURIComponent(tok)} a=ice-pwd:Secret123 next`;
  const out = redact(text, '9876', [tok]);
  expect(out).toBe('pin [pin] x[pin]y [token] [token] a=ice-pwd:[redacted] next');
});

test('hasPin finds the PIN alone or next to letters, but not inside longer numbers, decimal fractions or long hex hashes', () => {
  for (const yes of ['pin 9876', 'pin9876', 'x9876y', '"9876"', 'PIN=9876;', 'ab9876', 'pinXY9876ZZ', 'pin. 9876', 'v.9876', 'pin=.9876', 'cpu: .9876', 'was sent.9876'])
    expect(hasPin(yes, '9876'), yes).toBe(true);
  for (const no of ['198765', '19876', '98761', '--hash=sha256:661c298b9876edebead0c91edd2b0037', 'deadbeef9876cafe0000', '"cpu_time": 0.9876, "task"'])
    expect(hasPin(no, '9876'), no).toBe(false);
});

test('creds reads the seed data', () => {
  expect(creds('C1001').debit).toBe('CARD-1001-A');
  expect(creds('C1002').debit).toBe('CARD-1002-A');
  const [a, b] = [creds('C1001'), creds('C1002')];
  for (const c of [a, b]) { expect(c.pin).toMatch(/^\d{4}$/); expect(c.last4).toMatch(/^\d{4}$/); }
  expect(a.pin).not.toBe(b.pin);
  expect(() => creds('C9999')).toThrow();
});

test('memoryAccess keeps this call\'s recall statuses only', () => {
  const id = '0123456789abcdef0123456789abcdef', other = 'fedcba9876543210fedcba9876543210';
  const line = (m, i, path, code) => `INFO:     10.89.0.5:4242 - "${m} /calls/${i}/${path} HTTP/1.1" ${code} OK`;
  const text = [
    line('GET', 'call-aaa', 'memory?q=lost+card', 200), line('GET', 'call-aaa', 'memory', 403), line('GET', 'call-bbb', 'memory', 200),
    line('POST', 'call-aaa', 'memory', 200), line('GET', 'call-aaa', 'memory', 200), line('GET', 'call-aaa', 'state', 200),
    `memory-1  | ${line('GET', id, 'memory', 200)}`, line('GET', other, 'memory', 404), line('POST', id, 'memory', 200),
  ].join('\n');
  expect(memoryAccess(text, 'call-aaa')).toEqual([200, 403, 200]);
  expect(memoryAccess(text, 'call-aaa', 'POST')).toEqual([200]);
  expect(memoryAccess(text, id)).toEqual([200]);
  expect(memoryAccess(text, id, 'POST')).toEqual([200]);
  expect(memoryAccess('', 'call-aaa')).toEqual([]);
});

test('parsePorts reads every mapping', () => {
  expect(parsePorts('127.0.0.1:8800->8800/tcp, 0.0.0.0:3000->3000/tcp, 127.0.0.1:9982->9982/udp')).toEqual([
    { host: '127.0.0.1', port: 8800, proto: 'tcp' }, { host: '0.0.0.0', port: 3000, proto: 'tcp' }, { host: '127.0.0.1', port: 9982, proto: 'udp' }]);
});

test('parsePorts expands a port range', () => {
  expect(parsePorts('127.0.0.1:8800->8800/tcp, 0.0.0.0:9000-9002->9000-9002/tcp')).toEqual([
    { host: '127.0.0.1', port: 8800, proto: 'tcp' }, { host: '0.0.0.0', port: 9000, proto: 'tcp' },
    { host: '0.0.0.0', port: 9001, proto: 'tcp' }, { host: '0.0.0.0', port: 9002, proto: 'tcp' }]);
});

test('callLimits refuses a malformed limit and resolves ${VAR:-default}', () => {
  const compose = (v) => `  callstate:\n    environment:\n      CALL_RATE_LIMIT: ${v}\n      CALL_RATE_WINDOW: "60"\n      MAX_CONCURRENT_CALLS: "12"\n      MAX_CALLS_PER_CLIENT: "12"\n`;
  const app = 'env_setting("CALLSTATE_PORT", "8800", int, 1, 65535)';
  const adr = 'Refusal: 429';
  for (const bad of ['"abc"', '""', '"0"', '"-5"', '"Infinity"', '"${X:+20}"', '"${A}${B}"'])
    expect(() => callLimits(compose(bad), app, adr), bad).toThrow(/CALL_RATE_LIMIT/);
  delete process.env.E2E_TEST_LIMIT;
  expect(callLimits(compose('"${E2E_TEST_LIMIT:-20}"'), app, adr).perWindow).toBe(20);
  process.env.E2E_TEST_LIMIT = '7';
  try { expect(callLimits(compose('${E2E_TEST_LIMIT:-20}'), app, adr).perWindow).toBe(7); } finally { delete process.env.E2E_TEST_LIMIT; }
});

test('pickPlace cycles by least recent use', () => {
  expect(PLACES).toHaveLength(16);
  expect(pickPlace([])).toBe('bakery');
  expect(pickPlace([{ ts: '2026-01-01T00:00:00Z', text: 'We talked about the Bakery.' }])).toBe('pharmacy');
  const all = PLACES.map((p, i) => ({ ts: `2026-01-${String(i + 2).padStart(2, '0')}T00:00:00Z`, text: `the ${p}` }));
  all[0].ts = '2026-01-01T00:00:00Z';
  expect(pickPlace(all)).toBe('bakery');
  expect(pickPlace([{ ts: '2026-01-01T00:00:00Z', text: 'two bakeries' }])).toBe('bakery');
});

test('pickWeekday avoids days named in any row', () => {
  const r = (ts, text) => ({ ts: `2026-01-0${ts}T00:00:00Z`, text });
  expect(pickWeekday([r(1, 'bakery on Monday'), r(2, 'the library, tuesday')])).toBe('Wednesday');
  expect(pickWeekday([r(1, 'library on Monday')])).toBe('Tuesday'); // another place's row counts
  const days = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];
  // every day named; Thursday's row is dated 2025, the others 2026, so Thursday is the oldest mention
  const rows = days.map((d, i) => (d === 'Thursday' ? { ts: '2025-12-01T00:00:00Z', text: `bakery ${d}` } : r(i + 1, `library ${d}`)));
  expect(pickWeekday(rows)).toBe('Thursday');
});

test('namesOnlyDay passes only a reply that names the expected weekday and no other', () => {
  expect(namesOnlyDay('It was on monday.', 'Monday')).toBe(true);
  expect(namesOnlyDay('Monday, and again on Monday.', 'Monday')).toBe(true);
  expect(namesOnlyDay('A Monday call and a Tuesday call.', 'Monday')).toBe(false);
  expect(namesOnlyDay('It was Tuesday.', 'Monday')).toBe(false);
  expect(namesOnlyDay('I found nothing.', 'Monday')).toBe(false);
});

test('secretHits names what leaked and never the value', () => {
  const dir = mkdtempSync(`${tmpdir()}/e2e-profile-`);
  try {
    mkdirSync(`${dir}/Default`);
    writeFileSync(`${dir}/Default/Cookies`, 'a\nx 4821 y\n');
    const hits = secretHits({ pin: '4821', tokens: [], profile: dir, consoleLines: [] }, {});
    expect(hits).toEqual(['PIN in browser profile Default/Cookies line 2']);
    expect(hits.join()).not.toContain('4821');
    writeFileSync(`${dir}/Default/Cookies`, 'a14821b');
    expect(secretHits({ pin: '4821', tokens: [], profile: dir, consoleLines: [] }, {})).toEqual([]);
    const t = secretHits({ pin: '4821', tokens: ['a+b'], profile: dir, consoleLines: ['x a%2Bb'] }, {});
    expect(t).toEqual(['token 1 in Chrome console line 1']);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('waitHealthy rejects naming the container that is not healthy', async () => {
  const err = await waitHealthy(['a', 'b'], 50, (n) => (n === 'a' ? 'healthy' : 'starting')).catch((e) => e);
  expect(err).toBeInstanceOf(Error);
  expect(err.message).toMatch(/not healthy after 50 ms: b\b/);
  expect(err.message).not.toMatch(/: .*\ba\b/);
});

test('waitHealthy keeps the last probe error and never gives a probe more than the time left', async () => {
  const seen = [];
  const err = await waitHealthy(['a'], 40, (n, t) => { seen.push(t); throw new Error('no such container'); }).catch((e) => e);
  expect(err.message).toContain('a (no such container)');
  expect(Math.max(...seen)).toBeLessThanOrEqual(40);
});

test('restartContainers waits for a newer start time as well as healthy', async () => {
  let t = 100, restarted = false, polls = 0;
  const d = { restart: () => { restarted = true; }, started: () => { polls++; return polls > 3 ? 200 : t; }, health: () => 'healthy', timeoutMs: 5000 };
  await restartContainers(['x'], d);
  expect(restarted).toBe(true);
  expect(polls).toBeGreaterThan(3); // 1 before, then old time plus healthy kept waiting
  const stuck = { restart: () => {}, started: () => 100, health: () => 'healthy', timeoutMs: 30 };
  await expect(restartContainers(['x'], stuck)).rejects.toThrow(/x/);
});

test('stackStatus reports a spawn failure instead of an empty message', () => {
  const s = stackStatus('/nonexistent/stack.sh');
  expect(s.ok).toBe(false);
  expect(s.text).toContain('ENOENT');
});

test('pickPlace and pickWeekday never throw', () => {
  expect(pickPlace(undefined)).toBe('bakery');
  expect(pickPlace('x')).toBe('bakery');
  expect(pickWeekday(null)).toBe('Monday');
  expect(pickWeekday('x')).toBe('Monday');
});

test('secretHits matches lower-case percent-encoding and rejects an empty token', () => {
  const dir = mkdtempSync(`${tmpdir()}/e2e-profile-`);
  try {
    const o = { pin: '4821', tokens: ['a+b/c'], profile: dir, consoleLines: ['x a%2bb%2fc'] };
    expect(secretHits(o, {})).toEqual(['token 1 in Chrome console line 1']);
    expect(() => secretHits({ ...o, tokens: [''] }, {})).toThrow(/empty token/);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('callLimits reads the callstate environment, falls back to app.py, and names a missing setting', () => {
  const compose = `services:
  livekit:
    environment:
      CALL_RATE_LIMIT: "99"
  callstate:
    environment:
      CALL_RATE_LIMIT: "20"  # per window
      CALL_RATE_WINDOW: "60"
      MAX_CONCURRENT_CALLS: "12"
      CALL_ALLOWED_ORIGINS: "http://localhost:8800,http://127.0.0.1:8800"
    ports:
      - "127.0.0.1:8800:8800/tcp"
  memory:
    environment:
      MAX_CALLS_PER_CLIENT: "77"
`;
  const app = 'env_setting("MAX_CALLS_PER_CLIENT", "3", int, 1)\nenv_setting("CALLSTATE_PORT", "8800", int, 1, 65535)';
  const adr = '- Refusal: 429 with `Retry-After`, body `too many calls`.';
  expect(callLimits(compose, app, adr)).toEqual({ perWindow: 20, windowSeconds: 60, concurrent: 12, perClient: 3, refusalStatus: 429, origin: 'http://127.0.0.1:8800' });
  expect(() => callLimits(compose.replace('MAX_CONCURRENT_CALLS: "12"', ''), app, adr)).toThrow(/MAX_CONCURRENT_CALLS/);
  expect(() => callLimits(compose, app, 'no status here')).toThrow(/0019/);
  const real = callLimits();
  expect(real.perWindow).toBeGreaterThan(0);
  expect(real.origin).toMatch(/^http:\/\/127\.0\.0\.1:\d+$/);
});

test('every moved spike check names a test that exists', () => {
  const readme = readFileSync(new URL('../README.md', import.meta.url), 'utf8');
  const section = readme.split(/^## Retired spike checks\s*$/m)[1];
  expect(section, 'README has no "## Retired spike checks" section').toBeTruthy();
  const rows = section.split(/^## /m)[0].split('\n').filter((l) => l.startsWith('|')).slice(2)
    .map((l) => l.replace(/^\||\|\s*$/g, '').split(/ \| /).map((c) => c.trim()));
  expect(rows.length).toBeGreaterThanOrEqual(15);
  for (const [check, status, by] of rows) {
    expect(['moved', 'deferred', 'dropped'], `${check}: status`).toContain(status);
    if (status === 'moved') {
      const m = by.match(/`(tests\/[\w.-]+)` :: (.+)$/);
      expect(m, `${check}: needs \`tests/<file>\` :: <text>`).toBeTruthy();
      const file = readFileSync(new URL(`../${m[1]}`, import.meta.url), 'utf8');
      expect(file, `${check}: text not found in ${m[1]}`).toContain(m[2]);
    } else {
      expect(by.length, `${check}: reason too short`).toBeGreaterThanOrEqual(20);
    }
  }
});
