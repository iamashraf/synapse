// Live measurement runner: labelled batches for T8 (filler on/off, endpointing fixed/dynamic) and W5 (FLOW_ENGINE direct vs langgraph)
// under a hard spend cap. It never starts, restarts or resets the stack: set the stack env for the batch, then run this.
// Usage: node live-run.mjs --batches filler-before,filler-after [--calls 10] [--slow-s 2] [--cap 20] [--est-call-usd 0.4] [--live]
// Default is a dry run (offline fake driver, no spend). Paid calls need an explicit --live.
// Real calls need load1 <= 4 and are paid: each call is a first-speech.mjs call (about 4 turns of Claude). The spend total persists in ONE file
// ($SYNAPSE_LIVE_SPEND_FILE, absolute; default ~/.config/synapse/live-run/spend.json), locked while a run is going. A missing file refuses unless --init-spend (first run only). Exit: 0 pass, 1 fail, 2 else.
import { execFileSync } from 'node:child_process';
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { loadavg } from 'node:os';
import { fileURLToPath } from 'node:url';
import { BATCHES, fakeDriver, resolveCap, runPlan } from './lib/live-run.mjs';
import { openSpend, spendPath, writeSpend } from './lib/spend-store.mjs';

const ROOT = fileURLToPath(new URL('..', import.meta.url)).replace(/\/$/, ''); // not from lib/caller.mjs: that needs Playwright, and the dry run must not
const OUT = `${ROOT}/results/live-run`;
const arg = (n, d = null) => { const i = process.argv.indexOf(n); return i < 0 ? d : process.argv[i + 1]; };
const flag = (n) => process.argv.includes(n);
const fail = (m) => { console.error(m); process.exit(2); };

const names = (arg('--batches') ?? '').split(',').filter(Boolean), live = flag('--live'), dry = !live;
const bad = names.filter((n) => !BATCHES[n]);
if (!names.length || bad.length) fail(`usage: node live-run.mjs --batches ${Object.keys(BATCHES).join('|')} (comma list) [--calls N] [--slow-s N] [--cap USD] [--est-call-usd N] [--live]${bad.length ? `\nunknown: ${bad}` : ''}`);
if (live && flag('--dry-run')) fail('--live and --dry-run conflict');
let cap; try { cap = resolveCap(arg('--cap') == null ? undefined : Number(arg('--cap')), flag('--allow-cap-above-approved')); } catch (e) { fail(e.message); }

async function liveDriver() {
  const { workerContainers, serviceLogs } = await import('./lib/flow.mjs');
  const keys = [...new Set(Object.values(BATCHES).flatMap((b) => Object.keys(b.env)))];
  return {
    env: async () => { const env = JSON.parse(execFileSync('podman', ['inspect', '--format', '{{json .Config.Env}}', workerContainers()[0]], { encoding: 'utf8', timeout: 30000 }));
      return Object.fromEntries(keys.map((k) => [k, env.find((e) => e.startsWith(`${k}=`))?.slice(k.length + 1)])); },
    async runCall(b, slowS) {
      let stdout; // first-speech exits 1 (fail) or 2 (inconclusive) after a real call: keep its output so the cost is still read; anything else throws and the guard books the estimate
      try { stdout = execFileSync('node', [`${ROOT}/e2e/first-speech.mjs`, '--label', b.side ?? 'after', '--calls', '1', '--slow-s', String(slowS)], { encoding: 'utf8', timeout: 600000, stdio: ['ignore', 'pipe', 'inherit'] }); }
      catch (e) { if (e.status !== 1 && e.status !== 2) throw e; stdout = e.stdout; }
      const out = String(stdout).split('\n').find((l) => l.startsWith('saved '));
      const rep = JSON.parse(readFileSync(out.slice(6).trim(), 'utf8')), callId = rep.rows[0]?.callId;
      const sums = serviceLogs('agent').split('\n').filter((l) => l.includes('"usage_summary"') && l.includes(callId));
      const cost = sums.length ? JSON.parse(sums.at(-1).slice(sums.at(-1).indexOf('{'))).cost_usd : null; // unreadable: the guard books the estimate
      return { callId, rows: rep.rows, costUsd: cost };
    },
  };
}

mkdirSync(OUT, { recursive: true });
// Test seam: offline fakes in live mode (never a real driver, so no podman and no spend).
const fakeKind = process.env.LIVE_RUN_TEST_DRIVER;
const throwing = { ...fakeDriver({ cost: 0.5 }), async runCall() { throw new Error('fake call failed'); } };
let store = null, report;
try {
  if (live) store = openSpend(spendPath(), { init: flag('--init-spend') }); // lock + validated total, before anything is built or called
  for (const sig of ['SIGINT', 'SIGTERM']) process.on(sig, () => { store?.release(); process.exit(130); }); // spend is already persisted (reserved before each call); free the lock
  const driver = dry || fakeKind === 'fake' ? fakeDriver({ cost: 0.05 }) : fakeKind === 'throw' ? throwing : await liveDriver();
  report = await runPlan({ batches: names.map((n) => BATCHES[n]), driver, calls: Number(arg('--calls', 10)), capUsd: cap, spent: store?.spent ?? 0,
    load: dry || fakeKind ? 0 : loadavg()[0], slowS: Number(arg('--slow-s', 2)), estCallUsd: Number(arg('--est-call-usd', 0.4)), onSpend: (usd) => { if (store) writeSpend(spendPath(), usd); } });
} catch (e) { store?.release(); fail(e.message); }
store?.release();
const file = `${OUT}/${dry ? 'dry-' : ''}${new Date().toISOString().replace(/[:.]/g, '-')}.json`;
writeFileSync(file, JSON.stringify({ dryRun: dry, ...report }, null, 1));
console.log(`overall ${report.overall}${report.aborted ? ` (aborted: ${report.aborted.reason} at ${report.aborted.batch}: ${[].concat(report.aborted.detail)})` : ''}; spend ${report.spend.usd.toFixed(2)}/${cap} USD`);
for (const b of Object.values(report.batches)) console.log(`${b.name}: ${b.calls} calls, verdict ${b.verdict.overall}, reply median ${b.summary.replyMedianS?.toFixed(2)}s`);
for (const [g, c] of Object.entries(report.compare)) if (c) console.log(`compare ${g}: ${c.overall}`);
if (report.engineDelta.medianMs != null) console.log(`engine delta ${report.engineDelta.medianMs.toFixed(0)} ms (limit ${report.engineDelta.limitMs}): ${report.engineDelta.status}`);
console.log(`saved ${file}`);
process.exit(({ pass: 0, fail: 1 })[report.overall] ?? 2);
