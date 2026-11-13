// The caller side of a spoken test call: a muted Chromium on the call page's test hook (?test=1), whose microphone
// is a WebAudio track that plays the wav files given to say(). Nothing reaches a speaker; the real microphone is never opened.
import { chromium } from '@playwright/test';
import { execFileSync } from 'node:child_process';
import { mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { resolve } from 'node:path';

export const ROOT = resolve(import.meta.dirname, '../..');
export const OUT = `${ROOT}/results/e2e`;
const PAGE = 'http://127.0.0.1:8800/?test=1';

// keep every peer connection so a test can read its live ICE configuration
const WATCH = `{ const P = window.RTCPeerConnection; window.__pcs = [];
  window.RTCPeerConnection = class extends P { constructor(...a) { super(...a); window.__pcs.push(this); } }; }`;

const ARGS = [
  '--mute-audio', '--disable-audio-output', // silent, always
  // the page's test track is the mic; fake devices make sure a real one is never opened
  '--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream',
  '--autoplay-policy=no-user-gesture-required',
  // no mDNS candidates (they would add an mDNS listener), and loopback candidates allowed. Chromium still binds one
  // WebRTC UDP socket per interface: observed on 127.0.0.1, [::1], the LAN IPv4 and the global IPv6 address
  // (see chrome-sockets.txt). ICE servers are empty and media flows over loopback only.
  '--disable-features=WebRtcHideLocalIpsWithMdns', '--allow-loopback-in-peer-connection',
  '--disable-background-networking', '--disable-component-update', '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1',
  '--disable-background-timer-throttling', '--disable-renderer-backgrounding', '--disable-backgrounding-occluded-windows',
];

export function descendants(pid) {
  const kids = {};
  for (const l of execFileSync('ps', ['-axo', 'pid=,ppid='], { encoding: 'utf8', timeout: 10000 }).trim().split('\n')) {
    const [p, pp] = l.trim().split(/\s+/).map(Number);
    (kids[pp] ??= []).push(p);
  }
  const out = [pid];
  for (let i = 0; i < out.length; i++) out.push(...(kids[out[i]] ?? []));
  return out;
}

// Opens the call page in a fresh muted Chromium, clicks Call and waits until the room is connected.
// Returns { context, page, call, consoleLines, pid, profile }; close with context.close(), then delete the profile.
export async function openCall() {
  const profile = `${OUT}/profile`;
  rmSync(profile, { recursive: true, force: true });
  mkdirSync(profile, { recursive: true });
  const context = await chromium.launchPersistentContext(profile, { channel: 'chromium', headless: true, args: ARGS });
  try {
    const main = execFileSync('ps', ['-axww', '-o', 'pid=,command='], { encoding: 'utf8', timeout: 10000 }).split('\n')
      .find((l) => l.includes(`--user-data-dir=${profile}`) && !l.includes('--type='));
    if (!main?.includes('--mute-audio')) throw new Error('Chromium is not muted');
    const pid = Number(main.trim().split(/\s+/)[0]);
    await context.addInitScript(WATCH);
    const page = context.pages()[0] ?? await context.newPage();
    const consoleLines = [];
    page.on('console', (m) => consoleLines.push(`${m.type()} ${m.text()}`));
    page.on('pageerror', (e) => consoleLines.push(`pageerror ${e.message}`));
    await page.goto(PAGE);
    const [res] = await Promise.all([
      page.waitForResponse((r) => r.url().endsWith('/calls') && r.request().method() === 'POST'),
      page.click('#call'),
    ]);
    const call = await res.json();
    await page.waitForFunction(() => window.__synapse.error || typeof window.__say === 'function', null, { timeout: 30000 });
    const err = await page.evaluate(() => window.__synapse.error);
    if (err) throw new Error(`page error: ${err}`);
    return { context, page, call, consoleLines, pid, profile };
  } catch (e) {
    await context.close();
    throw e;
  }
}

// window.__synapse: { transport, quic, agents, states: [t, id, state], seen: [t, agents], lines: [t, who, text], ended, error }
export const state = (page) => page.evaluate(() => window.__synapse);

// Plays a wav into the call as the caller's voice. Returns page-clock times { start, end } of the audio.
export async function say(page, wavPath) {
  const [start, end] = await page.evaluate((b) => window.__say(b), readFileSync(wavPath).toString('base64'));
  return { start, end };
}

// Waits until an agent not in notBy spoke after afterMs, every present agent is listening again, and it has been quiet 1.5 s.
export async function waitQuiet(page, afterMs, notBy = [], timeout = 90000) {
  await page.waitForFunction(([since, notBy]) => {
    const s = window.__synapse;
    if (s.error) return true;
    const latest = {};
    for (const [, id, st] of s.states) latest[id] = st;
    return s.states.some(([t, id, st]) => t > since && st === 'speaking' && !notBy.includes(id)) && s.agents.length > 0
      && s.agents.every((id) => latest[id] === 'listening') && Date.now() - s.states.at(-1)[0] > 1500;
  }, [afterMs, notBy], { timeout, polling: 250 });
  const err = await page.evaluate(() => window.__synapse.error);
  if (err) throw new Error(`page error: ${err}`);
}

export const agentText = (s, since, who = null) =>
  s.lines.filter(([t, w]) => t > since && w !== 'caller' && (!who || w === who)).map(([, , x]) => x).join(' ');
// the page logs each caller line twice (interim and final), so drop repeats
export const callerText = (s, since) => [...new Set(s.lines.filter(([t, w]) => t > since && w === 'caller').map(([, , x]) => x))].join(' ');

// Asks the stack's text-to-speech (inside its container, so no port is published) for the caller's line as a wav.
// A different voice from the agents' af_heart. Returns the wav path under results/e2e/wav/.
export function synth(text) {
  const code = 'import json,sys,urllib.request as u\n'
    + 'b=json.dumps({"model":"kokoro","input":sys.argv[1],"voice":"am_michael","response_format":"wav"}).encode()\n'
    + 'r=u.urlopen(u.Request("http://127.0.0.1:8712/v1/audio/speech",b,{"content-type":"application/json"}),timeout=60)\n'
    + 'sys.stdout.buffer.write(r.read())';
  const wav = execFileSync('podman', ['exec', 'synapse-tts-1', 'python', '-c', code, text], { timeout: 90000, maxBuffer: 64 << 20 });
  if (wav.subarray(0, 4).toString() !== 'RIFF') throw new Error(`text-to-speech returned no wav for "${text}"`);
  mkdirSync(`${OUT}/wav`, { recursive: true });
  const path = `${OUT}/wav/${text.replace(/\W+/g, '-').replace(/^-|-$/g, '').toLowerCase()}.wav`;
  const { buf, trimmedMs } = trimWav(wav);
  console.log(`synth: trimmed ${trimmedMs} ms of trailing silence from "${text}"`);
  writeFileSync(path, buf);
  return path;
}

// Cuts trailing silence (|sample| < 300, about -40 dBFS) from a 16-bit mono PCM wav, keeping 30 ms, so the caller's
// "stopped speaking" time is the end of the words. Returns { buf, trimmedMs }.
export function trimWav(wav) {
  let off = 12;
  while (off + 8 <= wav.length && wav.toString('latin1', off, off + 4) !== 'data') off += 8 + wav.readUInt32LE(off + 4);
  if (off + 8 > wav.length || wav.readUInt16LE(22) !== 1 || wav.readUInt16LE(34) !== 16) throw new Error('not a 16-bit mono PCM wav');
  const rate = wav.readUInt32LE(24), start = off + 8, n = Math.min(wav.readUInt32LE(off + 4), wav.length - start) >> 1;
  let last = n - 1;
  while (last >= 0 && Math.abs(wav.readInt16LE(start + 2 * last)) < 300) last--;
  const keep = Math.min(n, last + 1 + Math.round(rate * 0.03));
  const buf = Buffer.from(wav.subarray(0, start + 2 * keep));
  buf.writeUInt32LE(buf.length - 8, 4);
  buf.writeUInt32LE(2 * keep, off + 4);
  return { buf, trimmedMs: Math.round(((n - keep) * 1000) / rate) };
}

// One sentence states that the debit card is (or was already) frozen: no question, negation, future or condition,
// and no other card named between "debit card" and "frozen".
export function saysDebitFrozen(text) {
  return text.split(/(?<=[.!?])\s+|\n+/).some((x) => !x.includes('?')
    && !/\b(?:not|no longer|never|will|would|going to|once|if|when|can|could|should|shall|until|unfr\w*)\b|n't|n’t/i.test(x)
    && /\bdebit card\b(?:(?!credit)[^.!;])*?(?:\bis\b|\bwas\b|\bhas been\b|\bremains\b|:)\W*(?:already\s+|still\s+)?frozen\b/i.test(x));
}
