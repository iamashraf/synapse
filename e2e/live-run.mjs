// Live measurement runner: labelled batches for T8 (filler on/off, endpointing fixed/dynamic) and W5 (FLOW_ENGINE direct vs langgraph)
// under a hard spend cap. It never starts, restarts or resets the stack: set the stack env for the batch, then run this.
// Usage: node live-run.mjs --batches filler-before,filler-after [--calls 10] [--slow-s 2] [--cap 8] [--est-call-usd 0.4] [--dry-run]
// Real calls need load1 <= 4 and are paid: each call is a first-speech.mjs call (about 4 turns of Claude). The spend total persists in
// results/live-run/spend.json, so the cap holds across runs; delete that file only with the owner's say. Exit: 0 pass, 1 fail, 2 else.
import { execFileSync } from 'node:child_process';
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { loadavg } from 'node:os';
import { fileURLToPath } from 'node:url';
import { BATCHES, fakeDriver, resolveCap, runPlan } from './lib/live-run.mjs';

const ROOT = fileURLToPath(new URL('..', import.meta.url)).replace(/\/$/, ''); // not from lib/caller.mjs: that needs Playwright, and the dry run must not
const OUT = `${ROOT}/results/live-run`, SPEND = `${OUT}/spend.json`;
const arg = (n, d = null) => { const i = process.argv.indexOf(n); return i < 0 ? d : process.argv[i + 1]; };
const flag = (n) => process.argv.includes(n);
const fail = (m) => { console.error(m); process.exit(2); };

const names = (arg('--batches') ?? '').split(',').filter(Boolean), dry = flag('--dry-run');
const bad = names.filter((n) => !BATCHES[n]);
if (!names.length || bad.length) fail(`usage: node live-run.mjs --batches ${Object.keys(BATCHES).join('|')} (comma list) [--calls N] [--slow-s N] [--cap USD] [--est-call-usd N] [--dry-run]${bad.length ? `\nunknown: ${bad}` : ''}`);
let cap; try { cap = resolveCap(arg('--cap') == null ? undefined : Number(arg('--cap')), flag('--allow-cap-above-approved')); } catch (e) { fail(e.message); }

async function liveDriver() {
  const { workerContainers, serviceLogs } = await import('./lib/flow.mjs');
  const keys = [...new Set(Object.values(BATCHES).flatMap((b) => Object.keys(b.env)))];
  return {
    env: async () => { const env = JSON.parse(execFileSync('podman', ['inspect', '--format', '{{json .Config.Env}}', workerContainers()[0]], { encoding: 'utf8', timeout: 30000 }));
      return Object.fromEntries(keys.map((k) => [k, env.find((e) => e.startsWith(`${k}=`))?.slice(k.length + 1)])); },
    async runCall(b, slowS) {
      const out = execFileSync('node', [`${ROOT}/e2e/first-speech.mjs`, '--label', b.side ?? 'after', '--calls', '1', '--slow-s', String(slowS)], { encoding: 'utf8', timeout: 600000, stdio: ['ignore', 'pipe', 'inherit'] }
      ).toString().split('\n').find((l) => l.startsWith('saved '));
      const rep = JSON.parse(readFileSync(out.slice(6).trim(), 'utf8')), callId = rep.rows[0]?.callId;
      const sums = serviceLogs('agent').split('\n').filter((l) => l.includes('"usage_summary"') && l.includes(callId));
      const cost = sums.length ? JSON.parse(sums.at(-1).slice(sums.at(-1).indexOf('{'))).cost_usd : null; // unreadable: the guard books the estimate
      return { callId, rows: rep.rows, costUsd: cost };
    },
  };
}

mkdirSync(OUT, { recursive: true });
const spent = dry || !existsSync(SPEND) ? 0 : JSON.parse(readFileSync(SPEND, 'utf8')).usd;
let report;
try {
  report = await runPlan({ batches: names.map((n) => BATCHES[n]), driver: dry ? fakeDriver({ cost: 0.05 }) : await liveDriver(), calls: Number(arg('--calls', 10)), capUsd: cap, spent,
    load: dry ? 0 : loadavg()[0], slowS: Number(arg('--slow-s', 2)), estCallUsd: Number(arg('--est-call-usd', 0.4)), onSpend: (usd) => { if (!dry) writeFileSync(SPEND, JSON.stringify({ usd })); } });
} catch (e) { fail(e.message); }
const file = `${OUT}/${dry ? 'dry-' : ''}${new Date().toISOString().replace(/[:.]/g, '-')}.json`;
writeFileSync(file, JSON.stringify({ dryRun: dry, ...report }, null, 1));
console.log(`overall ${report.overall}${report.aborted ? ` (aborted: ${report.aborted.reason} at ${report.aborted.batch}: ${[].concat(report.aborted.detail)})` : ''}; spend ${report.spend.usd.toFixed(2)}/${cap} USD`);
for (const b of Object.values(report.batches)) console.log(`${b.name}: ${b.calls} calls, verdict ${b.verdict.overall}, reply median ${b.summary.replyMedianS?.toFixed(2)}s`);
for (const [g, c] of Object.entries(report.compare)) if (c) console.log(`compare ${g}: ${c.overall}`);
if (report.engineDelta.medianMs != null) console.log(`engine delta ${report.engineDelta.medianMs.toFixed(0)} ms (limit ${report.engineDelta.limitMs}): ${report.engineDelta.status}`);
console.log(`saved ${file}`);
process.exit(({ pass: 0, fail: 1 })[report.overall] ?? 2);
