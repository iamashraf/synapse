// Pure rules of the first-speech measurement (e2e/first-speech.mjs). Times are in seconds. No I/O.

export const THRESHOLDS = {
  greeting: { p50: 1.0, p95: 1.5, minTurns: 1 },
  content: { p50: 1.5, p95: 2.5, minTurns: 20 },
  tool: { p50: 2.5, p95: 4.0, minTurns: 8 },
  hangS: 8, // a turn with no agent audio within this many seconds is a hang
  maxLoad: 4, // a 1-minute load average above this makes every latency check inconclusive
};

// Nearest rank over a sorted list; p is 0 to 100.
export const percentile = (sorted, p) => (sorted.length ? sorted[Math.max(0, Math.ceil((p / 100) * sorted.length) - 1)] : null);

export function summarize(values) {
  const s = [...values].sort((a, b) => a - b);
  return { n: s.length, p50: percentile(s, 50), p95: percentile(s, 95), max: s.length ? s.at(-1) : null };
}

// measures: { greeting: [s], content: [s], tool: [s], hangs: n, cutIns: n }
export function verdict(measures, { load, thresholds = THRESHOLDS } = {}) {
  const busy = load > thresholds.maxLoad;
  const checks = [];
  for (const kind of ['greeting', 'content', 'tool']) {
    const t = thresholds[kind], sum = summarize(measures[kind] ?? []);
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

// before, after: { content: { p50 }, cutIns }, the summary a run saves.
export function compare(before, after) {
  const known = before.content.p50 != null && after.content.p50 != null;
  const checks = [
    { name: 'cut-ins', value: after.cutIns, limit: before.cutIns, status: after.cutIns > before.cutIns ? 'fail' : 'pass' },
    { name: 'content p50', value: after.content.p50, limit: before.content.p50, status: !known ? 'inconclusive' : after.content.p50 > before.content.p50 ? 'fail' : 'pass' },
  ];
  return { checks, overall: overall(checks) };
}
