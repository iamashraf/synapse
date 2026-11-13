// Checks of the suite's own helpers. They need no stack: run alone with `npx playwright test tests/lib.spec.mjs`.
import { test, expect } from '@playwright/test';
import { spawn } from 'node:child_process';
import { createServer } from 'node:net';
import { saysDebitFrozen, trimWav } from '../lib/caller.mjs';
import { hasPin, lsof, redact } from '../lib/stack.mjs';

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

test('hasPin finds the PIN alone or next to letters, but not inside longer numbers or long hex hashes', () => {
  for (const yes of ['pin 9876', 'pin9876', 'x9876y', '"9876"', 'PIN=9876;', 'ab9876', 'pinXY9876ZZ'])
    expect(hasPin(yes, '9876'), yes).toBe(true);
  for (const no of ['198765', '19876', '98761', '--hash=sha256:661c298b9876edebead0c91edd2b0037', 'deadbeef9876cafe0000'])
    expect(hasPin(no, '9876'), no).toBe(false);
});
