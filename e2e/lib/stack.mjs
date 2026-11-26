// Reads the running stack from outside the services: the audit log, the memory database, logs and host listeners.
// Never reads .env or any token, except intruderToken (a fixed script reads the key id line and the secret file) and testResetToken (its one file);
// scripts/stack.sh passes the env file and the secret files (.secrets/, decision 0110) to compose itself.
import { execFile, execFileSync, spawnSync } from 'node:child_process';
import { promisify } from 'node:util';
import { existsSync, readdirSync, readFileSync } from 'node:fs';
import { ROOT } from './caller.mjs';

export const STACK = `${ROOT}/results/stack`;
export const SECRETS = process.env.SECRETS_DIR || `${ROOT}/.secrets`;
const PORTS = { tcp: [8800, 9980, 9981, 8711, 3000], udp: [9982] };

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

// Deletes the memory rows of one customer (the suite's own) and returns how many went. `mem` is itself an FTS5 table, so a plain
// DELETE keeps its index consistent. The service holds the database open: 5 s busy timeout, and a lock past it throws.
// Afterwards zero rows of that customer must remain and every other customer's count must be unchanged.
export function clearSuiteMemory(customerId, db = `${STACK}/memory/memory.db`) {
  if (!/^C\d{4}$/.test(customerId)) throw new Error(`not a customer id: ${customerId}`);
  const sql = (q) => execFileSync('sqlite3', ['-cmd', '.timeout 5000', db, q], { encoding: 'utf8', timeout: 30000 }).trim();
  const count = (where) => Number(sql(`SELECT count(*) FROM mem WHERE ${where}`));
  const other = `customer_id <> '${customerId}'`, mine = `customer_id = '${customerId}'`; // the id matched the pattern above
  try {
    const before = { mine: count(mine), other: count(other) };
    sql(`DELETE FROM mem WHERE ${mine}`);
    const after = { mine: count(mine), other: count(other) };
    if (after.mine !== 0 || after.other !== before.other) throw new Error(`memory not cleared cleanly: before ${JSON.stringify(before)}, after ${JSON.stringify(after)}`);
    return before.mine;
  } catch (e) {
    throw new Error(`could not clear memory of ${customerId} (database locked or unreadable?): ${e.message}`);
  }
}

// All container logs plus the tail of Whisper's log, as scripts/stack.sh logs prints them.
export const stackLogs = () => run(`${ROOT}/scripts/stack.sh`, ['logs']);

// The *.log files directly under results/stack, as { name: text }.
export const stackLogFiles = () =>
  Object.fromEntries(readdirSync(STACK).filter((f) => f.endsWith('.log')).map((f) => [f, readFileSync(`${STACK}/${f}`, 'utf8')]));

// Seconds since the epoch when the call-state container last started. The bank is durable now: a restart keeps it.
export const callstateStarted = () => Number(run('podman', ['inspect', '--format', '{{.State.StartedAt.Unix}}', 'synapse-callstate-1']).trim());

// Seconds since the epoch from which the bank's state is known to be seed data: the later of the container's start (a fresh
// database) and the last "bank reset" audit row. `rows` are audit rows; the reset row's ts has one-second resolution.
export const bankSince = (rows, startedAt) => Math.max(startedAt, ...rows.filter((r) => r.action === 'bank reset').map((r) => Date.parse(r.ts) / 1000));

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

// One JWT for identity intruder-<room>: it may join that room only, for 60 s. It is signed with the stack's API secret, which
// only this test process reads (its file, by a fixed script, never printed; the key id is the env file's line): an outsider has no way to get
// such a token, so this stands for a second participant that some other path let into the room.
const INTRUDER = 'import sys, datetime\nfrom livekit import api\n'
  + 'env = dict(l.split("=", 1) for l in open(sys.argv[2]).read().splitlines() if "=" in l)\n'
  + 'g = api.VideoGrants(room_join=True, room=sys.argv[1])\n'
  + 'secret = open(sys.argv[3]).read().removesuffix("\\n")\n'
  + 'print(api.AccessToken(env["LIVEKIT_API_KEY"], secret).with_identity("intruder-" + sys.argv[1])'
  + '.with_ttl(datetime.timedelta(seconds=60)).with_grants(g).to_jwt())';
export const intruderToken = (room) => run(`${ROOT}/.venv/bin/python`, ['-c', INTRUDER, room, `${ROOT}/.env`, `${SECRETS}/livekit/api_secret`]).trim();

// The bank-reset route's credential, from its secret file (one trailing newline dropped). It goes into one request header:
// it is never returned in a message, logged or printed. A missing or empty file: the stack's secrets were never made.
export function testResetToken(file = `${SECRETS}/callstate/test_reset_token`) {
  const v = (existsSync(file) ? readFileSync(file, 'utf8') : '').replace(/\n$/, '');
  if (!v) throw new Error('no test reset token file: run scripts/stack.sh ensure-secrets, then start the stack with scripts/stack.sh up --test');
  return v;
}

