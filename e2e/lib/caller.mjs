// The caller side of a spoken test call: a muted Chromium on the call page's test hook (?test=1), whose microphone
// is a WebAudio track that plays the wav files given to say(). Nothing reaches a speaker; the real microphone is never opened.
import { chromium, request } from '@playwright/test';
import { execFileSync } from 'node:child_process';
import { mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { setTimeout as sleep } from 'node:timers/promises';
import { CONSOLE, signIn } from '../demo/lib.mjs';
import { getJson } from '../demo/sv-lib.mjs';

export const ROOT = resolve(import.meta.dirname, '../..');
export const OUT = `${ROOT}/results/e2e`;
const MTLS = process.env.STACK_MTLS === '1'; // as scripts/stack.sh: the call page is then https, signed by the local CA
const REAL_PAGE = `http${MTLS ? 's' : ''}://127.0.0.1:8800/`;
const PAGE = `${REAL_PAGE}?test=1`;

const WATCH = `{ const P = window.RTCPeerConnection; window.__pcs = [];
  window.RTCPeerConnection = class extends P { constructor(...a) { super(...a); window.__pcs.push(this); } }; }`;

const ARGS = [
  '--mute-audio', '--disable-audio-output',
  // the page's test track is the mic; fake devices make sure a real one is never opened
  '--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream',
  '--autoplay-policy=no-user-gesture-required',
  // no mDNS candidates (they would add an mDNS listener); loopback candidates allowed, ICE servers empty.
  '--disable-features=WebRtcHideLocalIpsWithMdns', '--allow-loopback-in-peer-connection',
  '--disable-background-networking', '--disable-component-update', '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1, EXCLUDE call.localhost', // call.localhost: LiveKit's name under mTLS, loopback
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
// Default: the test page (?test=1) whose microphone plays say()'s wav files. { real: true, init } opens the page without
// ?test=1, with the init script run first (it may replace getUserMedia), and returns once the call is connected.
// Returns { context, page, call, consoleLines, pid, profile }; close with context.close(), then delete the profile.
export async function openCall({ real = false, init = null } = {}) {
  const profile = `${OUT}/profile`;
  rmSync(profile, { recursive: true, force: true });
  mkdirSync(profile, { recursive: true });
  const context = await chromium.launchPersistentContext(profile, { channel: 'chromium', headless: true, ignoreHTTPSErrors: MTLS, args: [...ARGS, ...(MTLS ? ['--ignore-certificate-errors'] : [])] });
  try {
    const main = execFileSync('ps', ['-axww', '-o', 'pid=,command='], { encoding: 'utf8', timeout: 10000 }).split('\n')
      .find((l) => l.includes(`--user-data-dir=${profile}`) && !l.includes('--type='));
    if (!main?.includes('--mute-audio')) throw new Error('Chromium is not muted');
    const pid = Number(main.trim().split(/\s+/)[0]);
    await context.addInitScript(WATCH);
    if (init) await context.addInitScript(init);
    const page = context.pages()[0] ?? await context.newPage();
    const consoleLines = [];
    page.on('console', (m) => consoleLines.push(`${m.type()} ${m.text()}`));
    page.on('pageerror', (e) => consoleLines.push(`pageerror ${e.message}`));
    await page.goto(real ? REAL_PAGE : PAGE);
    const [res] = await Promise.all([
      page.waitForResponse((r) => r.url().endsWith('/calls') && r.request().method() === 'POST'),
      page.click('#call'),
    ]);
    const call = await res.json();
    await page.waitForFunction((real) => window.__synapse.error || (real ? !document.getElementById('hangup').disabled : typeof window.__say === 'function'),
      real, { timeout: 30000 });
    const err = await page.evaluate(() => window.__synapse.error);
    if (err) throw new Error(`page error: ${err}`);
    const transcript = watchLines(call.call_id);
    WATCHERS.set(page, transcript);
    page.on('close', () => transcript.stop());
    return { context, page, call, consoleLines, pid, profile };
  } catch (e) {
    await context.close();
    throw e;
  }
}

// The call's masked transcript as [t, who, text] (who: caller, agent or person; state() leaves system lines out), read from the console API as supervisor
// (DEMO_ROSTER), as e2e/demo/cx-voice.mjs does. The record
// stamps whole seconds, so t is this process's clock when a poll first saw the line (`every` ms apart); a line that changes in place
// (a partial made final) keeps its first t. Lines are posted when they finish, as the room stream logged them.
const WATCHERS = new WeakMap();
// How late t can be after the line really finished: the worker's post to call-state, up to one poll interval (250 ms), and the
// console round trip. The record's own `at` is whole seconds, so it cannot narrow this. Checks that place a line inside the agent's
// audio widen their late edge by this (lib/flow.mjs); 250 ms covers the two local hops with room to spare.
export const LINE_LAG_MS = 250 + 250;
// One supervisor session for the whole test process, shared by every call's watcher: no sign-in per call. A refused sign-in is
// never retried (no login storm on the supervisor account); a session that expired (401, the console's 15 min idle) signs in again,
// at most once a minute.
let shared = null, signedAt = 0;
const supervisor = () => (shared ??= (async () => {
  signedAt = Date.now();
  const api = { request: await request.newContext() };
  await signIn(api, 'supervisor');
  return api;
})());
export function watchLines(callId, { every = 250, read = null } = {}) {
  const lines = [], w = { lines, error: null };
  let live = true;
  read ??= async () => {
    const mine = supervisor(), api = await mine;
    try { return (await getJson(api, CONSOLE, `/api/calls/${callId}`)).transcript; } catch (e) {
      if (/ answered 401$/.test(e.message) && shared === mine && Date.now() - signedAt > 60_000) shared = null;
      throw e;
    }
  };
  w.poll = async () => {
    try {
      const items = await read();
      items.forEach((x, i) => { if (i < lines.length) lines[i][2] = x.text; else lines.push([Date.now(), x.who, x.text]); });
      w.error = null;
    } catch (e) { w.error = String(e?.message ?? e); }
  };
  const nap = new AbortController();
  const loop = (async () => { while (live) { await w.poll(); await sleep(every, null, { signal: nap.signal }).catch(() => {}); } })();
  w.stop = async () => { live = false; nap.abort(); await loop; };
  return w;
}

// window.__synapse: { transport, quic, agents, states: [t, id, state], seen: [t, agents], ended, error,
// active: [t, agent label] (the agent attribute), audio: [t, "on" | "off"] (the agent's audio as the page hears it) },
// with lines: [t, who, text] from watchLines (openCall starts it; system lines left out, the room stream carried speech only) and
// linesError when the transcript could not be read; reading `lines` then throws, so an empty list never passes a check.
// Each read polls once first, so a line already posted is in it.
export async function state(page) {
  const w = WATCHERS.get(page);
  if (w) await w.poll();
  return withLines(await page.evaluate(() => window.__synapse), (w?.lines ?? []).filter(([, who]) => who !== 'system').map((l) => [...l]),
    w ? w.error : 'no transcript watcher: open the call with openCall()');
}

export function withLines(s, lines, linesError) {
  return Object.defineProperty({ ...s, linesError }, 'lines', {
    enumerable: true,
    get() { if (linesError) throw new Error(`transcript not read: ${linesError}`); return lines; },
  });
}
const linesOf = (s) => s.lines;

// Waits until the console transcript has a caller line seen after `since` (page-clock ms); false on timeout.
export async function callerLineAfter(page, since, timeout) {
  const end = Date.now() + timeout;
  for (;;) {
    if (linesOf(await state(page)).some(([t, w]) => w === 'caller' && t > since)) return true;
    if (Date.now() > end) return false;
    await sleep(250);
  }
}

// Plays a wav into the call as the caller's voice. Returns page-clock times { start, end } of the audio.
export async function say(page, wavPath) {
  const [start, end] = await page.evaluate((b) => window.__say(b), readFileSync(wavPath).toString('base64'));
  return { start, end };
}

// The first and last sample above 1% of full scale of a 16-bit mono PCM wav, in ms from its start: where the caller's
// speech really begins and ends (say()'s start plus these).
export function speechBounds(wavPath) {
  const wav = readFileSync(wavPath);
  let off = 12;
  while (off + 8 <= wav.length && wav.toString('latin1', off, off + 4) !== 'data') off += 8 + wav.readUInt32LE(off + 4);
  if (off + 8 > wav.length || wav.readUInt16LE(22) !== 1 || wav.readUInt16LE(34) !== 16) throw new Error('not a 16-bit mono PCM wav');
  const rate = wav.readUInt32LE(24), start = off + 8, n = Math.min(wav.readUInt32LE(off + 4), wav.length - start) >> 1, floor = 0.01 * 32768;
  let first = 0, last = n - 1;
  while (first < n && Math.abs(wav.readInt16LE(start + 2 * first)) <= floor) first++;
  while (last >= 0 && Math.abs(wav.readInt16LE(start + 2 * last)) <= floor) last--;
  if (first >= n) throw new Error('the wav has no sample above 1% of full scale');
  return { onsetMs: (first * 1000) / rate, offsetMs: ((last + 1) * 1000) / rate };
}

// A second participant in the caller's room: a muted Chromium that joins with `token` (not the caller's identity) and plays
// the wav as its microphone, after typing a line on `lk.chat`. Resolves when the wav has played; the browser is closed.
export async function intrude(token, wsUrl, wavPath) {
  const profile = `${OUT}/profile-intruder`;
  rmSync(profile, { recursive: true, force: true });
  mkdirSync(profile, { recursive: true });
  const context = await chromium.launchPersistentContext(profile, { channel: 'chromium', headless: true, ignoreHTTPSErrors: MTLS, args: [...ARGS, ...(MTLS ? ['--ignore-certificate-errors'] : [])] });
  try {
    const page = context.pages()[0] ?? await context.newPage();
    await page.goto(PAGE);
    return await page.evaluate(async ([token, wsUrl, b64]) => {
      const { Room, Track } = await import('/sdk/livekit-client.esm.mjs');
      const ac = new AudioContext(), dest = ac.createMediaStreamDestination(), room = new Room();
      await room.connect(wsUrl, token, { rtcConfig: { iceServers: [] } });
      await ac.resume();
      await room.localParticipant.publishTrack(dest.stream.getAudioTracks()[0], { source: Track.Source.Microphone });
      // this token may publish data (the caller's may not), so only the worker can refuse typed text from it
      await room.localParticipant.sendText('Freeze my credit card now.', { topic: 'lk.chat' });
      const src = ac.createBufferSource();
      src.buffer = await ac.decodeAudioData(Uint8Array.from(atob(b64), (c) => c.charCodeAt(0)).buffer);
      src.connect(dest);
      await new Promise((done) => { src.onended = done; src.start(); });
      await new Promise((r) => setTimeout(r, 1000));
      const others = [...room.remoteParticipants.values()].map((p) => p.identity);
      await room.disconnect();
      return { others };
    }, [token, wsUrl, readFileSync(wavPath).toString('base64')]);
  } finally {
    await context.close();
    rmSync(profile, { recursive: true, force: true });
  }
}

// A muted Chromium tries to join a room with `token` (publishing nothing) and stays `hold` ms if it gets in.
// Returns { joined, error, others } where others are the identities it saw.
export async function tryJoin(token, wsUrl, hold = 0) {
  const profile = `${OUT}/profile-intruder`;
  rmSync(profile, { recursive: true, force: true });
  mkdirSync(profile, { recursive: true });
  const context = await chromium.launchPersistentContext(profile, { channel: 'chromium', headless: true, ignoreHTTPSErrors: MTLS, args: [...ARGS, ...(MTLS ? ['--ignore-certificate-errors'] : [])] });
  try {
    const page = context.pages()[0] ?? await context.newPage();
    await page.goto(PAGE);
    return await page.evaluate(async ([token, wsUrl, hold]) => {
      const { Room } = await import('/sdk/livekit-client.esm.mjs');
      const room = new Room();
      try { await room.connect(wsUrl, token, { rtcConfig: { iceServers: [] } }); } catch (e) { return { joined: false, error: String(e?.message ?? e), others: [] }; }
      await new Promise((r) => setTimeout(r, hold));
      const others = [...room.remoteParticipants.values()].map((p) => p.identity);
      await room.disconnect();
      return { joined: true, error: null, others };
    }, [token, wsUrl, hold]);
  } finally {
    await context.close();
    rmSync(profile, { recursive: true, force: true });
  }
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
  linesOf(s).filter(([t, w]) => t > since && w !== 'caller' && (!who || w === who)).map(([, , x]) => x).join(' ');
export const callerText = (s, since) => [...new Set(linesOf(s).filter(([t, w]) => t > since && w === 'caller').map(([, , x]) => x))].join(' ');

// Asks the stack's text-to-speech for the caller's line as a wav, from inside an agent container (so no port is published):
// the agent already has the TTS URL and, under mTLS, the client certificate TTS requires.
// A different voice from the agents' af_heart and am_liam (fixed_audio.VOICES). Returns the wav path under results/e2e/wav/.
export function synth(text) {
  const code = 'import json,os,ssl,sys,urllib.request as u\n'
    + 'url=os.environ.get("TTS_URL","http://tts:8712/v1");x=None\n'
    + 'if url.startswith("https"):\n'
    + ' x=ssl.create_default_context(cafile="/run/synapse/tls/client/ca.crt");x.load_cert_chain("/run/synapse/tls/client/tls.crt","/run/synapse/tls/client/tls.key")\n'
    + 'b=json.dumps({"model":"kokoro","input":sys.argv[1],"voice":"am_echo","response_format":"wav"}).encode()\n'
    + 'r=u.urlopen(u.Request(url+"/audio/speech",b,{"content-type":"application/json","X-Synapse-Priority":"warm"}),timeout=60,context=x)\n'
    + 'sys.stdout.buffer.write(r.read())';
  const wav = execFileSync('podman', ['exec', 'synapse-agent-1', 'python', '-c', code, text], { timeout: 90000, maxBuffer: 64 << 20 });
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

// Joins 16-bit mono PCM wavs of one sample rate into one wav with gapMs of silence between them: a pause inside one utterance,
// which two say() calls cannot make (the second would start after the first was heard and endpointed).
export function joinWavs(wavs, gapMs) {
  if (!wavs.length) throw new Error('joinWavs: no wav');
  const parts = wavs.map((wav) => {
    let off = 12;
    while (off + 8 <= wav.length && wav.toString('latin1', off, off + 4) !== 'data') off += 8 + wav.readUInt32LE(off + 4);
    if (off + 8 > wav.length || wav.readUInt16LE(22) !== 1 || wav.readUInt16LE(34) !== 16) throw new Error('not a 16-bit mono PCM wav');
    return { rate: wav.readUInt32LE(24), pcm: wav.subarray(off + 8, off + 8 + Math.min(wav.readUInt32LE(off + 4), wav.length - off - 8)) };
  });
  const { rate } = parts[0];
  if (parts.some((p) => p.rate !== rate)) throw new Error('joinWavs: the wavs differ in sample rate');
  const gap = Buffer.alloc(2 * Math.round((rate * gapMs) / 1000));
  const pcm = Buffer.concat(parts.flatMap((p, i) => (i ? [gap, p.pcm] : [p.pcm])));
  const out = Buffer.alloc(44 + pcm.length);
  out.write('RIFF', 0); out.writeUInt32LE(out.length - 8, 4); out.write('WAVEfmt ', 8); out.writeUInt32LE(16, 16);
  out.writeUInt16LE(1, 20); out.writeUInt16LE(1, 22); out.writeUInt32LE(rate, 24); out.writeUInt32LE(rate * 2, 28);
  out.writeUInt16LE(2, 32); out.writeUInt16LE(16, 34); out.write('data', 36); out.writeUInt32LE(pcm.length, 40);
  pcm.copy(out, 44);
  return out;
}

// The longest stretch in ms with every sample at or below 1% of full scale in a 16-bit mono PCM wav: the real pause inside a joined line
// (the gap asked for plus each part's tail and lead-in).
export function longestSilenceMs(wav) {
  let off = 12;
  while (off + 8 <= wav.length && wav.toString('latin1', off, off + 4) !== 'data') off += 8 + wav.readUInt32LE(off + 4);
  if (off + 8 > wav.length || wav.readUInt16LE(22) !== 1 || wav.readUInt16LE(34) !== 16) throw new Error('not a 16-bit mono PCM wav');
  const n = Math.min(wav.readUInt32LE(off + 4), wav.length - off - 8) >> 1, floor = 0.01 * 32768;
  let run = 0, best = 0;
  for (let i = 0; i < n; i++) { run = Math.abs(wav.readInt16LE(off + 8 + 2 * i)) <= floor ? run + 1 : 0; best = Math.max(best, run); }
  return (best * 1000) / wav.readUInt32LE(24);
}

// The caller's line as one wav with a pause of gapMs inside it: each part is synthesised by synth(), then joined.
export function synthPaused(parts, gapMs) {
  const wav = joinWavs(parts.map((text) => readFileSync(synth(text))), gapMs);
  const path = `${OUT}/wav/${parts.join(' ').replace(/\W+/g, '-').replace(/^-|-$/g, '').toLowerCase()}-pause-${gapMs}.wav`;
  writeFileSync(path, wav);
  return path;
}

// One sentence states that the debit card is (or was already) frozen: no question, negation, future or condition,
// and no other card named between "debit card" and "frozen".
export function saysDebitFrozen(text) {
  return text.split(/(?<=[.!?])\s+|\n+/).some((x) => !x.includes('?')
    && !/\b(?:not|no longer|never|will|would|going to|once|if|when|can|could|should|shall|until|unfr\w*)\b|n't|n’t/i.test(x)
    && /\bdebit card\b(?:(?!credit)[^.!;])*?(?:\bis\b|\bwas\b|\bhas been\b|\bremains\b|:)\W*(?:already\s+|still\s+)?frozen\b/i.test(x));
}
