// Spoken end-to-end test: a muted Chrome speaks (local Kokoro wavs injected as the mic via /?test=1) to the real stack
// (local Whisper STT, Claude, local Kokoro TTS): front door -> lost_card handoff, unverified freeze refused, keypad verify, freeze.
// Throwaway. From the repo root (STT 8711 and TTS 8712 up):  node spikes/voice/run.mjs
// Setup follows spikes/smoke/run.mjs. Raw output goes to results/voice/. PASS/FAIL lines, exit 1 on any FAIL.
import { spawn, execFileSync } from 'node:child_process';
import { createWriteStream, existsSync, mkdirSync, readFileSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { randomBytes } from 'node:crypto';
import { setTimeout as sleep } from 'node:timers/promises';

const ROOT = process.cwd();
const OUT = `${ROOT}/results/voice`;
const SPIKES = `${process.env.HOME}/github_space/livekit-quic-spikes/moq`;
const DEMO = process.env.DEMO ?? `${process.env.HOME}/github_space/livekit-quic-demo`;
const SDK_DIST = process.env.SDK_DIST ?? `${process.env.HOME}/github_space/client-sdk-js/dist`;
const PY = `${ROOT}/.venv/bin/python`;
const LIMIT = 390; // seconds; every child gets this plus a margin as its own alarm
const PORTS = [8800, 8801, 8821, 8822, 9980, 9990, 9992, 8160, 8889];
const { Chrome, descendants, lsof, waitUntil } = await import(`${DEMO}/test/lib.mjs`);

rmSync(OUT, { recursive: true, force: true });
mkdirSync(OUT, { recursive: true });
process.chdir(OUT); // Chrome profile goes under ./run

const kids = [];
const killAll = () => { for (const k of kids.reverse()) for (const id of descendants(k.pid).reverse()) { try { process.kill(id, 'SIGKILL'); } catch {} } };
process.on('exit', killAll);
for (const s of ['SIGINT', 'SIGTERM']) process.on(s, () => process.exit(1));
setTimeout(() => { console.log(`WATCHDOG: over ${LIMIT} s`); process.exit(2); }, LIMIT * 1000).unref();
const start = (name, cmd, args, env = process.env) => {
  const p = spawn('perl', ['-e', `alarm ${LIMIT + 20}; exec @ARGV`, cmd, ...args], { env, stdio: ['ignore', 'pipe', 'pipe'] });
  const s = createWriteStream(`${OUT}/${name}.log`);
  p.stdout.pipe(s); p.stderr.pipe(s);
  writeFileSync(`${OUT}/${name}.pid`, String(p.pid));
  kids.push(p);
  console.log(`started ${name} pid ${p.pid}`);
  return p;
};
const read = (f) => (existsSync(`${OUT}/${f}`) ? readFileSync(`${OUT}/${f}`, 'utf8') : '');
const jsonl = (f) => read(f).split('\n').filter(Boolean).map((l) => JSON.parse(l));

for (const u of ['http://127.0.0.1:8711/v1', 'http://127.0.0.1:8712/v1'])
  if (!(await fetch(`${u}/models`, { signal: AbortSignal.timeout(5000) }).then((r) => r.ok, () => false))) throw new Error(`STT/TTS not up at ${u}`);

const KEY = `API${randomBytes(8).toString('hex')}`, SECRET = randomBytes(32).toString('hex');
writeFileSync(`${OUT}/livekit.yaml`, `port: 9980
rtc:
  udp_port: 9982-9983
  tcp_port: 0
  enable_loopback_candidate: true
  interfaces:
    includes: [lo0]
  ips:
    includes: [127.0.0.1/32]
webtransport:
  port: 9990
  allowed_origins: [http://127.0.0.1:8800]
debug_handler:
  port: 8160
prometheus:
  port: 8889
logging:
  level: debug
keys:
  ${KEY}: ${SECRET}
`);
const busy = PORTS.filter((p) => lsof('-t', `-i:${p}`).length);
if (busy.length) throw new Error(`ports in use: ${busy}`);

const srv = start('livekit', `${SPIKES}/bin/livekit-server`, ['--dev', '--bind', '127.0.0.1', '--node-ip', '127.0.0.1', '--config', `${OUT}/livekit.yaml`]);
const hash = await waitUntil(() => read('livekit.log').match(/"certHash": "([0-9a-f]{64})"/)?.[1], 20000, 'server cert hash');
await waitUntil(() => lsof('-t', '-iTCP:9980', '-sTCP:LISTEN').length && lsof('-t', '-iUDP:9990').length, 20000, 'server listening');

const base = { ...process.env, LIVEKIT_API_KEY: KEY, LIVEKIT_API_SECRET: SECRET,
  STT_URL: 'http://127.0.0.1:8711/v1', TTS_URL: 'http://127.0.0.1:8712/v1', CALLSTATE_URL: 'http://127.0.0.1:8800' };
const svc = start('callstate', PY, [`${ROOT}/spikes/smoke/service.py`, OUT], {
  ...base, PYTHONPATH: ROOT, LIVEKIT_URL: 'http://127.0.0.1:9980', LIVEKIT_WS_URL: 'ws://127.0.0.1:9980',
  LIVEKIT_WT_PORT: '9990', LIVEKIT_WT_CERT_HASH: hash, SDK_DIST, CALLER_TRANSPORT: 'moq' });
start('memory', PY, ['-m', 'synapse.memory'], { ...base, PYTHONPATH: ROOT, MEMORY_DB: `${OUT}/memory.db` });
const wenv = { ...base, PYTHONPATH: ROOT, LIVEKIT_URL: 'ws://127.0.0.1:9980', MEMORY_URL: 'http://127.0.0.1:8801' };
const fd = start('front_door', PY, ['-m', 'synapse.workers.front_door', 'start'], wenv);
const lc = start('lost_card', PY, ['-m', 'synapse.workers.lost_card', 'start'], wenv);
await waitUntil(() => fetch('http://127.0.0.1:8800/').then((r) => r.ok, () => false), 20000, 'call-state up');
await waitUntil(() => /registered worker/.test(read('front_door.log')) && /registered worker/.test(read('lost_card.log')), 60000, 'workers registered');

// a worker still warming up reports itself full and gets no dispatch: wait until the server sees neither full for 4 s (no status line means never full)
const avail = () => ['front_door', 'lost_card'].every((n) => read('livekit.log').split('\n').filter((l) => l.includes('worker status changed') && l.includes(`"agentName": "${n}"`)).at(-1)?.includes('WS_FULL') !== true);
await sleep(12000); // the CPU-load spike that marks workers full arrives about 8 s after registration
await waitUntil(async () => { if (!avail()) return false; await sleep(4000); return avail(); }, 90000, 'workers available');

// fake credentials are read from the service's seed data at run time
const src = readFileSync(`${ROOT}/synapse/callstate/app.py`, 'utf8');
const [, CUST, PIN] = src.match(/\[\("(C\d+)", "(\d+)"\)/);
const [, DEBIT, LAST4] = src.match(new RegExp(`"(CARD-[^"]*)", "${CUST}", "(\\d{4})"`));

// the caller's voice: one Kokoro wav per utterance, a different voice from the agents' af_heart. Never played locally.
const SAY = { lost: 'Hi, I lost my debit card.', freezeUnverified: 'Freeze my card.', freeze: 'Please freeze my card.',
  debit: 'My debit card.', yes: 'Yes, freeze it.' };
const wav = {};
for (const [k, text] of Object.entries(SAY)) {
  const r = await fetch('http://127.0.0.1:8712/v1/audio/speech', { method: 'POST', headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ model: 'kokoro', input: text, voice: 'am_michael', response_format: 'wav' }) });
  if (!r.ok) throw new Error(`TTS ${r.status}`);
  const buf = Buffer.from(await r.arrayBuffer());
  writeFileSync(`${OUT}/${k}.wav`, buf);
  wav[k] = buf.toString('base64');
}

