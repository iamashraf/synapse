// Pure rules of the first-speech measurement (e2e/first-speech.mjs). Times are in seconds. No I/O.

export const THRESHOLDS = {
  greeting: { p50: 1.0, p95: 1.5, minTurns: 1 },
  content: { p50: 1.5, p95: 2.5, minTurns: 20 },
  tool: { p50: 2.5, p95: 4.0, minTurns: 8 },
  slow: { fillerAllowS: 1.2 }, // the slow-tool turn is gated like `tool` plus this much: one filler line may delay the answer, never more
  hangS: 8, // a turn with no agent audio within this many seconds is a hang
  maxLoad: 4, // a 1-minute load average above this makes every latency check inconclusive
};

// Nearest rank over a sorted list; p is 0 to 100.
export const percentile = (sorted, p) => (sorted.length ? sorted[Math.max(0, Math.ceil((p / 100) * sorted.length) - 1)] : null);

// One turn's agent audio. edges: [[ms, 'on'|'off']] of the agent's audio; endMs: when the caller stopped. gapS is the first agent
// audio, a filler included. When slowS is set the turn calls a tool that answers slowS late (TEST_READ_DELAY), so any audio that
// starts before endMs + slowS is a filler and the answer is the first audio at or after it: answerGap is that, filler excluded.
// A filler is never counted as a first-speech win: gate and compare on answerGap, not gapS.
export function splitTurn(edges, endMs, slowS = null) {
  const ons = edges.filter(([x, s]) => s === 'on' && x > endMs).map(([x]) => x);
  const gapS = ons.length ? (ons[0] - endMs) / 1000 : null;
  if (slowS == null) return { gapS, answerGap: gapS, fillerFired: false };
  const cut = endMs + slowS * 1000, answer = ons.find((x) => x >= cut);
  return { gapS, answerGap: answer == null ? null : (answer - endMs) / 1000, fillerFired: ons.length > 0 && ons[0] < cut };
}

export function summarize(values) {
  const s = [...values].sort((a, b) => a - b);
  return { n: s.length, p50: percentile(s, 50), p95: percentile(s, 95), max: s.length ? s.at(-1) : null };
}

// measures: { greeting: [s], content: [s], tool: [s], slow: [s overhead = answerGap - slowS, filler excluded], hangs: n, cutIns: n }
export function verdict(measures, { load, thresholds = THRESHOLDS } = {}) {
  const busy = load > thresholds.maxLoad;
  const checks = [];
  const slow = { ...thresholds.tool, p50: thresholds.tool.p50 + thresholds.slow.fillerAllowS, p95: thresholds.tool.p95 + thresholds.slow.fillerAllowS };
  for (const kind of ['greeting', 'content', 'tool', ...((measures.slow ?? []).length ? ['slow'] : [])]) {
    const t = kind === 'slow' ? slow : thresholds[kind], sum = summarize(measures[kind] ?? []);
    for (const q of ['p50', 'p95']) {
      const status = busy || sum.n < t.minTurns ? 'inconclusive' : sum[q] <= t[q] ? 'pass' : 'fail';
      checks.push({ name: `${kind} ${q}`, value: sum[q], limit: t[q], status });
    }
  }
  checks.push({ name: 'hang', value: measures.hangs, limit: 0, status: measures.hangs > 0 ? 'fail' : 'pass' });
  checks.push({ name: 'cut-ins', value: measures.cutIns, limit: 0, status: measures.cutIns > 0 ? 'fail' : 'pass' });
  return { checks, overall: overall(checks) };
}

const overall = (checks) => (checks.some((c) => c.status === 'fail') ? 'fail' : checks.some((c) => c.status === 'inconclusive') ? 'inconclusive' : 'pass');

// before, after: { content: { p50 }, slow: { p50 }, cutIns }, the summary a run saves. `slow` (the answer after a late tool, filler
// excluded) may be worse by one filler line at most; runs saved without it are inconclusive on that check.
export function compare(before, after, { fillerAllowS = THRESHOLDS.slow.fillerAllowS } = {}) {
  const known = before.content.p50 != null && after.content.p50 != null;
  const slowKnown = before.slow?.p50 != null && after.slow?.p50 != null;
  const checks = [
    ...(before.slow || after.slow ? [{ name: 'slow answerGap p50', value: after.slow?.p50 ?? null, limit: slowKnown ? before.slow.p50 + fillerAllowS : null,
      status: !slowKnown ? 'inconclusive' : after.slow.p50 > before.slow.p50 + fillerAllowS ? 'fail' : 'pass' }] : []),
    { name: 'cut-ins', value: after.cutIns, limit: before.cutIns, status: after.cutIns > before.cutIns ? 'fail' : 'pass' },
    { name: 'content p50', value: after.content.p50, limit: before.content.p50, status: !known ? 'inconclusive' : after.content.p50 > before.content.p50 ? 'fail' : 'pass' },
  ];
  return { checks, overall: overall(checks) };
}