// Runs inside an agent container (python is there; nothing is installed): every TCP and UDP socket of its network namespace
// that has a remote end (any state but LISTEN, so attempts and closing connections count too) as "proto ip:port", the addresses of the names the worker legitimately uses and the container's configured resolvers.
export const SOCKETS = 'import json, socket, ipaddress\n'
  + 'def ip(h):\n b = bytes.fromhex(h)\n if len(b) == 4: return str(ipaddress.IPv4Address(b[::-1]))\n'
  + ' a = ipaddress.IPv6Address(b"".join(b[i:i + 4][::-1] for i in range(0, 16, 4)))\n return str(a.ipv4_mapped or a)\n'
  + 'out = []\n'
  + 'for proto in ("tcp", "tcp6", "udp", "udp6"):\n'
  + ' for l in open("/proc/net/" + proto).read().splitlines()[1:]:\n'
  + '  f = l.split()\n  a, p = f[2].split(":")\n'
  + '  if int(p, 16) and f[3] != "0A": out.append(proto[:3] + " " + ip(a) + ":" + str(int(p, 16)))\n'
  + 'names = {}\n'
  + 'for n in ("livekit", "callstate", "memory", "tts", "host.containers.internal", "api.anthropic.com", "langfuse-web"):\n'
  + ' try: names[n] = sorted({r[4][0] for r in socket.getaddrinfo(n, None)})\n except Exception: names[n] = []\n'
  + 'res = [l.split()[1] for l in open("/etc/resolv.conf").read().splitlines() if l.startswith("nameserver")]\n'
  + 'print(json.dumps({"sockets": sorted(set(out)), "names": names, "resolvers": res}))';
export async function agentSockets(container) {
  const { stdout } = await promisify(execFile)('podman', ['exec', container, 'python', '-c', SOCKETS], { encoding: 'utf8', timeout: 30000 });
  return JSON.parse(stdout);
}

// The agent worker's only network destinations, as exact "address:port" pairs once the names are resolved: LiveKit's signalling
// port, call-state, memory, text-to-speech, the host's speech-to-text port, Anthropic on 443 and Langfuse's web port (traces). A name's address on any other
// port is not allowed (the worker reaching the Mac host on a port other than speech-to-text's is a finding).
export const AGENT_DESTINATIONS = { livekit: [9980], callstate: [8800], memory: [8801], tts: [8712], 'host.containers.internal': [8711], 'api.anthropic.com': [443], 'langfuse-web': [3000] };

// Remote ends of `sockets` ("proto ip:port") that are not an allowed address:port pair (`allowed` = { name: [ports] }, addresses from
// `names` = { name: [addresses] }). Not reported: loopback (the worker's own health check and its media on its own loopback),
// DNS to one of the container's own `resolvers` (port 53, other servers are reported), and `stale`: call-state's port at another
// address of the compose network ({ subnet: '10.89.1.0/24', port: 8800 }). That one exists because call-state can be restarted (the dispatch spec restarts workers, a deploy restarts call-state) and a worker
// started earlier still holds a connection to the old address until it next uses it.
// A poll once a second cannot see a connection that opens and closes between two polls.
export function unexpectedDestinations(sockets, names, { allowed = AGENT_DESTINATIONS, resolvers = [], stale = null } = {}) {
  const pairs = new Set(Object.entries(allowed).flatMap(([n, ports]) => (names[n] ?? []).flatMap((ip) => ports.map((p) => `${ip}:${p}`))));
  const inNet = (ip) => {
    if (!stale) return false;
    const [base, bits] = stale.subnet.split('/'), n = (x) => x.split('.').reduce((a, b) => a * 256 + Number(b), 0);
    return /^\d+\.\d+\.\d+\.\d+$/.test(ip) && Math.floor(n(ip) / 2 ** (32 - bits)) === Math.floor(n(base) / 2 ** (32 - bits));
  };
  return sockets.filter((x) => {
    const [, a] = x.split(' '), at = a.lastIndexOf(':'), ip = a.slice(0, at), port = Number(a.slice(at + 1));
    return !(a.startsWith('127.') || ip === '::1' || pairs.has(a) || (port === 53 && resolvers.includes(ip)) || (stale && port === stale.port && inNet(ip)));
  });
}

// The compose network the services share, as `stale` for unexpectedDestinations: its subnet and call-state's port.
export const stackNetwork = () => ({ subnet: run('podman', ['network', 'inspect', 'synapse_offline', '--format', '{{range .Subnets}}{{.Subnet}} {{end}}']).trim().split(' ').find((x) => /^\d+\.\d+\.\d+\.\d+\//.test(x)),
  port: AGENT_DESTINATIONS.callstate[0] });