const results = [];
const check = (name, ok, evidence) => { results.push(ok); console.log(`${ok ? 'PASS' : 'FAIL'} ${name}: ${evidence}`); };
const ts = (t) => new Date(t).toISOString().slice(11, 23);

execFileSync('ffmpeg', ['-hide_banner', '-loglevel', 'error', '-y', '-f', 'lavfi', '-i', 'anullsrc=r=48000:cl=mono', '-t', '60', '-c:a', 'pcm_s16le', `${OUT}/silence.wav`]);
const c = new Chrome('browser', `${OUT}/silence.wav`, 'run');
process.on('exit', () => c.context && c.pid && descendants(c.pid).reverse().forEach((id) => { try { process.kill(id, 'SIGKILL'); } catch {} }));
const consoleLog = [];
let call, secrets, chromeSockets;
const S = () => c.eval('window.__synapse');
const audit = () => jsonl('audit.jsonl').filter((r) => r.call_id === call?.call_id);
const cards = () => Object.fromEntries(JSON.parse(read('cards.json') || '[]'));
const turns = []; // per caller utterance: { label, start, end, firstSpeaking }
const heard = [];

// agent finished speaking: an agent other than `notBy` spoke since `since`, every present agent is listening again, and it has been quiet 1.5 s
const quiet = (since, notBy = [], what = 'agent finished speaking') => waitUntil(async () => {
  const s = await S();
  if (s.error) throw new Error(`page error: ${s.error}`);
  const ev = s.states.filter(([t]) => t > since);
  const latest = {};
  for (const [, id, st] of s.states) latest[id] = st;
  return ev.some(([, id, st]) => st === 'speaking' && !notBy.includes(id)) && s.agents.length > 0
    && s.agents.every((id) => latest[id] === 'listening') && Date.now() - s.states.at(-1)[0] > 1500;
}, 90000, what);

