// Reads the running stack from outside the services: the audit log, the memory database, logs and host listeners.
// Never reads .env or any token; scripts/stack.sh passes the env file to compose itself.
import { execFileSync } from 'node:child_process';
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

const lsof = (args) => {
  try { return run('lsof', ['-nP', ...args]).trim().split('\n').slice(1).filter(Boolean); } catch { return []; } // exit 1: nothing found
};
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
  let gvproxy = [];
  try { gvproxy = run('pgrep', ['-x', 'gvproxy']).trim().split('\n'); } catch {} // exit 1: no gvproxy
  const pids = [...gvproxy, readFileSync(`${STACK}/stt.pid`, 'utf8').trim()].filter(Boolean);
  return [...new Set([...onPorts, ...offLoopbackSockets(pids)])];
}

// Listening sockets on the stack's ports, any address (for the report).
export const stackListeners = () => [...lsof([`-iTCP:${PORTS.tcp.join(',')}`, '-sTCP:LISTEN']), ...lsof([`-iUDP:${PORTS.udp.join(',')}`])];
