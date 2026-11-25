import type { ComponentProps, ReactNode } from 'react';
import { cx } from './cx';
import './StatTile.css';

interface StatTileProps extends Omit<ComponentProps<'div'>, 'children'> {
  /** The figure, already formatted ("6", "04:12", "92%"). */
  readonly value: ReactNode;
  /** What it counts, under the figure: text or a pill. */
  readonly label: ReactNode;
  /** The change and what it compares to, or a short note ("2 published, 6 drafts", "Last hour"). */
  readonly change?: ReactNode;
  /** No figure: the value shows muted and reads as this text to a screen reader. */
  readonly nilLabel?: string;
  /** A bordered tile of its own; leave off inside a Panel. */
  readonly framed?: boolean;
}

/** The one stat tile: every screen's stat cards use it, so figures share one size, weight and tabular figures. */
export function StatTile({ value, label, change, nilLabel, framed = false, className, ...rest }: StatTileProps) {
  return (
    <div className={cx('stat', framed && 'framed', className)} {...rest}>
      {nilLabel === undefined ? <div className="stat-v">{value}</div> : <div className="stat-v nil" role="img" aria-label={nilLabel}>{value}</div>}
      <div className="stat-l">{label}</div>
      {change !== undefined && change !== null && change !== '' && <div className="stat-c">{change}</div>}
    </div>
  );
}
