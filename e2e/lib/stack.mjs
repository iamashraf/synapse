// Reads the running stack from outside the services: the audit log, the memory database, logs and host listeners.
// Never reads .env or any token; scripts/stack.sh passes the env file to compose itself.
import { execFileSync, spawnSync } from 'node:child_process';
import { existsSync, readdirSync, readFileSync } from 'node:fs';
import { ROOT } from './caller.mjs';

export const STACK = `${ROOT}/results/stack`;
const PORTS = { tcp: [8800, 9980, 9981, 8711], udp: [9982] };

const run = (cmd, args) => execFileSync(cmd, args, { encoding: 'utf8', timeout: 60000, maxBuffer: 256 << 20 });

// Every audit row; pass a call id to keep only that call's rows.
export function audit(callId) {
  const f = `${STACK}/callstate/audit.jsonl`;
  const rows = existsSync(f) ? readFileSync(f, 'utf8').split('\n').filter(Boolean).map((l) => JSON.parse(l)) : [];
  return callId ? rows.filter((r) => r.call_id === callId) : rows;
}

// Rows of the memory table as { ts, kind, customer_id, text }, read-only.
export function memoryRows() {
  const out = run('sqlite3', ['-readonly', '-json', `${STACK}/memory/memory.db`, 'SELECT ts, kind, customer_id, text FROM mem']);
  return out.trim() ? JSON.parse(out) : [];
}

// All container logs plus the tail of Whisper's log, as scripts/stack.sh logs prints them.
export const stackLogs = () => run(`${ROOT}/scripts/stack.sh`, ['logs']);

// The *.log files directly under results/stack, as { name: text }.
export const stackLogFiles = () =>
  Object.fromEntries(readdirSync(STACK).filter((f) => f.endsWith('.log')).map((f) => [f, readFileSync(`${STACK}/${f}`, 'utf8')]));

// Seconds since the epoch when the call-state container (and so its in-memory bank) last started.
export const callstateStarted = () => Number(run('podman', ['inspect', '--format', '{{.State.StartedAt.Unix}}', 'synapse-callstate-1']).trim());

// lsof lines without the header. lsof exits 1 both when nothing matched and when one of several -p pids has gone,
// still printing the matches it found, so a status-1 exit keeps its stdout; anything else is an error.
export function lsof(args, exec = execFileSync) {
  let out;
  try {
    out = exec('lsof', ['-nP', ...args], { encoding: 'utf8', timeout: 60000, maxBuffer: 256 << 20 });
  } catch (e) {
    if (e.status !== 1 || typeof e.stdout !== 'string') throw e;
    out = e.stdout;
  }
  return out.split('\n').filter((l) => l.trim() && !l.startsWith('COMMAND '));
}

const loopback = (addr) => /^(127\.|\[::1\])/.test(addr);

// sockets of the given pids bound off loopback (TCP listeners and unconnected UDP), as lsof lines
export function offLoopbackSockets(pids) {
  const p = pids.join(',');
  return [...lsof(['-a', '-p', p, '-iTCP', '-sTCP:LISTEN']), ...lsof(['-a', '-p', p, '-iUDP'])]
    .filter((l) => { const name = l.split(/\s+/)[8] ?? ''; return !name.includes('->') && !loopback(name); });
}

// The stack's host-side listeners that are not on loopback: anything on its published ports,
// and any listener of gvproxy (which publishes the container ports) or of the Whisper server. Empty is good.
export function offLoopbackListeners() {
  const onPorts = [...lsof([`-iTCP:${PORTS.tcp.join(',')}`, '-sTCP:LISTEN']), ...lsof([`-iUDP:${PORTS.udp.join(',')}`])]
    .filter((l) => !loopback(l.split(/\s+/)[8] ?? ''));
  // both owners must exist, or the per-process half of the check would pass on nothing
  const gvproxy = spawnSync('pgrep', ['-x', 'gvproxy'], { encoding: 'utf8', timeout: 10000 }).stdout.split('\n').filter(Boolean);
  if (!gvproxy.length) throw new Error('no gvproxy process, so its listeners cannot be checked');
  const stt = existsSync(`${STACK}/stt.pid`) ? readFileSync(`${STACK}/stt.pid`, 'utf8').trim() : '';
  const sttCmd = /^\d+$/.test(stt) ? spawnSync('ps', ['-p', stt, '-o', 'command='], { encoding: 'utf8', timeout: 10000 }).stdout : '';
  if (!/mlx_audio[.]server/.test(sttCmd)) throw new Error(`Whisper pid file missing or stale: "${stt}"`);
  return [...new Set([...onPorts, ...offLoopbackSockets([...gvproxy, stt])])];
}

// Listening sockets on the stack's ports, any address (for the report).
export const stackListeners = () => [...lsof([`-iTCP:${PORTS.tcp.join(',')}`, '-sTCP:LISTEN']), ...lsof([`-iUDP:${PORTS.udp.join(',')}`])];

// Every socket of the given pids, as full lsof lines (for the report).
export const socketLines = (pids) => lsof(['-a', '-p', pids.join(','), '-i']);

// The text with the PIN (even inside a word), the tokens (plain and URL-encoded) and SDP ice-pwd values blanked out.
export function redact(text, pin, tokens) {
  let out = tokens.flatMap((t) => [t, encodeURIComponent(t)]).reduce((x, t) => x.split(t).join('[token]'), text);
  out = out.split(pin).join('[pin]');
  return out.replace(/(ice-pwd:)[^\s"\\]+/g, '$1[redacted]');
}

// True if the PIN appears alone or next to letters. Ignored: digits of a longer number (a digit directly before or after the PIN),
// a PIN directly after a digit and a point (a float such as 0.<PIN> in a log), and a run of 16 or more hex characters around the PIN
// (a hash such as sha256:...b4821e... in a build log). A point with no digit before it (.<PIN>, pin=.<PIN>, sent.<PIN>) does not hide it.
export function hasPin(text, pin) {
  for (const m of text.matchAll(new RegExp(`(?<!\\d)(?<!\\d\\.)${pin}(?!\\d)`, 'g'))) {
    let a = m.index, b = m.index + pin.length;
    while (a > 0 && /[0-9a-z]/i.test(text[a - 1])) a--;
    while (b < text.length && /[0-9a-z]/i.test(text[b])) b++;
    if (!/^[0-9a-f]{16,}$/i.test(text.slice(a, b))) return true;
  }
  return false;
}
