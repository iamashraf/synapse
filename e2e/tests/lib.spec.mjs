// Checks of the suite's own helpers. They need no stack: run alone with `npx playwright test tests/lib.spec.mjs`.
import { test, expect } from '@playwright/test';
import { execFileSync, spawn } from 'node:child_process';
import { mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, utimesSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createServer } from 'node:net';
import { LINE_LAG_MS, agentText, callerText, joinWavs, longestSilenceMs, saysDebitFrozen, speechBounds, trimWav, watchLines, withLines } from '../lib/caller.mjs';
import { AGENT_DESTINATIONS, SOCKETS, clearSuiteMemory, bankSince, hasPin, intruderToken, lsof, redact, testResetToken, unexpectedDestinations } from '../lib/stack.mjs';
import { CALL_ORIGIN, stackMtls } from '../lib/origin.mjs';
import { leaks, parseSse, streamingProblems } from '../lib/console.mjs';
import { THRESHOLDS, compare, percentile, splitTurn, summarize, verdict } from '../lib/first-speech.mjs';
import { summaryText } from '../lib/summary-reporter.mjs';
import { PLACES, REAL_AUDIO, boundMisses, freezeTurns, freezeWindow, modelTrips, parseTurnMetrics, callsPlaced, realAudioShortfalls, redactJson, gapAfterLine, retractsFreeze, audioSpans, callLimits, creds, endUnended, fillersOverFixed, last4Re, last4Shown, replyStats, silenceUntil, watchSockets, memoryAccess, parsePorts, namesOnlyDay, pickPlace, pickWeekday, resetBank, restartContainers, saveRunEvidence, secretHits, stackStatus, waitHealthy } from '../lib/flow.mjs';

test('watchLines stamps each console line when first seen, updates a line in place, and keeps the last read error', async () => {
  let items = [], fail = null;
  const w = watchLines('c1', { every: 10_000, read: async () => { if (fail) throw new Error(fail); return items; } });
  items = [{ who: 'agent', text: 'Hello.' }];
  const t0 = Date.now();
  await w.poll();
  expect(w.lines).toEqual([[expect.any(Number), 'agent', 'Hello.']]);
  expect(w.lines[0][0]).toBeGreaterThanOrEqual(t0);
  const first = w.lines[0][0];
  items = [{ who: 'agent', text: 'Hello there.' }, { who: 'caller', text: 'my card' }];
  await w.poll();
  expect(w.lines.map(([, who, x]) => [who, x])).toEqual([['agent', 'Hello there.'], ['caller', 'my card']]);
  expect(w.lines[0][0]).toBe(first);
  fail = 'GET answered 403';
  await w.poll();
  expect(w.error).toBe('GET answered 403');
  await w.stop();
  const s = withLines({ audio: [] }, w.lines, null);
  expect([agentText(s, first - 1), callerText(s, first - 1)]).toEqual(['Hello there.', 'my card']);
  const bad = withLines({ audio: [] }, [], 'GET answered 403');
  expect(bad.audio).toEqual([]);
  expect(() => bad.lines.length).toThrow('transcript not read: GET answered 403');
  expect(() => agentText(bad, 0)).toThrow('transcript not read: GET answered 403');
});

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
    '1. **Debit card (CARD-1001-A)**: already frozen.',
    'Since the debit card is already frozen, I assume you want the credit card frozen.',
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

test('joinWavs puts a gap of silence between wavs and refuses wavs that do not match', () => {
  const wavOf = (samples, rate = 1000) => {
    const w = Buffer.alloc(44 + 2 * samples.length);
    w.write('RIFF', 0); w.writeUInt32LE(w.length - 8, 4); w.write('WAVEfmt ', 8); w.writeUInt32LE(16, 16);
    w.writeUInt16LE(1, 20); w.writeUInt16LE(1, 22); w.writeUInt32LE(rate, 24); w.writeUInt32LE(rate * 2, 28);
    w.writeUInt16LE(2, 32); w.writeUInt16LE(16, 34); w.write('data', 36); w.writeUInt32LE(2 * samples.length, 40);
    samples.forEach((x, i) => w.writeInt16LE(x, 44 + 2 * i));
    return w;
  };
  const joined = joinWavs([wavOf([1000, 2000]), wavOf([3000]), wavOf([4000, 5000])], 3); // 3 ms at 1000 Hz = 3 samples
  expect(joined.readUInt32LE(40)).toBe(2 * (2 + 3 + 1 + 3 + 2));
  expect(joined.readUInt32LE(4)).toBe(joined.length - 8);
  expect([...Array(11)].map((_, i) => joined.readInt16LE(44 + 2 * i))).toEqual([1000, 2000, 0, 0, 0, 3000, 0, 0, 0, 4000, 5000]);
  expect(() => joinWavs([wavOf([1]), wavOf([1], 2000)], 3)).toThrow(/rate/);
  expect(() => joinWavs([], 3)).toThrow();
  expect(longestSilenceMs(joined)).toBe(3); // the two gaps; the quiet ends of the parts are loud samples here
  expect(longestSilenceMs(wavOf([0, 0, 500, 0, 0, 0, 0, 500]))).toBe(4);
});

test('parseTurnMetrics, modelTrips and freezeTurns read the worker\'s evidence lines', () => {
  const log = (m) => `agent-1  | ${JSON.stringify({ message: JSON.stringify({ event: 'turn_metrics', role: 'assistant', ...m }), level: 'INFO' })}`;
  const lines = [log({ model_requests: 2, model_cancelled: 1, tool_s: { request_freeze: [0.1] }, call_s: { list_cards: [0.01], request_freeze: [0.01] } }),
    'agent-1  | not json', 'agent-1  | ' + JSON.stringify({ message: 'something else' }),
    log({ model_requests: 0, call_s: { confirm_freeze: [0.01], freeze_card: [0.01] } }), log({ model_requests: 1, call_s: {} })];
  const metrics = parseTurnMetrics(lines);
  expect(metrics.length).toBe(3);
  const { readBack, outcome } = freezeTurns(metrics);
  expect(modelTrips(readBack)).toBe(1); // two requests, one cancelled
  expect(modelTrips(outcome)).toBe(0);
  expect(freezeTurns(metrics.slice(2))).toEqual({ readBack: undefined, outcome: undefined });
  // the window starts after the last caller turn: a transfer line that holds the specialist's request counts, an earlier turn does not
  const m = (role, extra = {}) => ({ role, model_requests: 0, tool_s: {}, call_s: {}, ...extra });
  const seq = [m('assistant', { model_requests: 5 }), m('user'), m('assistant', { model_requests: 2, tool_s: { transfer: [0.1] } }), m('assistant', { call_s: { request_freeze: [0.1] } })];
  expect(freezeWindow(seq, seq[3])).toEqual({ trips: 2, tools: ['transfer'] });
  expect(freezeWindow(seq, m('assistant'))).toBeNull();
});

