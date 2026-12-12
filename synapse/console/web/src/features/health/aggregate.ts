import type { FleetHealth, HealthRow } from './queries';

/** One agent at one prompt version over the whole window. */
export interface VersionRow {
  readonly key: string;
  readonly agent: string | null;
  readonly version: string | null;
  readonly calls: number;
  /** Sum of the known day costs; null when no day has one. */
  readonly costUsd: number | null;
  readonly breaches: number;
  /** The highest daily value in the window: the server gives a percentile per day, which cannot be merged. */
  readonly p50: number | null;
  readonly p95: number | null;
  /** Shares of calls, weighted by calls per day, so they are exact. */
  readonly refusal: number;
  readonly guard: number;
  readonly handoff: number;
  readonly deadline: number | null;
  /** Daily p95 over every day of the window; null where the version has no row or no timing that day. */
  readonly trend: readonly (number | null)[];
}

const maxOf = (xs: readonly (number | null)[]): number | null => xs.reduce<number | null>((m, x) => (x === null ? m : m === null || x > m ? x : m), null);
const sumKnown = (xs: readonly (number | null)[]): number | null => (xs.every((x) => x === null) ? null : xs.reduce<number>((s, x) => s + (x ?? 0), 0));

/** Every UTC day of the chosen period, ending on the last row's day, so a day a version was not live is a gap. Without a period: first row to last. */
export function windowDays(rows: readonly HealthRow[], period?: number): string[] {
  const days = rows.map((r) => r.day).sort();
  const last = days[days.length - 1];
  const first = last !== undefined && period !== undefined ? new Date(Date.parse(last) - (period - 1) * 86_400_000).toISOString().slice(0, 10) : days[0];
  if (first === undefined || last === undefined) return [];
  const out: string[] = [];
  for (let t = Date.parse(first); t <= Date.parse(last); t += 86_400_000) out.push(new Date(t).toISOString().slice(0, 10));
  return out;
}

const share = (rows: readonly HealthRow[], pick: (r: HealthRow) => number): number => {
  const calls = rows.reduce((s, r) => s + r.calls, 0);
  return calls === 0 ? 0 : rows.reduce((s, r) => s + pick(r) * r.calls, 0) / calls;
};

export function byVersion(rows: readonly HealthRow[], period?: number): VersionRow[] {
  const days = windowDays(rows, period);
  const groups = new Map<string, HealthRow[]>();
  for (const r of rows) {
    const k = `${r.agent ?? ''}\u0000${r.version ?? ''}`;
    groups.set(k, [...(groups.get(k) ?? []), r]);
  }
  return [...groups].map(([key, g]) => ({
    key, agent: g[0]?.agent ?? null, version: g[0]?.version ?? null,
    calls: g.reduce((s, r) => s + r.calls, 0),
    costUsd: sumKnown(g.map((r) => r.costUsd)),
    breaches: g.reduce((s, r) => s + r.budgetBreaches, 0),
    p50: maxOf(g.map((r) => r.p50)), p95: maxOf(g.map((r) => r.p95)),
    refusal: share(g, (r) => r.refusal), guard: share(g, (r) => r.guard), handoff: share(g, (r) => r.handoff),
    deadline: g.every((r) => r.deadline === null) ? null : share(g, (r) => r.deadline ?? 0),
    trend: days.map((d) => g.find((r) => r.day === d)?.p95 ?? null),
  })).sort((a, b) => b.calls - a.calls || a.key.localeCompare(b.key));
}

export interface Summary {
  readonly calls: number;
  readonly spendUsd: number | null;
  /** True when some day has no price or no usage line, so the spend is a floor. */
  readonly spendPartial: boolean;
  readonly breaches: number;
  /** The highest daily p95 of any agent and version. */
  readonly p95: number | null;
  /** Calls with a missed first-token deadline, from the per-day shares; null when the deadline log is not readable. */
  readonly deadlineCalls: number | null;
}

export function summarise(data: FleetHealth): Summary {
  const { rows } = data;
  const calls = rows.reduce((s, r) => s + r.calls, 0);
  const spendUsd = sumKnown(rows.map((r) => r.costUsd));
  return {
    calls, spendUsd, spendPartial: spendUsd !== null && rows.some((r) => r.costUsd === null),
    breaches: rows.reduce((s, r) => s + r.budgetBreaches, 0),
    p95: maxOf(rows.map((r) => r.p95)),
    deadlineCalls: data.evidence.deadlines === 'ok' ? Math.round(rows.reduce((s, r) => s + (r.deadline ?? 0) * r.calls, 0)) : null,
  };
}
