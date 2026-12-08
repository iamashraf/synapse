import { Tooltip, formatUsd } from '@/ui';
import type { DayCost } from './queries';

const STEPS = [0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 50, 100, 200, 500, 1000];
const short = new Intl.DateTimeFormat('en-GB', { day: 'numeric', month: 'short', timeZone: 'UTC' });
const long = new Intl.DateTimeFormat('en-GB', { weekday: 'short', day: 'numeric', month: 'short', timeZone: 'UTC' });
const at = (day: string) => new Date(`${day}T00:00:00Z`);

/** Money on the axis and in labels: whole cents, or four decimals under a cent so a small cost is not rounded to $0.00. */

function axis(max: number): { readonly top: number; readonly ticks: readonly number[] } {
  const step = STEPS.find((s) => max / s <= 4) ?? STEPS[STEPS.length - 1] ?? 1;
  const top = Math.max(step, Math.ceil(max / step) * step);
  return { top, ticks: Array.from({ length: Math.round(top / step) + 1 }, (_, i) => i * step) };
}

/** Cost per day: one series, bars from $0, value labels on the highest and the latest day. An unpriced day has no bar and says so. */
export function CostChart({ days, label }: { readonly days: readonly DayCost[]; readonly label: string }) {
  const max = days.reduce((m, d) => Math.max(m, d.totalUsd ?? 0), 0);
  const { top, ticks } = axis(max);
  const tallest = days.findIndex((d) => d.totalUsd === max && max > 0);
  const stride = Math.ceil(days.length / 8);
  return (
    <div className="cost-chart" role="group" aria-label={label}>
      <div className="cost-yaxis" aria-hidden="true">
        {ticks.map((t) => <span key={t} style={{ bottom: `${String((t / top) * 100)}%` }}>{formatUsd(t)}</span>)}
      </div>
      <div className="cost-plot">
        {ticks.slice(1).map((t) => <i key={t} className="cost-grid" style={{ bottom: `${String((t / top) * 100)}%` }} aria-hidden="true" />)}
        <ol className="cost-bars">
          {days.map((d, i) => {
            const text = d.totalUsd === null ? `${long.format(at(d.day))}: unpriced` : `${long.format(at(d.day))}: ${formatUsd(d.totalUsd)}`;
            const labelled = d.totalUsd === null || i === tallest || i === days.length - 1;
            return (
              <li key={d.day} className="cost-col">
                {/* the whole column is the target, so a short bar is still easy to point at or tap */}
                <Tooltip text={text} side="top">
                  <div className="cost-hit" tabIndex={0} role="img" aria-label={text}>
                    {labelled && <span className="cost-value" aria-hidden="true">{d.totalUsd === null ? 'unpriced' : formatUsd(d.totalUsd)}</span>}
                    <div className="cost-bar" style={{ height: `${String(d.totalUsd === null ? 0 : (d.totalUsd / top) * 100)}%` }} />
                  </div>
                </Tooltip>
              </li>
            );
          })}
        </ol>
      </div>
      <ol className="cost-xaxis" aria-hidden="true">
        {days.map((d, i) => <li key={d.day} className={i === days.length - 1 ? 'last' : undefined}>{i % stride === (days.length - 1) % stride ? short.format(at(d.day)) : ''}</li>)}
      </ol>
    </div>
  );
}