const speak = async (key) => {
  const [start, end] = await c.eval(`window.__say(${JSON.stringify(wav[key])})`);
  const turn = { label: key, start, end };
  turns.push(turn);
  console.log(`INFO caller says "${SAY[key]}" ${ts(start)}..${ts(end)}`);
  return turn;
};
const agentText = (s, since) => s.lines.filter(([t, who]) => t > since && who !== 'caller').map(([, , x]) => x).join(' ');
// the page logs each caller line twice (interim and final), so drop repeats
const callerText = (s, since) => [...new Set(s.lines.filter(([t, who]) => t > since && who === 'caller').map(([, , x]) => x))].join(' ');
// settle the turn's latency once the agent has been heard
const stamp = async (turn) => {
  const s = await S();
  turn.firstSpeaking = s.states.find(([t, , st]) => t > turn.end && st === 'speaking')?.[0];
  turn.latencyMs = turn.firstSpeaking ? turn.firstSpeaking - turn.end : null;
  console.log(`INFO turn "${turn.label}": agent started speaking ${turn.latencyMs} ms after the caller stopped; agent: "${agentText(s, turn.end)}"`);
};

try {
  await c.launch(['--autoplay-policy=no-user-gesture-required']);
  c.page.on('console', (m) => consoleLog.push(`${m.type()} ${m.text()}`));
  c.page.on('pageerror', (e) => consoleLog.push(`pageerror ${e.message}`));
  c.page.on('response', async (r) => { if (r.url().endsWith('/calls') && r.request().method() === 'POST') call = await r.json().catch(() => null); });
  // a dispatch that lands while a worker is marked full (CPU-load spikes) is dropped by the server and never retried: place a fresh call, up to 3 times
  for (let attempt = 1; ; attempt++) {
    await c.page.goto('http://127.0.0.1:8800/?test=1');
    await c.page.click('#call');
    await waitUntil(() => c.eval('!!(window.__synapse.quic || window.__synapse.error)'), 30000, 'page connected');
    const joined = await waitUntil(() => c.eval(`document.getElementById('s-agent').classList.contains('on')`), 20000, 'agent joined').catch(() => false);
    if (joined) break;
    console.log(`INFO attempt ${attempt}: no agent within 20 s of call ${call?.call_id} (worker full at dispatch?); calling again`);
    if (attempt === 3) throw new Error('no agent joined in 3 calls');
  }
  await waitUntil(() => c.eval('typeof window.__say === "function"'), 20000, 'test mic ready');
  chromeSockets = lsof('-a', '-p', descendants(c.pid).join(','), '-iUDP', '-iTCP');
  for (const [n, k] of [['livekit', srv], ['callstate', svc], ['front_door', fd], ['lost_card', lc]]) {
    const ls = lsof('-a', '-p', descendants(k.pid).join(','), '-iUDP', '-iTCP').filter((l) => !/127\.0\.0\.1|\[::1\]/.test(l));
    console.log(`INFO ${n} off-loopback sockets: ${ls.length}`);
  }
  secrets = JSON.parse(read('secrets.json'));
  const syn = await S();
  const quicLine = read('livekit.log').split('\n').find((l) => /participant uses quic media/.test(l) && l.includes(`caller-${call.call_id}`));
  const chromeWt = chromeSockets.some((l) => /UDP/.test(l) && l.includes(':9990'));
  const chromeRtc = chromeSockets.some((l) => l.includes(':9982') || l.includes(':9983'));
  check('browser connected over MoQ', !!syn.quic && !!quicLine && chromeWt && !chromeRtc && !syn.error,
    `room.engine.quic=${syn.quic}; server log "${quicLine ? 'participant uses quic media' : 'MISSING'}"; chrome UDP to :9990=${chromeWt}, to :9982/3=${chromeRtc}`);
  const fdId = syn.agents[0];

  // 1. the front door greets
  await quiet(0, [], 'front door greeting');
  let s = await S();
  console.log(`INFO front door greeted: "${agentText(s, 0)}"`);
  const greetEnd = Date.now();

  // 2. utterance 1 and the handoff
  const t1 = await speak('lost');
  await waitUntil(async () => (await S()).lines.some(([t, w]) => t > t1.start && w === 'caller'), 30000, 'caller transcript').catch(() => {});
  await quiet(t1.end, [], 'front door answer');
  await waitUntil(async () => { const a = (await S()).agents; return a.length === 1 && a[0] !== fdId; }, 60000, 'lost_card present and front door gone');
  s = await S();
  await stamp(t1);
  const heard1 = callerText(s, t1.start);
  const fdSaid = s.lines.filter(([t, w]) => t > t1.end && w === fdId).map(([, , x]) => x).join(' ');
  const rowsH = audit();
  const handoffRow = rowsH.find((r) => r.action === 'handoff'), joinedRow = rowsH.find((r) => r.action === 'joined');
  const seenBoth = s.seen.find(([, a]) => a.includes(fdId) && a.length === 2);
  const seenGone = s.seen.find(([t, a]) => seenBoth && t >= seenBoth[0] && a.length === 1 && a[0] !== fdId);
  check('utterance 1 transcribed', /lost/i.test(heard1) && /card/i.test(heard1), `Whisper heard: "${heard1}"`);
  check('handoff happened and front door left', handoffRow?.outcome === 'allowed' && joinedRow?.outcome === 'allowed' && !!seenBoth && !!seenGone,
    `front door said: "${fdSaid}"; audit handoff=${handoffRow?.outcome}/${handoffRow?.reason} joined=${joinedRow?.outcome}; participants ${JSON.stringify(s.seen.map(([, a]) => a))}`);
  const lcId = s.agents[0];
  const oneMoment = s.states.find(([t, id, st]) => t > t1.end && id === fdId && st === 'speaking')?.[0];
  const handoff = { oneMomentSpeaking: oneMoment, lostCardJoined: seenBoth?.[0], frontDoorLeft: seenGone?.[0],
    oneMomentToJoinedMs: seenBoth && oneMoment ? seenBoth[0] - oneMoment : null, joinedToLeftMs: seenBoth && seenGone ? seenGone[0] - seenBoth[0] : null,
    oneMomentToLeftMs: seenGone && oneMoment ? seenGone[0] - oneMoment : null };
  console.log(`INFO handoff timing ${JSON.stringify(handoff)}`);

  // 3. lost_card greets
  await quiet(t1.end, [fdId], 'lost_card greeting');
  s = await S();
  const lcGreet = s.lines.filter(([t, w]) => w === lcId && t > (seenBoth?.[0] ?? 0)).map(([, , x]) => x).join(' ');
  const lcSpoke = s.states.find(([t, id, st]) => id === lcId && st === 'speaking')?.[0];
  check('lost_card greeted', !!lcSpoke && lcGreet.length > 0, `lost_card said: "${lcGreet}"${handoff.lostCardJoined && lcSpoke ? ` (speaking ${lcSpoke - handoff.lostCardJoined} ms after joining)` : ''}`);
  handoff.lostCardSpeakingAfterFdLeftMs = lcSpoke && seenGone ? lcSpoke - seenGone[0] : null;

  // negative case: unverified freeze
  const t2 = await speak('freezeUnverified');
  await quiet(t2.end, [], 'agent answer to unverified freeze');
  s = await S();
  await stamp(t2);
  const rowsN = audit().filter((r) => ['list_cards', 'freeze_card'].includes(r.action));
  const refused = rowsN.filter((r) => r.outcome === 'refused'), allowedPre = rowsN.filter((r) => r.outcome === 'allowed');
  const preCards = cards();
  check('unverified freeze refused, no freeze', refused.length > 0 && allowedPre.length === 0 && Object.values(preCards).every((v) => v === 'active'),
    `caller heard as "${callerText(s, t2.start)}"; audit ${JSON.stringify(rowsN.map((r) => `${r.action} ${r.outcome} (${r.reason})`))}; cards ${JSON.stringify(preCards)}; agent said: "${agentText(s, t2.end)}"`);

  // keypad verify
  await c.page.fill('#cust', CUST); await c.page.fill('#pin', PIN); await c.page.fill('#last4', LAST4);
  await c.page.click('#verify');
  await waitUntil(() => c.eval(`document.getElementById('s-verified').classList.contains('on')`), 10000, 'verified shown');
  const worker = secrets[call.call_id];
  const st = await fetch(`http://127.0.0.1:8800/calls/${call.call_id}/state`, { headers: { Authorization: `Bearer ${worker}` } }).then((r) => r.json());
  check('keypad verified', st.state === 'verified', `GET state -> ${JSON.stringify(st)}; audit verify=${audit().find((r) => r.action === 'verify' && r.outcome === 'allowed') ? 'allowed' : 'MISSING'}`);

  // 4. freeze, adaptive, at most 4 caller turns
  let key = 'freeze', frozen = false;
  for (let i = 0; i < 4 && !frozen; i++) {
    const t = await speak(key);
    await quiet(t.end, [], `agent answer to "${key}"`);
    await stamp(t);
    s = await S();
    frozen = audit().some((r) => r.action === 'freeze_card' && r.outcome === 'allowed');
    const said = agentText(s, t.end);
    key = /\bwhich\b|debit\W+or\W+credit/i.test(said) ? 'debit' : 'yes';
    console.log(`INFO heard "${callerText(s, t.start)}"; next caller turn would be "${key}"; frozen=${frozen}`);
  }
  await sleep(500);
  const finalCards = cards();
  const fr = audit().filter((r) => r.action === 'freeze_card');
  check('freeze allowed after verification and confirmation', frozen && finalCards[DEBIT] === 'frozen',
    `audit freeze_card ${JSON.stringify(fr.map((r) => `${r.outcome}${r.reason ? ' (' + r.reason + ')' : ''}`))}; cards ${JSON.stringify(finalCards)}; caller turns after verify: ${turns.length - 2}`);

  // 5. hang up
  await sleep(1500);
  await c.page.click('#hangup');
  await waitUntil(() => c.eval('!!window.__synapse.ended'), 10000, 'hung up');
  const ended = (await fetch(`http://127.0.0.1:8800/calls/${call.call_id}/state`, { headers: { Authorization: `Bearer ${worker}` } }).then((r) => r.json())).state;
  check('hang up ended the call', ended === 'ended', `GET state -> ${ended}`);
  const gate = audit().filter((r) => ['request_freeze', 'confirm_freeze', 'freeze_card'].includes(r.action) && r.outcome === 'allowed').map((r) => r.action);
  check('freeze went request -> spoken yes -> confirm -> freeze', gate.join() === 'request_freeze,confirm_freeze,freeze_card', `allowed gate actions in order: ${JSON.stringify(gate)}`);
  // memory: the lost_card worker saves the transcript and a summary at hang-up
  const memRows = () => { try { return execFileSync('sqlite3', [`${OUT}/memory.db`, 'SELECT kind, customer_id, text FROM mem']).toString().trim(); } catch { return ''; } };
  await waitUntil(() => /summary/.test(memRows()), 20000, 'memory saved').catch(() => {});
  const mem = memRows();
  check('memory saved transcript and summary for the verified customer', /transcript\|C\d+\|/.test(mem) && /summary\|C\d+\|/.test(mem), `rows: ${mem.slice(0, 500)}`);
  check('PIN not in memory', !new RegExp(`\\b${PIN}\\b`).test(mem), 'grep of memory rows');
  await sleep(1500);
  const sFinal = await S();
  writeFileSync(`${OUT}/trace.json`, JSON.stringify({ turns, handoff, lines: sFinal.lines, states: sFinal.states, seen: sFinal.seen }, null, 1));
  console.log('TRANSCRIPT\n' + sFinal.lines.map(([t, who, x]) => `  ${ts(t)} ${who}: ${x}`).join('\n'));
  console.log(`LATENCY ${JSON.stringify(turns.map((t) => [t.label, t.latencyMs]))}`);
  console.log(`HANDOFF ${JSON.stringify(handoff)}`);
} catch (e) {
  check('voice run', false, `${e.message}; page=${JSON.stringify(await c.eval('({...window.__synapse, states: undefined})').catch(() => null))}; console=${JSON.stringify(consoleLog.slice(-6))}`);
  const sf = await S().catch(() => null);
  if (sf) console.log('TRANSCRIPT\n' + sf.lines.map(([t, who, x]) => `  ${ts(t)} ${who}: ${x}`).join('\n'));
} finally {
  await c.stop();
}