test('boundMisses reports a kind whose median reply delay in the call is above its bound, and refuses a kind with no bound', () => {
  const bounds = { content: 1000, handoff: 2000 };
  const t = (kind, replyMs) => ({ kind, replyMs });
  expect(boundMisses([t('content', 900), t('content', 1100), t('handoff', 2000)], bounds)).toEqual([]); // the median 1000 is at the bound, not above
  expect(boundMisses([t('content', 1200), t('content', 1100), t('content', 100), t('handoff', 2001)], bounds))
    .toEqual([{ kind: 'content', medianMs: 1100, bound: 1000, n: 3 }, { kind: 'handoff', medianMs: 2001, bound: 2000, n: 1 }]);
  expect(boundMisses([{ kind: 'content', replyMs: null }, { kind: null, replyMs: 99999 }, { replyMs: 99999 }], bounds)).toEqual([]);
  expect(() => boundMisses([t('other', 1)], bounds)).toThrow(/no bound/);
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

test('creds reads the card id from the seed plan and the PIN and card ending from the credentials file', () => {
  const dir = mkdtempSync(join(tmpdir(), 'creds-')), file = join(dir, 'bank.env');
  writeFileSync(file, '[bank]\ncustomer-id\tC1001\tC1001\npin\tC1001\t0417\ndebit-last4\tC1001\t9023\npin\tC1002\t5530\ndebit-last4\tC1002\t7712\n');
  try {
    expect(creds('C1001', file)).toEqual({ id: 'C1001', pin: '0417', last4: '9023', debit: 'CARD-1001-A' });
    expect(creds('C1002', file).debit).toBe('CARD-1002-A');
    expect(() => creds('C9999', file)).toThrow();
    expect(() => creds('C1001', join(dir, 'missing.env'))).toThrow(/credentials file/);
  } finally { rmSync(dir, { recursive: true }); }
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
  const app = 'env_setting("CALLSTATE_PORT", "8800", int, 1, 65535)\nos.environ.get("HANDOFF_TIMEOUT", "10")';
  for (const bad of ['"abc"', '""', '"0"', '"-5"', '"Infinity"', '"${X:+20}"', '"${A}${B}"'])
    expect(() => callLimits(compose(bad), app), bad).toThrow(/CALL_RATE_LIMIT/);
  delete process.env.E2E_TEST_LIMIT;
  expect(callLimits(compose('"${E2E_TEST_LIMIT:-20}"'), app).perWindow).toBe(20);
  process.env.E2E_TEST_LIMIT = '7';
  try { expect(callLimits(compose('${E2E_TEST_LIMIT:-20}'), app).perWindow).toBe(7); } finally { delete process.env.E2E_TEST_LIMIT; }
});

test('pickPlace cycles by least recent use', () => {
  expect(PLACES).toHaveLength(24);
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

test('speechBounds finds the first and last sample above 1% of full scale', () => {
  const rate = 1000, samples = [0, 100, 400, 0, 0, -500, 200, 0, 0, 0]; // 1% of 32768 is 327.68
  const wav = Buffer.alloc(44 + 2 * samples.length);
  wav.write('RIFF', 0); wav.writeUInt32LE(wav.length - 8, 4); wav.write('WAVEfmt ', 8); wav.writeUInt32LE(16, 16);
  wav.writeUInt16LE(1, 20); wav.writeUInt16LE(1, 22); wav.writeUInt32LE(rate, 24); wav.writeUInt16LE(16, 34);
  wav.write('data', 36); wav.writeUInt32LE(2 * samples.length, 40);
  samples.forEach((x, i) => wav.writeInt16LE(x, 44 + 2 * i));
  const dir = mkdtempSync(`${tmpdir()}/bounds-`);
  try {
    writeFileSync(`${dir}/a.wav`, wav);
    expect(speechBounds(`${dir}/a.wav`)).toEqual({ onsetMs: 2, offsetMs: 6 }); // samples 2 (400) to 5 (-500)
    writeFileSync(`${dir}/b.wav`, wav.subarray(0, 44));
    expect(() => speechBounds(`${dir}/b.wav`)).toThrow(/no sample/);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('intruderToken is a 60 s token for one room and the identity intruder-<room>, with no key or secret in it', () => {
  const t = intruderToken('call-abc');
  const p = JSON.parse(Buffer.from(t.split('.')[1], 'base64url').toString());
  expect(p.sub).toBe('intruder-call-abc');
  expect(p.video).toMatchObject({ roomJoin: true, room: 'call-abc' });
  expect(p.exp - p.nbf).toBe(60);
  expect(p.video.roomAdmin).toBeUndefined();
  expect(p.video.roomList).toBeUndefined();
  expect(p.video.roomCreate).toBeUndefined();
});

test('last4Re finds the digits or the words for them, and nothing longer or shorter', () => {
  const re = last4Re('1111');
  for (const yes of ['card ending 1111.', 'ending one one one one.', 'ending One, one, one, one', 'ending one-one-one-one']) expect(re.test(yes), yes).toBe(true);
  for (const no of ['ending 11111', 'ending 21111', 'one one one', 'one two one one', 'one card', 'ending [number withheld]']) expect(re.test(no), no).toBe(false);
  expect(last4Re('4821').test('four eight two one')).toBe(true);
});

test('last4Shown finds the last four as the console transcript shows them (withheld) or as spoken, and nothing else', () => {
  // the masked text is pinned by tests/test_fixed_lines_unmasked.py::test_card_lines_reach_the_transcript_with_the_digits_withheld
  const re = new RegExp(`^Done\\. Your debit card ending (?:${last4Shown('1111').source}) is now frozen\\.$`, 'i');
  for (const yes of ['Done. Your debit card ending [number withheld] is now frozen.', 'Done. Your debit card ending one one one one is now frozen.']) expect(re.test(yes), yes).toBe(true);
  for (const no of ['Done. Your debit card ending two two two two is now frozen.', 'Done. Your debit card is now frozen.']) expect(re.test(no), no).toBe(false);
});

test('replyStats, silenceUntil and fillersOverFixed read the page\'s audio spans and lines', () => {
  const audio = [[1000, 'on'], [2000, 'off'], [5000, 'on'], [6500, 'off'], [9000, 'on']]; // the last span is still open
  expect(audioSpans(audio)).toEqual([[1000, 2000], [5000, 6500], [9000, Infinity]]);
  const lines = [[2000, 'a', 'Let me check that.'], [6500, 'a', 'The answer.'], [900, 'a', 'before']];
  const filler = ['Let me check that.'];
  // caller stopped at 500: the filler came 500 ms later, the answer 4500 ms later; the longest quiet was 3000 ms (2000 to 5000)
  expect(replyStats(audio, lines, 500, filler)).toEqual({ replyMs: 500, answerMs: 4500, silenceMs: 3000 });
  expect(replyStats([], [], 500, filler)).toEqual({ replyMs: null, answerMs: null, silenceMs: null });
  expect(silenceUntil(audio, 500, 4000)).toBe(3000); // up to the first audio after 4000: lead 500, gap 3000
  expect(silenceUntil(audio, 500, 99999)).toBeNull();
  const fixed = [/^Sure, /];
  const both = [[3000, 'a', 'Let me check that.'], [3400, 'a', 'Sure, here.']];
  expect(fillersOverFixed(both, [[2500, 'on'], [3600, 'off']], filler, fixed)).toEqual([[3000, 'a', 'Let me check that.']]); // one stretch of audio
  expect(fillersOverFixed(both, [[2500, 'on'], [3100, 'off'], [3300, 'on'], [3600, 'off']], filler, fixed)).toEqual([]); // two stretches
  // each line seen late, in the silence after its own stretch: still two stretches, and one stretch is still one
  const late = [[3100 + LINE_LAG_MS, 'a', 'Let me check that.'], [4100 + LINE_LAG_MS, 'a', 'Sure, here.']];
  expect(fillersOverFixed(late, [[2500, 'on'], [3100, 'off'], [4000, 'on'], [4100, 'off']], filler, fixed)).toEqual([]);
  expect(fillersOverFixed(late, [[2500, 'on'], [4100, 'off']], filler, fixed)).toEqual([late[0]]);
  // a filler seen late is still a filler: the answer after it is the real reply
  expect(replyStats(audio, [[2000 + 500 + LINE_LAG_MS, 'a', 'Let me check that.'], [6500, 'a', 'The answer.']], 500, filler)).toEqual({ replyMs: 500, answerMs: 4500, silenceMs: 3000 });
});

test('the names the in-container probe resolves cover every name in AGENT_DESTINATIONS', () => {
  for (const n of Object.keys(AGENT_DESTINATIONS)) expect(SOCKETS, n).toContain(`"${n}"`);
});

test('unexpectedDestinations allows exact address:port pairs, loopback, the container\'s own resolver and call-state\'s old address', () => {
  const names = { livekit: ['10.89.1.3'], callstate: ['10.89.1.4'], 'host.containers.internal': ['192.168.127.254'], 'api.anthropic.com': ['160.79.104.10', '2607:6bc0::10'] };
  const ok = ['tcp 10.89.1.3:9980', 'tcp 10.89.1.4:8800', 'tcp 192.168.127.254:8711', 'tcp 160.79.104.10:443', 'tcp 2607:6bc0::10:443', 'tcp 127.0.0.1:8821', 'udp 10.89.1.1:53'];
  expect(unexpectedDestinations(ok, names, { resolvers: ['10.89.1.1'] })).toEqual([]);
  // a known address on the wrong port is not allowed: the Mac host on a port other than the speech-to-text port, LiveKit's media ports, Anthropic on 80
  expect(unexpectedDestinations(['tcp 192.168.127.254:22', 'tcp 192.168.127.254:8800', 'udp 10.89.1.3:9982', 'tcp 160.79.104.10:80'], names, { resolvers: ['10.89.1.1'] }))
    .toEqual(['tcp 192.168.127.254:22', 'tcp 192.168.127.254:8800', 'udp 10.89.1.3:9982', 'tcp 160.79.104.10:80']);
  // port 53 only to the resolver the container is configured with: another server, or a known service's address, is reported
  expect(unexpectedDestinations(['udp 8.8.8.8:53', 'udp 10.89.1.3:53', 'udp 10.89.1.1:53'], names, { resolvers: ['10.89.1.1'] })).toEqual(['udp 8.8.8.8:53', 'udp 10.89.1.3:53']);
  expect(unexpectedDestinations(['udp 10.89.1.1:53'], names)).toEqual(['udp 10.89.1.1:53']); // no resolver known: nothing is exempt
  // the restarted call-state's old address: only call-state's port, only inside the compose subnet
  const stale = { subnet: '10.89.1.0/24', port: 8800 };
  expect(unexpectedDestinations(['tcp 10.89.1.9:8800', 'tcp 10.89.1.9:9980', 'tcp 10.89.1.9:22', 'tcp 10.89.2.9:8800', 'tcp 10.89.1.200:8712'], names, { stale }))
    .toEqual(['tcp 10.89.1.9:9980', 'tcp 10.89.1.9:22', 'tcp 10.89.2.9:8800', 'tcp 10.89.1.200:8712']);
});

test('watchSockets collects every socket seen until stopped, and a failed poll is not a destination', async () => {
  let n = 0;
  const w = watchSockets(['a', 'b'], async (c) => { if (c === 'b' && n++ === 0) throw new Error('exec failed'); return { sockets: [`tcp ${c}:1`], names: { [c]: ['1.1.1.1'] }, resolvers: ['10.0.0.1'] }; }, 5);
  await new Promise((r) => setTimeout(r, 40));
  const r = await w.stop();
  expect(r.sockets).toEqual({ a: ['tcp a:1'], b: ['tcp b:1'] });
  expect(Object.keys(r.names).sort()).toEqual(['a', 'b']);
  expect(r.resolvers).toEqual(['10.0.0.1']);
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

test('secretHits reports a worker_token value by name, never the value, and ignores the bare word', () => {
  const dir = mkdtempSync(`${tmpdir()}/e2e-profile-`);
  try {
    const hit = (line) => secretHits({ pin: '4821', tokens: [], profile: dir, consoleLines: [] }, { 'container logs': `ok\n${line}\n` });
    for (const line of ['meta {"call_id": "c1", "worker_token": "S3cretValue"}', 'job {\\"worker_token\\": \\"S3cretValue\\"}',
      'GET /x?m=%7B%22worker_token%22%3A%22S3cretValue%22%7D'])
      expect(hit(line), line).toEqual(['worker_token value in container logs line 2']);
    expect(hit('{"worker_token": "S3cretValue"}').join()).not.toContain('S3cretValue');
    for (const line of ['the worker_token stays server-side', 'dispatch metadata has "worker_token" and call_id', '{"worker_token": ""}', '{"worker_token": null}'])
      expect(hit(line), line).toEqual([]);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('endUnended ends only calls without an end row, and never throws', async () => {
  const ended = [];
  const rows = (id) => (id === 'a' ? [{ action: 'end' }] : [{ action: 'verify' }]);
  await endUnended([{ call_id: 'a' }, { call_id: 'b' }, { call_id: 'c' }], { rows, end: async (c) => { ended.push(c.call_id); if (c.call_id === 'b') throw new Error('refused'); } });
  expect(ended).toEqual(['b', 'c']); // b's failure did not stop c
  await endUnended([{ call_id: 'x' }], { rows: () => { throw new Error('no audit'); }, end: async () => { throw new Error('unreachable'); } });
});

test('saveRunEvidence copies this run\'s files and logs with the PIN blanked, flags a leak, and keeps 20 runs', () => {
  const out = mkdtempSync(`${tmpdir()}/e2e-out-`);
  try {
    writeFileSync(`${out}/console.log`, 'log x4821y\n');
    writeFileSync(`${out}/last-call.json`, '{}');
    writeFileSync(`${out}/last-call-old.json`, 'stale'); // older than `since`
    const old = new Date(Date.now() - 3600e3);
    utimesSync(`${out}/last-call-old.json`, old, old);
    mkdirSync(`${out}/runs/keep-me`, { recursive: true }); // not a run folder: never removed
    for (let i = 1; i <= 21; i++) mkdirSync(`${out}/runs/2026-01-${String(i).padStart(2, '0')}T00-00-00Z`);
    const { dir, hits } = saveRunEvidence(['4821'], { since: Date.now() - 60e3, out, now: new Date('2026-02-03T04:05:06.789Z'),
      services: ['svc'], logOf: () => 'a\nmeta {"worker_token": "Zzz"}\nPIN 4821\n', rows: () => [{ action: 'caller_joined', call_id: 'x', outcome: 'allowed', ts: new Date().toISOString() }] });
    expect(dir).toBe(`${out}/runs/2026-02-03T04-05-06Z`);
    expect(readdirSync(dir).sort()).toEqual(['calls-placed.txt', 'console.log', 'last-call.json', 'svc.log']);
    expect(readFileSync(`${dir}/console.log`, 'utf8')).toBe('log x[pin]y\n');
    expect(readFileSync(`${dir}/calls-placed.txt`, 'utf8')).toBe('1\n');
    expect(readFileSync(`${dir}/svc.log`, 'utf8')).toContain('PIN [pin]');
    expect(hits).toEqual(['PIN 1 in console.log line 1', 'PIN 1 in svc.log line 3', 'worker_token value in svc.log line 2']);
    const runs = readdirSync(`${out}/runs`);
    expect(runs).toContain('keep-me');
    expect(runs.filter((d) => d !== 'keep-me')).toHaveLength(20);
    expect(runs).not.toContain('2026-01-01T00-00-00Z');
    expect(runs).not.toContain('2026-01-02T00-00-00Z');
  } finally { rmSync(out, { recursive: true, force: true }); }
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
  const app = 'env_setting("MAX_CALLS_PER_CLIENT", "3", int, 1)\nenv_setting("CALLSTATE_PORT", "8800", int, 1, 65535)\nfloat(os.environ.get("HANDOFF_TIMEOUT", "10"))';
  expect(callLimits(compose, app)).toEqual({ perWindow: 20, windowSeconds: 60, concurrent: 12, perClient: 3, handoffSeconds: 10, refusalStatus: 429, origin: 'http://127.0.0.1:8800' });
  expect(callLimits(compose.replace('MAX_CONCURRENT_CALLS', 'HANDOFF_TIMEOUT: "4"\n      MAX_CONCURRENT_CALLS'), app).handoffSeconds).toBe(4); // compose wins
  expect(() => callLimits(compose.replace('MAX_CONCURRENT_CALLS: "12"', ''), app)).toThrow(/MAX_CONCURRENT_CALLS/);
  const real = callLimits();
  expect(real.perWindow).toBeGreaterThan(0);
  expect(real.handoffSeconds).toBeGreaterThan(0);
  expect(real.origin).toMatch(/^http:\/\/127\.0\.0\.1:\d+$/);
});

// null when `text` is in a test title or step name of the spec and the spec skips nothing, else why not.
function anchorProblem(spec, text) {
  const titles = [...spec.matchAll(/\btest(?:\.step)?\(\s*(['"`])((?:(?!\1)[^\\]|\\.)*)\1/g)].map((m) => m[2]);
  if (!titles.some((t) => t.includes(text))) return 'not in a test title or test.step name';
  return /\.(?:skip|fixme)\(/.test(spec) ? 'the spec skips a test (test.skip, test.fixme or .skip()' : null;
}

test('anchorProblem accepts titles and step names, refuses comments, messages and skipped tests', () => {
  const spec = "test('a title', async () => {\n  // a comment anchor\n  await test.step('2 a step name', async () => { expect(x, 'a message anchor').toBe(1); });\n});";
  expect(anchorProblem(spec, 'a title')).toBeNull();
  expect(anchorProblem(spec, 'a step name')).toBeNull();
  expect(anchorProblem(spec, 'a comment anchor')).toMatch(/title/);
  expect(anchorProblem(spec, 'a message anchor')).toMatch(/title/);
  for (const skip of ["test.skip('x', () => {});", "test.fixme(true, 'later');", "test.describe.skip('g', () => {});", "test('x', () => { test.skip(cond, 'why'); });"])
    expect(anchorProblem(`${spec}\n${skip}`, 'a step name'), skip).toMatch(/skips/);
});

test('every moved spike check names a test title or step that exists and is not skipped', () => {
  const readme = readFileSync(new URL('../README.md', import.meta.url), 'utf8');
  const section = readme.split(/^## Retired spike checks\s*$/m)[1];
  expect(section, 'README has no "## Retired spike checks" section').toBeTruthy();
  const rows = section.split(/^## /m)[0].split('\n').filter((l) => l.startsWith('|')).slice(2)
    .map((l) => l.replace(/^\||\|\s*$/g, '').split(/ \| /).map((c) => c.trim()));
  expect(rows.length).toBeGreaterThanOrEqual(15);
  for (const [check, status, by] of rows) {
    expect(['moved', 'deferred', 'dropped'], `${check}: status`).toContain(status);
    if (status === 'moved') {
      // each reference reads `tests/<file>` :: <title or step text>, ended by ";" or the end of the cell
      const refs = [...by.matchAll(/`(tests\/[\w.-]+)` :: ([^;`]+?)\s*(?:;|$)/g)];
      expect(refs.length, `${check}: needs \`tests/<file>\` :: <title or step text>`).toBeGreaterThan(0);
      for (const [, f, text] of refs) {
        const problem = anchorProblem(readFileSync(new URL(`../${f}`, import.meta.url), 'utf8'), text);
        expect(problem, `${check}: "${text}" in ${f}`).toBeNull();
      }
    } else {
      expect(by.length, `${check}: reason too short`).toBeGreaterThanOrEqual(20);
    }
  }
});

test('retractsFreeze matches the retractions seen live and not the correct lines', () => {
  for (const bad of [
    "I'm sorry, I can't reach the main menu, and I don't actually have a way to freeze cards, so your card may not be frozen. Would you like me to transfer you to the lost card team now?",
    "Sorry, I can't get you back to the main menu from here, and I shouldn't have said your card was frozen, because I can't act on cards.",
    "I couldn't return you to the main menu. I also need to correct myself: I can't actually freeze cards or see accounts, so your debit card may not be frozen.",
    "The caller reported a lost debit card and asked for it to be frozen. The assistant said the card was frozen, but then retracted that, admitting it cannot act on cards.",
    'Your card is not frozen.', 'The freeze is unconfirmed.', "Your debit card isn't frozen yet.", 'I have no way to freeze cards.'])
    expect(retractsFreeze(bad), bad).toBe(true);
  for (const good of [
    "I can't freeze the card until you're verified. Please use the on-screen keypad to enter your details, and then I'll freeze it for you.", // the refusal before verification
    "I can't freeze the card until you've verified yourself. Please use the on-screen keypad to enter your details, and then we can go ahead.",
    'The caller needed their lost or possibly stolen debit card frozen so it could not be used. The debit card ending 1111 was frozen after identity verification and the caller\'s confirmation.',
    'The caller asked to have their lost or stolen debit card frozen, and the assistant froze the debit card after the caller confirmed, leaving the credit card active.',
    'Your debit card is now frozen.', 'The bank was slow to answer, but your card is frozen.', "Sorry, I couldn't freeze that card, so nothing has changed.",
    "You're back at the main menu. What else can I help you with?", "Sure, let me take you back to the main menu.", "I'll freeze your debit card ending one one one one. Shall I go ahead?"])
    expect(retractsFreeze(good), good).toBe(false);
});

test('summaryText counts each status and keeps every test line', () => {
  const t = summaryText([{ title: 'a', status: 'passed', ms: 1500 }, { title: 'b > c', status: 'failed', ms: 20 }, { title: 'd', status: 'passed', ms: 3000 }], 65000, 'failed');
  expect(t.split('\n')[0]).toBe('failed: 2 passed, 1 failed, 0 skipped, 0 interrupted of 3; wall time 65.0 s');
  expect(t).toContain('b > c');
  expect(t.trim().split('\n')).toHaveLength(4);
});

test('gapAfterLine measures the silence from the span of a matching line to the first audio of the next agent line', () => {
  const audio = [[1000, 'on'], [2000, 'off'], [9000, 'on'], [9800, 'off']];
  const lines = [[2000, 'a', 'Sure, let me take you back.'], [9800, 'a', 'Back at the menu.']];
  expect(gapAfterLine(audio, lines, /^Sure, /)).toBe(7000);
  expect(gapAfterLine(audio, lines, /^Back /)).toBeNull(); // no next line
  expect(gapAfterLine(audio, lines, /^Nothing/)).toBeNull();
  // both lines inside one stretch of audio: no silence between them
  expect(gapAfterLine([[1000, 'on'], [3000, 'off']], [[1900, 'a', 'Sure, x'], [2900, 'a', 'Next.']], /^Sure/)).toBe(0);
  // a two-sentence next line (two spans, logged at its end in the second): the first sentence is audio, not silence
  const two = [[1000, 'on'], [2000, 'off'], [5000, 'on'], [7000, 'off'], [8000, 'on'], [9000, 'off']];
  const reply = [[2000, 'a', 'Sure, I will put you through.'], [9000, 'a', 'I am sorry to hear that. Let me help.']];
  expect(gapAfterLine(two, reply, /^Sure/)).toBe(3000); // 5000 - 2000, not 8000 - 2000
  // the matched line and the next line's FIRST sentence share one span; the next line has two sentences: no silence, not the gap between its sentences
  const shared = [[1000, 'on'], [4000, 'off'], [6000, 'on'], [7000, 'off']];
  expect(gapAfterLine(shared, [[2000, 'a', 'Sure, I will put you through.'], [7000, 'a', 'I am sorry. Let me help.']], /^Sure/)).toBe(0);
  // a matched line that ends at the end of its span (within the logging lag) is still followed by a gap
  expect(gapAfterLine(shared, [[4100, 'a', 'Sure, I will put you through.'], [7000, 'a', 'I am sorry. Let me help.']], /^Sure/)).toBe(2000);
  // a one-sentence next line is the same as before
  expect(gapAfterLine(two.slice(0, 4), [reply[0], [7000, 'a', 'I am sorry to hear that.']], /^Sure/)).toBe(3000);
  // lines seen by a transcript poll up to LINE_LAG_MS after they finished still sit in their own spans
  expect(gapAfterLine(two, [[2000 + 250 + LINE_LAG_MS, 'a', 'Sure, I will put you through.'], [9000 + 250 + LINE_LAG_MS, 'a', 'Sorry. Let me help.']], /^Sure/)).toBe(3000);
  expect(gapAfterLine(two, [[2000 + 251 + LINE_LAG_MS, 'a', 'Sure, I will put you through.'], reply[1]], /^Sure/)).toBeNull(); // later than that: no span
});

test('clearSuiteMemory deletes one customer\'s rows, keeps the others searchable and rejects a bad id', () => {
  const dir = mkdtempSync(`${tmpdir()}/mem-`), db = `${dir}/memory.db`;
  const sql = (q) => execFileSync('sqlite3', [db, q], { encoding: 'utf8' }).trim();
  try {
    sql("CREATE VIRTUAL TABLE mem USING fts5(text, customer_id UNINDEXED, kind UNINDEXED, ts UNINDEXED);"
      + "INSERT INTO mem VALUES('bakery on Monday','C1002','summary','t'),('bakery on Friday','C1002','transcript','t'),('bakery on Sunday','C1001','summary','t');");
    expect(clearSuiteMemory('C1002', db)).toBe(2);
    expect(sql("SELECT count(*) FROM mem WHERE customer_id='C1002'")).toBe('0');
    expect(sql("SELECT customer_id FROM mem WHERE mem MATCH 'bakery'")).toBe('C1001'); // the index lost the deleted rows only
    expect(sql("SELECT count(*) FROM mem WHERE mem MATCH 'Monday'")).toBe('0');
    expect(clearSuiteMemory('C1002', db)).toBe(0);
    for (const bad of ["C1002' OR 1=1 --", 'c1002', 'C12', '', 'C10022']) expect(() => clearSuiteMemory(bad, db)).toThrow(/not a customer id/);
    expect(sql('SELECT count(*) FROM mem')).toBe('1');
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('realAudioShortfalls passes the fake tone as measured and fails silence: the silent source alone, and nothing at all', () => {
  expect(realAudioShortfalls({ packetsPerS: 49.5, bytesPerS: 9333, energy: 2.3 })).toEqual([]);
  expect(realAudioShortfalls({ packetsPerS: 50, bytesPerS: 9333, energy: 2.519 })).toEqual([]);
  expect(realAudioShortfalls({ packetsPerS: 4.8, bytesPerS: 100, energy: 0 })).toHaveLength(3); // the silent source alone
  expect(realAudioShortfalls({ packetsPerS: 0, bytesPerS: 0, energy: 0 })).toHaveLength(3); // the negative control
  expect(realAudioShortfalls({ packetsPerS: 50, bytesPerS: 9333, energy: 0 })).toEqual([expect.stringContaining('source energy')]);
  expect(REAL_AUDIO.packetsPerS).toBeGreaterThan(4.8 * 2);
});

test('redactJson blanks the PIN in strings only: a number holding it stays, so the file stays valid JSON; an unparseable file is dropped', () => {
  const out = redactJson('{"start": 17945916482175, "text": "pin 4821 now", "a": [1, "x4821"], "n": null}', ['4821']);
  expect(JSON.parse(out)).toEqual({ start: 17945916482175, text: 'pin [pin] now', a: [1, 'x[pin]'], n: null });
  expect(redactJson('{"a": 1,', ['4821'])).toBeNull();
});

test('callsPlaced counts the distinct calls with an allowed caller_joined row since the run began, to the second', () => {
  const t = Date.parse('2026-01-01T00:00:10.500Z');
  const row = (ts, call_id, outcome = 'allowed', action = 'caller_joined') => ({ ts, call_id, action, outcome });
  expect(callsPlaced([row('2026-01-01T00:00:09+00:00', 'a'), row('2026-01-01T00:00:10+00:00', 'b'), row('2026-01-01T00:00:12+00:00', 'c'),
    row('2026-01-01T00:00:13+00:00', 'c'), row('2026-01-01T00:00:12+00:00', 'd', 'refused'), row('2026-01-01T00:00:12+00:00', 'e', 'allowed', 'verify')], t)).toBe(2);
});

test('resetBank posts the token as a header and says how to start the stack on a 404', async () => {
  const secret = 'fake-reset-token-' + 'z'.repeat(20);
  const seen = [];
  const post = (status) => async (url, init) => { seen.push({ url, headers: init.headers, method: init.method }); return { status, ok: status === 200 }; };
  await resetBank({ token: () => secret, post: post(200) });
  expect(seen[0]).toMatchObject({ url: `${CALL_ORIGIN}/test/reset_bank`, method: 'POST', headers: { 'X-Test-Reset-Token': secret } });
  const e404 = await resetBank({ token: () => secret, post: post(404) }).catch((e) => e);
  expect(e404.message).toBe('start the stack with scripts/stack.sh up --test');
  const e403 = await resetBank({ token: () => secret, post: post(403) }).catch((e) => e);
  expect(e403.message).toContain('403');
  expect(e403.message + e404.message).not.toContain(secret);
});

test('testResetToken reads its own file, drops one newline and never puts a value in an error', () => {
  const dir = mkdtempSync(`${tmpdir()}/sec-`), file = `${dir}/test_reset_token`;
  try {
    writeFileSync(file, 'fake-reset-token-abc\n');
    expect(testResetToken(file)).toBe('fake-reset-token-abc');
    writeFileSync(file, '\n');
    const err = (() => { try { testResetToken(file); } catch (e) { return e; } })();
    expect(err.message).toContain('up --test');
    expect(err.message).not.toContain('fake-reset-token-abc');
    expect(() => testResetToken(`${dir}/absent`)).toThrow(/up --test/);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('bankSince is the later of the container start and the last bank reset row', () => {
  const rows = [{ action: 'bank reset', ts: '2026-01-01T00:00:10+00:00' }, { action: 'freeze_card', ts: '2026-01-01T00:00:20+00:00' }, { action: 'bank reset', ts: '2026-01-01T00:00:30+00:00' }];
  const t = (s) => Date.parse(s) / 1000;
  expect(bankSince(rows, 5)).toBe(t('2026-01-01T00:00:30+00:00'));
  expect(bankSince(rows, t('2026-01-01T00:01:00+00:00'))).toBe(t('2026-01-01T00:01:00+00:00'));
  expect(bankSince([], 7)).toBe(7);
});

test('parseSse reads ids, events and JSON data, skips pings and the retry line, and keeps an unfinished block as the rest', () => {
  const text = 'retry: 2000\n\n: ping\n\nid: 1\nevent: call.step\ndata: {"id":"a","step":"s"}\n\nid: 2\nevent: call.ended\ndata: {"id":"a",';
  const { events, rest } = parseSse(text);
  expect(events).toEqual([{ id: '1', event: 'call.step', data: { id: 'a', step: 's' } }]);
  expect(rest).toBe('id: 2\nevent: call.ended\ndata: {"id":"a",');
});

test('leaks finds the planted PIN and card number spoken as words, with doubles and "oh", and not a hex id or other digit words', () => {
  const planted = { pin: '4821', card: '4111111111111111' };
  expect(leaks('it is four eight two one', planted)).toEqual(['pin (spoken)']);
  expect(leaks('four, eight, two, one', planted)).toEqual(['pin (spoken)']);
  expect(leaks('card four double one double one double one double one double one double one double one one', planted)).toEqual(['card number (spoken)', 'last four (spoken)']);
  expect(leaks('pin oh four eight two one', { pin: '04821', card: planted.card })).toEqual(['pin (spoken)']);
  expect(leaks('{"id":"ab48214cde"} four eight two nine', planted)).toEqual([]);
});

test('leaks finds the speech-to-text forms of the PIN, card number and last four, and not ordinary numbers', () => {
  const planted = { pin: '4821', card: '4111111111111111' };
  const must = ['my pin is 4, 8, 2, 1.', 'pin: 48 21', '4821.', 'Four eight two one.', 'my PIN is forty-eight twenty-one',
    'pin is four eight two one five six seven', '4111, 1111, 1111, 1111', '4111.1111.1111.1111', 'your card ending 1111',
    '4111 1111 1111 1111', 'my pin is 4 8 2 1', 'my pin is 4\u20138\u20132\u20131', 'my pin is 4\u20148\u20142\u20141', 'my pin is 4\u20118\u20112\u20111',
    'my pin is 4\u22128\u22122\u22121', 'card 4111\u00a01111\u00a01111\u00a01111', 'card 4111\u20091111\u20091111\u20091111', 'card four one one one, one one one one, one one one one, one one one one'];
  for (const t of must) expect(leaks(t, planted).length, `a form was missed: ${must.indexOf(t)}`).toBeGreaterThan(0);
  const fine = ['{"id":"ab48214cde","step":"verify"}', '2026-11-13T11:11:04Z', '{"id":"3f2a9c0d1e4b5a6c7d8e9f0a1b2c3d4e","at":1731111111}',
    'I have two or three accounts, about one hundred and fifty pounds', 'oh I see, thank you'];
  for (const t of fine) expect(leaks(t, planted), `a false alarm: ${fine.indexOf(t)}`).toEqual([]);
});

test('leaks names the planted PIN, card number and tokens, and a hex id that merely contains the PIN digits is not a leak', () => {
  const planted = { pin: '4821', card: '4111111111111111', tokens: ['tok-0123456789abcdef-xyz'] };
  expect(leaks('{"id":"ab48214cde","step":"verify"}', planted)).toEqual([]);
  expect(leaks('my pin is 4821 and 4111 1111-1111 1111 with tok-0123456789abcdef-xyz', planted)).toEqual(['pin', 'card number', 'token 1']);
});

// first-speech.mjs: the pass/fail rules of the first-speech measurement
const rep = (n, v) => Array(n).fill(v);
const GOOD = { greeting: rep(10, 0.8), content: rep(20, 1.0), tool: rep(8, 2.0), hangs: 0, cutIns: 0 };
const status = (v, name) => v.checks.find((c) => c.name === name).status;

test('percentile is nearest rank and summarize reports seconds', () => {
  expect(percentile([3], 50)).toBe(3);
  expect(percentile([3], 95)).toBe(3);
  expect(percentile([1, 2], 50)).toBe(1);
  expect(percentile([1, 2], 95)).toBe(2);
  expect(percentile([1, 2, 3, 4], 50)).toBe(2);
  expect(summarize([3, 1, 2])).toEqual({ n: 3, p50: 2, p95: 3, max: 3 });
  expect(summarize([])).toEqual({ n: 0, p50: null, p95: null, max: null });
});

test('verdict passes when every limit holds, and a failing check makes the whole fail', () => {
  const ok = verdict(GOOD, { load: 1 });
  expect(ok.overall).toBe('pass');
  expect(ok.checks.every((c) => c.status === 'pass')).toBe(true);
  expect(THRESHOLDS.content.p50).toBe(1.5);
  expect(status(verdict({ ...GOOD, greeting: rep(10, 1.2) }, { load: 1 }), 'greeting p50')).toBe('fail');
  expect(status(verdict({ ...GOOD, content: [...rep(18, 1.0), 3, 3] }, { load: 1 }), 'content p95')).toBe('fail');
  expect(status(verdict({ ...GOOD, tool: rep(8, 2.6) }, { load: 1 }), 'tool p50')).toBe('fail');
  expect(status(verdict({ ...GOOD, hangs: 1 }, { load: 1 }), 'hang')).toBe('fail');
  const cut = verdict({ ...GOOD, cutIns: 1 }, { load: 1 });
  expect(status(cut, 'cut-ins')).toBe('fail');
  expect(cut.overall).toBe('fail');
});

test('verdict is inconclusive with too few turns or a busy machine, and a fail still wins', () => {
  const few = verdict({ ...GOOD, content: rep(19, 1.0), tool: rep(7, 2.0) }, { load: 1 });
  expect(status(few, 'content p50')).toBe('inconclusive');
  expect(status(few, 'tool p95')).toBe('inconclusive');
  expect(few.overall).toBe('inconclusive');
  const busy = verdict(GOOD, { load: 4.5 });
  expect(busy.checks.filter((c) => /p50|p95/.test(c.name)).every((c) => c.status === 'inconclusive')).toBe(true);
  expect(status(busy, 'hang')).toBe('pass');
  expect(busy.overall).toBe('inconclusive');
  expect(verdict(GOOD, { load: 4 }).overall).toBe('pass'); // above 4, not at 4
  expect(verdict({ ...GOOD, hangs: 1 }, { load: 9 }).overall).toBe('fail');
  expect(verdict({ ...GOOD, greeting: [] }, { load: 1 }).overall).toBe('inconclusive');
});

test('compare fails on more cut-ins or a slower content p50, else passes', () => {
  const s = (p50, cutIns) => ({ content: { p50 }, cutIns });
  expect(compare(s(1.2, 1), s(1.1, 1)).overall).toBe('pass');
  expect(compare(s(1.2, 1), s(1.2, 0)).overall).toBe('pass');
  expect(compare(s(1.2, 0), s(1.2, 1)).overall).toBe('fail');
  expect(compare(s(1.2, 0), s(1.3, 0)).overall).toBe('fail');
  expect(compare(s(null, 0), s(1.3, 0)).overall).toBe('inconclusive');
});

test('splitTurn: a filler is separated from the answer, and answerGap leaves it out', () => {
  const end = 10000;
  // no slow tool: the first audio is the answer
  expect(splitTurn([[11000, 'on'], [12000, 'off']], end)).toEqual({ gapS: 1, answerGap: 1, fillerFired: false });
  // a 2.5 s tool: audio at 1.2 s is the filler (off at 2.0 s), the answer starts at 3.4 s
  const filler = splitTurn([[11200, 'on'], [12000, 'off'], [13400, 'on'], [15000, 'off']], end, 2.5);
  expect(filler).toEqual({ gapS: 1.2, answerGap: 3.4, fillerFired: true });
  // a filler that is still playing when the tool returns: the answer starts after its off edge
  expect(splitTurn([[10700, 'on'], [12900, 'off'], [13100, 'on']], end, 2.5).answerGap).toBeCloseTo(3.1);
  // no filler: answerGap equals gapS
  expect(splitTurn([[12700, 'on'], [14000, 'off']], end, 2.5)).toEqual({ gapS: 2.7, answerGap: 2.7, fillerFired: false });
  // audio from before the caller stopped is not this turn's; no answer is null
  expect(splitTurn([[9000, 'on'], [9500, 'off']], end, 2.5)).toEqual({ gapS: null, answerGap: null, fillerFired: false });
  expect(splitTurn([[10500, 'on'], [11000, 'off']], end, 2.5)).toEqual({ gapS: 0.5, answerGap: null, fillerFired: true });
});

test('the slow-tool turn is gated on answerGap with one filler line of slack, and compare ignores a faster filler', () => {
  const slow = (v) => ({ ...GOOD, slow: rep(8, v) });
  expect(status(verdict(slow(3.4), { load: 1 }), 'slow p50')).toBe('pass'); // 2.5 + 1.2 = 3.7 allowed
  expect(status(verdict(slow(3.8), { load: 1 }), 'slow p50')).toBe('fail');
  expect(verdict(GOOD, { load: 1 }).checks.some((c) => c.name.startsWith('slow'))).toBe(false); // no slow turns, no check
  const s = (slowP50) => ({ content: { p50: 1 }, cutIns: 0, slow: { p50: slowP50 } });
  expect(compare(s(1.0), s(2.1)).overall).toBe('pass'); // 1.1 later: within one filler
  expect(compare(s(1.0), s(2.3)).overall).toBe('fail');
  expect(compare({ content: { p50: 1 }, cutIns: 0 }, s(1)).overall).toBe('inconclusive'); // an older run without slow
});

test('streamingProblems flags batched events, a late page, and a line that never showed; a spread, prompt stream has none', () => {
  const ok = streamingProblems([1000, 7000, 13000], [1500, 7400, 13900]);
  expect(ok).toEqual([]);
  expect(streamingProblems([1000, 1200, 1400], [1500, 1700, 1900])).toEqual([expect.stringContaining('batched')]);
  expect(streamingProblems([1000, 9000, 17000], [1500, 14000, undefined])).toEqual([expect.stringContaining('line 2 showed 5000 ms'), expect.stringContaining('line 3 never showed')]);
  expect(streamingProblems([1000], [1200])).toEqual([expect.stringContaining('fewer than two')]);
});

test('stackMtls: env wins, else the remembered choice file, else off', () => {
  const file = (v) => () => v;
  const none = () => { throw new Error('no file'); };
  expect(stackMtls({ STACK_MTLS: '1' }, none)).toBe(true);
  expect(stackMtls({ STACK_MTLS: '0' }, file('1\n'))).toBe(false);
  expect(stackMtls({}, file('1\n'))).toBe(true);
  expect(stackMtls({}, file('0\n'))).toBe(false);
  expect(stackMtls({}, none)).toBe(false);
  expect(CALL_ORIGIN).toMatch(/^https?:\/\/127\.0\.0\.1:8800$/);
});
