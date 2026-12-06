// Pure core of the engine parity run (e2e/parity-live.mjs): the five scripted scenarios, reading a call's evidence, comparing two engines.
// No I/O here. Hard differences (flow steps, tool calls, holds, hangs) are what the report calls a mismatch; model wording and latency are reported, not gated, except the engine reply-delay limit.
import { ENGINE_LIMIT_MS } from './live-run.mjs';
import { okUsd } from './spend-store.mjs';

export const CAP_USD = 2; // the owner's cap for the whole parity run (10 calls)
export const EST_CALL_USD = 0.2; // 11 spoken turns a pass, 22 in all: tight at about 0.1 per turn, so the guard may cut the last calls (inconclusive)
const LOST = 'Hi, I lost my debit card.', FREEZE = 'Please freeze my debit card.';
// turn: [kind, caller line]; 'verify' is the keypad (the caller's details are never spoken); a model reply is not scripted, so a run only compares what each engine did.
export const SCENARIOS = {
  content: [['content', 'What can you help me with today?']],
  'verified-tool': [['verify'], ['tool', 'Am I verified yet?']],
  handoff: [['verify'], ['handoff', LOST]],
  'freeze-yes-back': [['handoff', LOST], ['verify'], ['freeze', FREEZE], ['confirm', 'Yes, freeze it.'], ['back', 'Thanks, take me back to the main menu.'], ['resume', 'What can you help me with today?']],
  'freeze-no': [['handoff', LOST], ['verify'], ['freeze', FREEZE], ['confirm', 'No, do not freeze it.']],
};

// Worker log lines "call <id>: flow <flow>@<ver> step <step> event <event> via <how>" for one call, in order. Never the caller's words.
// `via` is letters only: stack.sh wraps a log line in JSON, and a trailing quote must not become part of it
const FLOW_LINE = /call (\S+): flow (\S+) step (\S+) event (\S+) via ([a-z_]+)/;
export function flowPath(logLines, callId) {
  return logLines.flatMap((l) => { const m = l.match(FLOW_LINE); return m && m[1] === callId ? [{ step: m[3], event: m[4], via: m[5] }] : []; });
}
// Audit rows of a call as [action, outcome] in order: the tool calls call-state saw, the same whichever engine drove the worker.
export const toolActions = (rows, callId) => rows.filter((r) => r.call_id === callId && r.action && r.outcome && !['flow_store'].includes(r.action)).map((r) => [r.action, r.outcome]);

const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const med = (xs) => { const s = xs.filter(Number.isFinite).sort((a, b) => a - b); return s.length ? (s.length % 2 ? s[(s.length - 1) / 2] : (s[s.length / 2 - 1] + s[s.length / 2]) / 2) : null; };
const norm = (t) => t.toLowerCase().replace(/\s+/g, ' ').trim();

// a, b: { scenario: record }, each record { flow: [{step,event,via}], tools: [[action,outcome]], said: [text], turns: [{kind, gapS, hang}], costUsd }.
export function compareRuns(a, b, limitMs = ENGINE_LIMIT_MS) {
  const scenarios = {};
  for (const name of Object.keys(SCENARIOS)) {
    const x = a[name], y = b[name];
    if (!x || !y) { scenarios[name] = { status: 'missing', hard: [], notes: [`no ${!x ? 'direct' : 'langgraph'} call`] }; continue; }
    const notes = [], hard = [];
    const path = (r) => r.flow.filter((f) => f.via !== 'hold').map((f) => `${f.step}:${f.event}`);
    if (!same(path(x), path(y))) hard.push(`flow steps differ: direct ${path(x).join(' > ')} | langgraph ${path(y).join(' > ')}`);
    if (!same(x.tools, y.tools)) hard.push(`tool calls differ: direct ${JSON.stringify(x.tools)} | langgraph ${JSON.stringify(y.tools)}`);
    for (const [who, r] of [['direct', x], ['langgraph', y]]) {
      if (r.flow.some((f) => f.via === 'hold')) hard.push(`${who} held the call (graph or agent mismatch)`);
      if (r.turns.some((t) => t.hang)) hard.push(`${who} had a turn with no reply`);
    }
    if (!same(x.said.map(norm), y.said.map(norm))) notes.push(`agent wording differs (${x.said.length} vs ${y.said.length} lines): model text, compare by eye`);
    scenarios[name] = { status: hard.length ? 'mismatch' : 'match', hard, notes };
  }
  const gaps = (r) => Object.values(r).flatMap((c) => c.turns.map((t) => t.gapS));
  const dm = med(gaps(a)), lm = med(gaps(b));
  const deltaMs = dm != null && lm != null ? (lm - dm) * 1000 : null;
  const latency = { directMedianS: dm, langgraphMedianS: lm, deltaMs, limitMs, status: deltaMs == null ? 'inconclusive' : deltaMs <= limitMs ? 'ok' : 'over' };
  const spend = [a, b].flatMap((r) => Object.values(r)).reduce((s, c) => s + (okUsd(c.costUsd) ? c.costUsd : EST_CALL_USD), 0);
  const bad = Object.values(scenarios).some((s) => s.status !== 'match');
  return { overall: bad || latency.status === 'over' ? 'fail' : latency.status === 'inconclusive' ? 'inconclusive' : 'pass', scenarios, latency, spendUsd: spend };
}

export function reportMd(r, when = new Date().toISOString()) {
  const L = [`# Engine parity: direct vs langgraph (${when})`, '', `Overall: **${r.overall}**. Spend ${r.spendUsd.toFixed(2)} of ${CAP_USD} USD.`, '', '| scenario | result | notes |', '|---|---|---|'];
  for (const [n, s] of Object.entries(r.scenarios)) L.push(`| ${n} | ${s.status} | ${[...s.hard, ...s.notes].join('; ') || '-'} |`);
  const l = r.latency, f = (x) => (x == null ? '-' : x.toFixed(2));
  L.push('', `Reply delay (first audio after the caller's line, median of all turns): direct ${f(l.directMedianS)} s, langgraph ${f(l.langgraphMedianS)} s, delta ${l.deltaMs == null ? '-' : l.deltaMs.toFixed(0)} ms (limit ${l.limitMs} ms): ${l.status}.`);
  return L.join('\n') + '\n';
}

// Spend guard for one engine pass: stops before a call that would pass the cap. spentBefore: this run's earlier pass (the other engine).
export function guard({ spent, capUsd = CAP_USD, est = EST_CALL_USD }) {
  if (![spent, capUsd, est].every(okUsd) || !(capUsd > 0) || !(est > 0)) throw new Error(`spent, cap and estimate must be finite numbers >= 0: ${[spent, capUsd, est]}`);
  return { ok: spent + est <= capUsd, spent, est };
}

// Offline driver for the self-test and the default dry run: the same calls whatever the engine, no stack, no spend.
export function fakeParityDriver({ cost = 0.1, gap = 1, differ = null } = {}) {
  return async (name, engine) => ({ callId: `fake-${name}-${engine}`, costUsd: cost,
    flow: [{ step: 'front', event: 'start', via: 'start' }, ...(SCENARIOS[name].length > 1 ? [{ step: 'lost_card', event: 'handoff_lost_card', via: 'observed' }] : [])].slice(0, differ === name && engine === 'langgraph' ? 1 : 2),
    tools: [['caller_joined', 'allowed']], said: ['Hello.'], turns: SCENARIOS[name].filter((t) => t[0] !== 'verify').map(([kind]) => ({ kind, gapS: gap, hang: false })) });
}
