// Step 2 smoke: muted Chrome on the call page over MoQ against the real service, dispatcher and two workers.
// Throwaway. From the repo root (STT 8711 and TTS 8712 already up):  node spikes/smoke/run.mjs
// Everything is loopback and time-limited; raw output goes to results/smoke/. Prints PASS/FAIL lines, exit 1 on any FAIL.
import { spawn } from 'node:child_process';
import { createWriteStream, existsSync, mkdirSync, readFileSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { execFileSync } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import { setTimeout as sleep } from 'node:timers/promises';

const ROOT = process.cwd();
const OUT = `${ROOT}/results/smoke`;
const SPIKES = `${process.env.HOME}/github_space/livekit-quic-spikes/moq`;
const DEMO = process.env.DEMO ?? `${process.env.HOME}/github_space/livekit-quic-demo`;
const SDK_DIST = process.env.SDK_DIST ?? `${process.env.HOME}/github_space/client-sdk-js/dist`;
const PY = `${ROOT}/.venv/bin/python`;
const { Chrome, descendants, lsof, waitUntil } = await import(`${DEMO}/test/lib.mjs`);

rmSync(OUT, { recursive: true, force: true });
mkdirSync(OUT, { recursive: true });
process.chdir(OUT); // Chrome profile goes under ./run

const kids = [];
const killAll = () => { for (const k of kids.reverse()) for (const id of descendants(k.pid).reverse()) { try { process.kill(id, 'SIGKILL'); } catch {} } };
process.on('exit', killAll);
for (const s of ['SIGINT', 'SIGTERM']) process.on(s, () => process.exit(1));
setTimeout(() => { console.log('WATCHDOG: over 270 s'); process.exit(2); }, 270000).unref();
// perl execs the command: the PID is the program's own, and it dies by itself after 280 s
const start = (name, cmd, args, env = process.env) => {
  const p = spawn('perl', ['-e', 'alarm 280; exec @ARGV', cmd, ...args], { env, stdio: ['ignore', 'pipe', 'pipe'] });
  const s = createWriteStream(`${OUT}/${name}.log`);
  p.stdout.pipe(s); p.stderr.pipe(s);
  writeFileSync(`${OUT}/${name}.pid`, String(p.pid));
  kids.push(p);
  console.log(`started ${name} pid ${p.pid}`);
  return p;
};
const read = (f) => (existsSync(`${OUT}/${f}`) ? readFileSync(`${OUT}/${f}`, 'utf8') : '');

for (const u of ['http://127.0.0.1:8711/v1', 'http://127.0.0.1:8712/v1'])
  if (!(await fetch(`${u}/models`, { signal: AbortSignal.timeout(5000) }).then((r) => r.ok, () => false))) throw new Error(`STT/TTS not up at ${u}`);

// same ports as the dispatch spike (OFF=2100); the page origin is the call-state service
const KEY = `API${randomBytes(8).toString('hex')}`, SECRET = randomBytes(32).toString('hex');
const yaml = `port: 9980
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
`;
writeFileSync(`${OUT}/livekit.yaml`, yaml);
const busy = [8800, 8821, 8822, 9980, 9990, 9992, 8160, 8889].filter((p) => lsof('-t', `-i:${p}`).length);
if (busy.length) throw new Error(`ports in use: ${busy}`);

const srv = start('livekit', `${SPIKES}/bin/livekit-server`, ['--dev', '--bind', '127.0.0.1', '--node-ip', '127.0.0.1', '--config', `${OUT}/livekit.yaml`]);
const hash = await waitUntil(() => read('livekit.log').match(/"certHash": "([0-9a-f]{64})"/)?.[1], 20000, 'server cert hash');
await waitUntil(() => lsof('-t', '-iTCP:9980', '-sTCP:LISTEN').length && lsof('-t', '-iUDP:9990').length, 20000, 'server listening');

const base = { ...process.env, LIVEKIT_API_KEY: KEY, LIVEKIT_API_SECRET: SECRET,
  STT_URL: 'http://127.0.0.1:8711/v1', TTS_URL: 'http://127.0.0.1:8712/v1', CALLSTATE_URL: 'http://127.0.0.1:8800' };
const svc = start('callstate', PY, [`${ROOT}/spikes/smoke/service.py`, OUT], {
  ...base, PYTHONPATH: ROOT, LIVEKIT_URL: 'http://127.0.0.1:9980', LIVEKIT_WS_URL: 'ws://127.0.0.1:9980',
  LIVEKIT_WT_PORT: '9990', LIVEKIT_WT_CERT_HASH: hash, SDK_DIST, CALLER_TRANSPORT: 'moq' });
const wenv = { ...base, PYTHONPATH: ROOT, LIVEKIT_URL: 'ws://127.0.0.1:9980' };
const fd = start('front_door', PY, ['-m', 'synapse.workers.front_door', 'start'], wenv);
const lc = start('lost_card', PY, ['-m', 'synapse.workers.lost_card', 'start'], wenv);
await waitUntil(() => fetch('http://127.0.0.1:8800/').then((r) => r.ok, () => false), 20000, 'call-state up');
await waitUntil(() => /registered worker/.test(read('front_door.log')) && /registered worker/.test(read('lost_card.log')), 60000, 'workers registered');

// fake credentials are read from the service's seed data at run time
const src = readFileSync(`${ROOT}/synapse/callstate/app.py`, 'utf8');
const [, CUST, PIN] = src.match(/\[\("(C\d+)", "(\d+)"\)/);
const [, LAST4] = src.match(new RegExp(`"CARD-[^"]*", "${CUST}", "(\\d{4})"`));
const WRONG = PIN === '0000' ? '1111' : '0000';

const results = [];
const check = (name, ok, evidence) => { results.push(ok); console.log(`${ok ? 'PASS' : 'FAIL'} ${name}: ${evidence}`); };

execFileSync('ffmpeg', ['-hide_banner', '-loglevel', 'error', '-y', '-f', 'lavfi', '-i', 'anullsrc=r=48000:cl=mono', '-t', '60', '-c:a', 'pcm_s16le', `${OUT}/silence.wav`]);
const c = new Chrome('browser', `${OUT}/silence.wav`, 'run');
process.on('exit', () => c.context && c.pid && descendants(c.pid).reverse().forEach((id) => { try { process.kill(id, 'SIGKILL'); } catch {} }));
const consoleLog = [];
let call, secrets, chromeSockets;
try {
  await c.launch(['--autoplay-policy=no-user-gesture-required']);
  c.page.on('console', (m) => consoleLog.push(`${m.type()} ${m.text()}`));
  c.page.on('pageerror', (e) => consoleLog.push(`pageerror ${e.message}`));
  c.page.on('response', async (r) => { if (r.url().endsWith('/calls') && r.request().method() === 'POST') call = await r.json().catch(() => null); });
  await c.page.goto('http://127.0.0.1:8800/');
  await c.page.click('#call');
  await waitUntil(() => c.eval('!!(window.__synapse.quic || window.__synapse.error)'), 30000, 'page connected');
  await waitUntil(() => c.eval(`document.getElementById('s-agent').classList.contains('on')`), 60000, 'agent joined');
  const syn = await c.eval('window.__synapse');
  chromeSockets = lsof('-a', '-p', descendants(c.pid).join(','), '-iUDP', '-iTCP');
  for (const [n, k] of [['livekit', srv], ['callstate', svc], ['front_door', fd], ['lost_card', lc]]) {
    const ls = lsof('-a', '-p', descendants(k.pid).join(','), '-iUDP', '-iTCP').filter((l) => !/127\.0\.0\.1|\[::1\]/.test(l));
    console.log(`INFO ${n} off-loopback sockets: ${ls.length}${n === 'livekit' || n === 'callstate' ? ' ' + JSON.stringify(ls) : ''}`);
  }
  secrets = JSON.parse(read('secrets.json'));
  const worker = secrets[call.call_id];
  const state = () => fetch(`http://127.0.0.1:8800/calls/${call.call_id}/state`, { headers: { Authorization: `Bearer ${worker}` } }).then((r) => r.json());
  const room = `call-${call.call_id}`;
  const quicLine = read('livekit.log').split('\n').find((l) => /participant uses quic media/.test(l) && l.includes(`caller-${call.call_id}`));
  const chromeWt = chromeSockets.some((l) => /UDP/.test(l) && l.includes(':9990'));
  const chromeRtc = chromeSockets.some((l) => l.includes(':9982') || l.includes(':9983'));
  check('browser connected over MoQ', !!syn.quic && !!quicLine && chromeWt && !chromeRtc && !syn.error,
    `room.engine.quic=${syn.quic}; RTCPeerConnection blocked in page; server log "${quicLine ? 'participant uses quic media' : 'MISSING'}" for caller-${call.call_id}; chrome UDP to :9990=${chromeWt}, to RTC ports :9982/3=${chromeRtc}`);
  check('front_door agent joined', syn.agents.length > 0, `page agents=${JSON.stringify(syn.agents)}; status flag on`);

  const fill = async (pin) => {
    await c.page.fill('#cust', CUST); await c.page.fill('#pin', pin); await c.page.fill('#last4', LAST4);
    await c.page.click('#verify');
    const vals = await c.eval(`['cust','pin','last4'].map((i) => document.getElementById(i).value)`);
    return vals;
  };
  const flagOn = (n) => c.eval(`document.getElementById('s-${n}').classList.contains('on')`);
  const clearedWrong = await fill(WRONG);
  await waitUntil(() => flagOn('refused'), 10000, 'refused shown');
  const afterWrong = (await state()).state;
  check('wrong PIN shows refused', afterWrong === 'unverified' && !(await flagOn('verified')), `refused flag on, service state=${afterWrong}`);
  const cleared = await fill(PIN);
  await waitUntil(() => flagOn('verified'), 10000, 'verified shown');
  const st = await state();
  check('keypad verify succeeded', st.state === 'verified', `page verified flag on; GET state -> ${JSON.stringify(st)}`);
  check('inputs were cleared', [...clearedWrong, ...cleared].every((v) => v === ''), `input values read right after each Verify click: ${JSON.stringify(cleared)}`);

  await c.page.click('#hangup');
  await waitUntil(() => c.eval('!!window.__synapse.ended'), 10000, 'hung up');
  const ended = (await state()).state;
  check('hang up ended the call', ended === 'ended', `GET state -> ${ended}`);
  await sleep(1500);
  results.push(null);
} catch (e) {
  check('smoke run', false, `${e.message}; page=${JSON.stringify(await c.eval('window.__synapse').catch(() => null))}; console=${JSON.stringify(consoleLog.slice(-6))}`);
} finally {
  await c.stop();
}

// secrets must be in no log file and no Chrome console line
const needles = { PIN: new RegExp(`\\b${PIN}\\b`) };
if (call) Object.assign(needles, { 'keypad token': new RegExp(call.keypad_token), 'caller token': new RegExp(call.token) });
for (const [id, w] of Object.entries(secrets ?? {})) needles['worker token'] = new RegExp(w);
const logs = readdirSync(OUT).filter((f) => /\.(log|jsonl)$/.test(f));
const hits = [];
for (const [what, re] of Object.entries(needles)) {
  for (const f of logs) if (re.test(read(f))) hits.push(`${what} in ${f}`);
  if (consoleLog.some((l) => re.test(l))) hits.push(`${what} in Chrome console`);
}
check('no PIN or token in any log or console', hits.length === 0 && !!call, `${logs.length} log files + ${consoleLog.length} console lines checked for ${Object.keys(needles).join(', ')}; hits=${JSON.stringify(hits)}`);
const offLoop = (chromeSockets ?? []).filter((l) => !/127\.0\.0\.1|\[::1\]/.test(l));
console.log(`INFO chrome off-loopback sockets: ${offLoop.length}`);
const pids = kids.map((k) => k.pid);
killAll();
await sleep(1500);
console.log(`killed pids ${pids.join(',')}`);
const open = [8800, 8821, 8822, 9980, 9990, 9992, 8160, 8889].filter((p) => lsof('-t', `-i:${p}`).length);
console.log(open.length ? `FAIL ports still bound: ${open}` : 'ports 8800 8821 8822 9980-9992 8160 8889 free');
const fails = results.filter((r) => r === false).length + (open.length ? 1 : 0);
console.log(fails ? `FAIL ${fails} check(s)` : 'PASS smoke');
process.exit(fails ? 1 : 0);