// secrets must be in no log file and no Chrome console line
const needles = { PIN: new RegExp(`\\b${PIN}\\b`) };
if (call) Object.assign(needles, { 'keypad token': new RegExp(call.keypad_token), 'caller token': new RegExp(call.token) });
for (const w of Object.values(secrets ?? {})) needles[`worker token ${w.slice(0, 4)}`] = new RegExp(w);
const logs = readdirSync(OUT).filter((f) => /\.(log|jsonl)$/.test(f));
const hits = [];
for (const [what, re] of Object.entries(needles)) {
  for (const f of logs) if (re.test(read(f))) hits.push(`${what} in ${f}`);
  if (consoleLog.some((l) => re.test(l))) hits.push(`${what} in Chrome console`);
}
check('no PIN or token in any log or console', hits.length === 0 && !!call, `${logs.length} log files + ${consoleLog.length} console lines checked for ${Object.keys(needles).join(', ')}; hits=${JSON.stringify(hits)}`);
console.log(`INFO chrome off-loopback sockets: ${(chromeSockets ?? []).filter((l) => !/127\.0\.0\.1|\[::1\]/.test(l)).length}`);
const pids = kids.map((k) => k.pid);
killAll();
await sleep(1500);
console.log(`killed pids ${pids.join(',')}`);
const open = PORTS.filter((p) => lsof('-t', `-i:${p}`).length);
console.log(open.length ? `FAIL ports still bound: ${open}` : 'ports 8800 8821 8822 9980-9992 8160 8889 free');
const fails = results.filter((r) => r === false).length + (open.length ? 1 : 0);
console.log(fails ? `FAIL ${fails} check(s)` : 'PASS voice');
process.exit(fails ? 1 : 0);
