const role = (name: string, calls: number, cost: number | null, input: number, cacheRead: number, output: number) => ({
  role: name, requests: calls * 2, input, cache_read: cacheRead, cache_creation: cacheRead > 0 ? 400 : 0, output, cost_usd: cost, priced: cost !== null, calls,
  hit_rate: cacheRead > 0 ? cacheRead / (input + cacheRead + 400) : 0,
});

/** The fixture days end at the pinned "now" (13 Nov 2026), oldest first, `n` of them. */
export function fixtureDays(n: number, now = Date.UTC(2026, 10, 13)): string[] {
  return Array.from({ length: n }, (_, i) => new Date(now - (n - 1 - i) * 86_400_000).toISOString().slice(0, 10));
}

const spend = [2.1, 2.4, 1.8, 3.2, 2.7, 5.6, 2.35];

/** A wire-shaped GET /api/cost?days=N answer: roles and a per-day split (a day with no usage line is absent). */
export function fixtureCostReport(days: number) {
  const n = Math.min(days, spend.length);
  const days_ = fixtureDays(n);
  const by_day = spend.slice(-n).map((total, i) => ({ day: days_[i] ?? '', roles: [role('voice', 4, total, 9000, 4000, 700)], total_usd: total, unpriced: false }));
  const total = by_day.reduce((s, d) => s + d.total_usd, 0);
  return {
    roles: [role('voice', 4 * n, total * 0.8, 182400, 90000, 9100), role('observer', 4 * n, total * 0.15, 61200, 0, 2400), role('eval.judge', 3, total * 0.05, 20400, 8000, 1100)],
    total_usd: total, unpriced: false, by_day,
  };
}
