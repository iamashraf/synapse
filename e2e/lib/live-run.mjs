// Pure core of the live-run runner (e2e/live-run.mjs): labelled batches, hard spend guard, load precheck, report. No I/O here.
import { THRESHOLDS, compare, summarize, verdict } from './first-speech.mjs';
import { okUsd } from './spend-store.mjs';

export const APPROVED_CAP_USD = 20;
export const ENGINE_LIMIT_MS = 50; // W5: langgraph median reply delay may exceed direct by this much at most

// Each batch names the stack env it must run under; the runner checks it and never changes the stack.
export const BATCHES = {
  'filler-before': { name: 'filler-before', group: 'filler', side: 'before', env: { SPEECH_FILLER_VARIANTS: '0' } },
  'filler-after': { name: 'filler-after', group: 'filler', side: 'after', env: { SPEECH_FILLER_VARIANTS: '1' } },
  'endpoint-fixed': { name: 'endpoint-fixed', group: 'endpointing', side: 'before', env: { SPEECH_ENDPOINTING: 'fixed' } },
  'endpoint-dynamic': { name: 'endpoint-dynamic', group: 'endpointing', side: 'after', env: { SPEECH_ENDPOINTING: 'dynamic' } },
  'engine-direct': { name: 'engine-direct', group: 'engine', engine: 'direct', env: { FLOW_ENGINE: 'direct' } },
  'engine-langgraph': { name: 'engine-langgraph', group: 'engine', engine: 'langgraph', env: { FLOW_ENGINE: 'langgraph' } },
};

export function resolveCap(requested, allowAbove) {
  if (requested == null) return APPROVED_CAP_USD;
  if (!okUsd(requested) || !(requested > 0)) throw new Error('cap must be a positive number of USD');
  if (requested > APPROVED_CAP_USD && !allowAbove) throw new Error(`cap ${requested} is above the approved ${APPROVED_CAP_USD} USD: pass --allow-cap-above-approved`);
  return requested;
}

// Only these fields of a turn row reach the report: timings and flags, never words.
const ROW_KEYS = ['turn', 'gapS', 'answerGap', 'fillerFired', 'hang', 'cutIn'];
const clean = (r) => Object.fromEntries(ROW_KEYS.filter((k) => k in r).map((k) => [k, r[k]]));
const median = (xs) => summarize(xs).p50;

function summarizeBatch(calls, slowS, load) {
  const rows = calls.flatMap((c) => c.rows);
  const gaps = (kinds) => rows.filter((r) => kinds.includes(r.turn) && r.gapS != null).map((r) => r.gapS);
  const slowRows = rows.filter((r) => r.turn === 'slow' && r.answerGap != null);
  const measures = { greeting: gaps(['greeting']), content: gaps(['content', 'yesno']), tool: gaps(['tool']), slow: slowRows.map((r) => r.answerGap - slowS),
    hangs: rows.filter((r) => r.hang).length, cutIns: rows.filter((r) => r.turn === 'paused' && r.cutIn).length };
  const summary = { greeting: summarize(measures.greeting), content: summarize(measures.content), tool: summarize(measures.tool), paused: summarize(gaps(['paused'])),
    slow: summarize(slowRows.map((r) => r.answerGap)), slowOverhead: summarize(measures.slow), hangs: measures.hangs, cutIns: measures.cutIns,
    fillerFired: slowRows.length ? slowRows.filter((r) => r.fillerFired).length / slowRows.length : null, replyMedianS: median([...measures.content, ...measures.tool]) };
  return { calls: calls.length, summary, verdict: verdict(measures, { load }), rows: calls.map((c) => ({ callId: c.callId, rows: c.rows.map(clean) })) };
}

function engineDelta(direct, lg, busy) {
  const d = direct?.summary.replyMedianS, l = lg?.summary.replyMedianS;
  if (d == null || l == null) return { medianMs: null, limitMs: ENGINE_LIMIT_MS, status: 'inconclusive' };
  const medianMs = (l - d) * 1000;
  return { directMedianMs: d * 1000, langgraphMedianMs: l * 1000, medianMs, limitMs: ENGINE_LIMIT_MS, status: busy ? 'inconclusive' : medianMs <= ENGINE_LIMIT_MS ? 'pass' : 'fail' };
}

