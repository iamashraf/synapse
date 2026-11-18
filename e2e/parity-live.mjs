// Engine parity run: five scripted spoken calls on the engine the stack is running (FLOW_ENGINE direct or langgraph), then a report that compares both passes.
// Usage: node parity-live.mjs --engine direct|langgraph [--live]     (run it once per engine, flipping the agent's FLOW_ENGINE between the passes)
//        node parity-live.mjs --report results/parity/direct.json results/parity/langgraph.json
// Default is a dry run (offline fake driver, no stack, no spend). Paid calls need --live: 5 calls per engine, each a few Claude turns, 2 USD cap for both passes.
// It never starts, restarts or resets the stack's services (it does reset the bank, as first-speech.mjs does). Exit: 0 pass, 1 mismatch, 2 setup error or inconclusive.
import { execFileSync } from 'node:child_process';
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { loadavg } from 'node:os';
import { fileURLToPath } from 'node:url';
import { CAP_USD, EST_CALL_USD, SCENARIOS, compareRuns, fakeParityDriver, flowPath, guard, reportMd, toolActions } from './lib/parity.mjs';

const ROOT = fileURLToPath(new URL('..', import.meta.url)).replace(/\/$/, '');
const OUT = `${ROOT}/results/parity`;
const arg = (n, d = null) => { const i = process.argv.indexOf(n); return i < 0 ? d : process.argv[i + 1]; };
const fail = (m) => { console.error(m); process.exit(2); };

if (process.argv.includes('--report')) {
  const [fa, fb] = process.argv.slice(process.argv.indexOf('--report') + 1);
  const [a, b] = [fa, fb].map((f) => JSON.parse(readFileSync(f, 'utf8')));
  if (a.engine !== 'direct' || b.engine !== 'langgraph') fail('--report takes the direct run first, then the langgraph run');
  const r = compareRuns(a.calls, b.calls);
  const file = `${OUT}/report-${new Date().toISOString().replace(/[:.]/g, '-')}.md`;
  mkdirSync(OUT, { recursive: true });
  writeFileSync(file, reportMd(r));
  console.log(reportMd(r) + `saved ${file}`);
  process.exit({ pass: 0, fail: 1 }[r.overall] ?? 2);
}

const engine = arg('--engine'), live = process.argv.includes('--live');
if (!['direct', 'langgraph'].includes(engine)) fail('usage: node parity-live.mjs --engine direct|langgraph [--live] | --report direct.json langgraph.json');
let spentBefore = 0;
if (live && engine === 'langgraph') { // the cap is for both passes: the first pass's spend is read, never typed
  try { spentBefore = JSON.parse(readFileSync(`${OUT}/direct.json`, 'utf8')).spendUsd; } catch (e) { fail(`the direct pass must run first (${OUT}/direct.json unreadable: ${e.code ?? e.message})`); }
  if (!Number.isFinite(spentBefore) || spentBefore < 0) fail('direct.json has an invalid spendUsd');
}

async function liveDriver() {
  const { openCall, say, speechBounds, state, synth, waitQuiet } = await import('./lib/caller.mjs');
  const { clearSuiteMemory, audit } = await import('./lib/stack.mjs');
  const { creds, endUnended, keypadVerify, resetBank, serviceLogs, stackStatus, workerContainers } = await import('./lib/flow.mjs');
  const s = stackStatus();
  if (!s.ok) throw new Error(`the stack is not up\n${s.text}`);
  const env = JSON.parse(execFileSync('podman', ['inspect', '--format', '{{json .Config.Env}}', workerContainers()[0]], { encoding: 'utf8', timeout: 30000 }));
  const have = env.find((e) => e.startsWith('FLOW_ENGINE='))?.slice(12) ?? 'direct';
  if (have !== engine) throw new Error(`the agent runs FLOW_ENGINE=${have}, this pass is ${engine}: recreate the agent service with FLOW_ENGINE=${engine} first`);
  const wavs = {}, c = creds('C1002');
  const wav = (t) => (wavs[t] ??= synth(t));
  return async (name) => {
    await resetBank(); clearSuiteMemory('C1002'); // each call starts from the same bank, so the two engines meet the same cards
    const call = await openCall(), callId = call.call.call_id, turns = [], t0 = Date.now();
    try {
      const { page } = call;
      await waitQuiet(page, 0, [], 30000);
      for (const [kind, line] of SCENARIOS[name]) {
        if (kind === 'verify') { if (!(await keypadVerify(page, c)).verified) throw new Error('keypad verify failed'); continue; }
        const w = wav(line), b = speechBounds(w), t = await say(page, w), end = t.start + b.offsetMs;
        let gapS = null, hang = false;
        try {
          const h = await page.waitForFunction((e) => window.__synapse.audio.find(([x, st]) => st === 'on' && x > e)?.[0] ?? false, end, { timeout: 12000, polling: 50 });
          gapS = ((await h.jsonValue()) - end) / 1000;
          await waitQuiet(page, t.start);
        } catch { hang = true; }
        turns.push({ kind, gapS, hang });
        if (hang) break;
      }
      const said = (await state(page)).lines.filter(([, who]) => who !== 'caller').map(([, , x]) => x);
      const logs = serviceLogs('agent').split('\n');
      const sums = logs.filter((l) => l.includes('"usage_summary"') && l.includes(callId));
      const cost = sums.length ? JSON.parse(sums.at(-1).slice(sums.at(-1).indexOf('{'))).cost_usd : null; // unreadable: booked at the estimate
      return { callId, costUsd: cost, flow: flowPath(logs, callId), tools: toolActions(audit(), callId), said: [...new Set(said)], turns, seconds: (Date.now() - t0) / 1000 };
    } finally {
      await call.context.close();
      await endUnended([call.call]);
    }
  };
}

let driver;
try {
  if (live && loadavg()[0] > 4) throw new Error(`host load ${loadavg()[0].toFixed(1)} is above 4: refusing to start`);
  driver = live ? await liveDriver() : fakeParityDriver();
} catch (e) { fail(e.message); }

const calls = {}, errors = [];
let spent = spentBefore, est = EST_CALL_USD, aborted = null;
for (const name of Object.keys(SCENARIOS)) {
  if (!guard({ spent, est }).ok) { aborted = `spend cap: ${spent.toFixed(2)} spent + ${est.toFixed(2)} estimate would pass ${CAP_USD}`; break; }
  try {
    const r = await driver(name, engine);
    const cost = Number.isFinite(r.costUsd) && r.costUsd >= 0 ? r.costUsd : est; // fails closed: an unreadable cost books the estimate
    spent += cost; est = Math.max(est, cost);
    calls[name] = r;
    console.log(`${name}: ${r.turns.length} turns, ${r.tools.length} audit rows, ${r.flow.length} flow moves, cost ${cost.toFixed(3)} USD`);
  } catch (e) { spent += est; errors.push(`${name}: ${e.message}`); } // a failed call may still have spent
}
mkdirSync(OUT, { recursive: true });
const file = `${OUT}/${live ? '' : 'dry-'}${engine}.json`;
writeFileSync(file, JSON.stringify({ engine, live, startedUtc: new Date().toISOString(), aborted, errors, spendUsd: spent - spentBefore, calls }, null, 1));
console.log(`engine ${engine}: ${Object.keys(calls).length}/5 calls, spend ${(spent - spentBefore).toFixed(2)} USD (running total ${spent.toFixed(2)}/${CAP_USD})${aborted ? `; aborted: ${aborted}` : ''}${errors.length ? `; errors: ${errors.join('; ')}` : ''}\nsaved ${file}`);
process.exit(aborted || errors.length ? 2 : 0);