// batches: BATCHES entries. driver: { env(batch) -> stack env, runCall(batch, slowS) -> { callId, rows, costUsd|null } }.
// The guard checks spent + estimate before EVERY call; the estimate is the dearest call seen so far (or estCallUsd), and a call
// whose cost the driver cannot read is booked at that estimate. onSpend(usd) lets the CLI persist the running total.
export async function runPlan({ batches, driver, calls = 10, capUsd = APPROVED_CAP_USD, spent = 0, load, maxLoad = THRESHOLDS.maxLoad, slowS = 2, estCallUsd = 0.4, onSpend = () => {} }) {
  if (!okUsd(spent) || !okUsd(capUsd) || !okUsd(estCallUsd) || !(estCallUsd > 0) || !(capUsd > 0)) throw new Error(`spent, cap and estimate must be finite numbers >= 0 (cap and estimate > 0): ${[spent, capUsd, estCallUsd]}`);
  if (!(load <= maxLoad)) throw new Error(`host load ${load} is above ${maxLoad}: refusing to start`);
  let total = spent, est = estCallUsd, aborted = null;
  const results = {};
  outer: for (const b of batches) {
    const have = await driver.env(b);
    const bad = Object.entries(b.env).filter(([k, v]) => have[k] !== v);
    if (bad.length) { aborted = { reason: 'env-mismatch', batch: b.name, detail: bad.map(([k, v]) => `${k} is ${have[k] ?? 'unset'}, batch needs ${v}`) }; break; }
    const done = [];
    for (let i = 0; i < calls; i++) {
      if (total + est > capUsd) { aborted = { reason: 'spend-cap', batch: b.name, call: i + 1, detail: `${total.toFixed(2)} spent + ${est.toFixed(2)} estimate would pass ${capUsd}` }; results[b.name] = done; break outer; }
      onSpend(total + est); // reserve before the call: a kill mid-call keeps the estimate booked
      let c;
      try { c = await driver.runCall(b, slowS); } catch (e) { total += est; onSpend(total); throw e; } // any failure still spent a call
      const bad = c.costUsd != null && !okUsd(c.costUsd); // unreadable (null) books the estimate; a present but invalid cost also stops the run
      const cost = okUsd(c.costUsd) ? c.costUsd : est;
      total += cost; est = Math.max(est, cost); onSpend(total);
      done.push(c);
      if (bad) { aborted = { reason: 'bad-cost', batch: b.name, call: i + 1, detail: `call cost ${String(c.costUsd)} is not a finite number >= 0; booked the estimate` }; results[b.name] = done; break outer; }
    }
    results[b.name] = done;
  }
  const out = {};
  for (const b of batches) if (results[b.name]?.length) out[b.name] = { ...b, ...summarizeBatch(results[b.name], slowS, load) };
  const pair = (g) => { const x = Object.values(out).filter((b) => b.group === g); const a = x.find((b) => b.side === 'before'), z = x.find((b) => b.side === 'after'); return a && z ? compare(a.summary, z.summary) : null; };
  const compareOut = { filler: pair('filler'), endpointing: pair('endpointing') };
  const delta = engineDelta(out['engine-direct'], out['engine-langgraph'], load > maxLoad);
  const statuses = [...Object.values(out).map((b) => b.verdict.overall), ...Object.values(compareOut).filter(Boolean).map((c) => c.overall), ...(delta.medianMs == null && !batches.some((b) => b.group === 'engine') ? [] : [delta.status])];
  const overall = aborted || statuses.includes('inconclusive') ? (statuses.includes('fail') ? 'fail' : 'inconclusive') : statuses.includes('fail') ? 'fail' : 'pass';
  return { overall, aborted, spend: { usd: total, capUsd, estCallUsd: est }, load1m: load, calls, batches: out, compare: compareOut, engineDelta: delta };
}

// Offline driver: deterministic timings, no stack, no spend. gap(batch) gives the content/tool gap in seconds.
export function fakeDriver({ cost = 0.3, gap = () => 1.0, env = null, leakText = false } = {}) {
  let started = 0;
  return {
    get started() { return started; },
    env: async (b) => env ?? b.env,
    async runCall(b, slowS) {
      started++;
      const g = gap(b), mk = (turn, x) => ({ turn, gapS: x, answerGap: x, fillerFired: false, hang: false, cutIn: false, ...(leakText ? { text: 'SECRET-CALLER-WORDS' } : {}) });
      return { callId: `fake-${started}`, costUsd: cost, rows: [mk('greeting', 0.8), mk('content', g), mk('yesno', g), mk('tool', g), mk('paused', g), { ...mk('slow', g + slowS), fillerFired: true }] };
    },
  };
}
