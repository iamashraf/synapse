import { useEffect, useState, type ReactNode } from 'react';
import { cx } from './cx';
import { useMediaQuery } from './useMediaQuery';
import './Skeleton.css';

/** Cell widths are percentages of the row, so the skeleton has the shape of the final table. */
type Width = 10 | 20 | 30 | 40 | 50 | 60 | 70 | 80 | 90 | 100;

export function Skeleton({ width = 50 }: { readonly width?: Width }) {
  return <span className={`skel w${String(width)}`} aria-hidden="true" />;
}

interface SkeletonRowsProps {
  /** Spoken to screen readers: "Loading recent calls". */
  readonly label: string;
  readonly rows?: number;
  readonly columns?: readonly Width[];
  /** Under this time nothing shows. */
  readonly delayMs?: number;
}

/** A skeleton of the layout. It appears only if loading takes longer than `delayMs`. */
export function SkeletonRows({ label, rows = 4, columns = [10, 20, 30, 10], delayMs = 300 }: SkeletonRowsProps) {
  const [visible, setVisible] = useState(delayMs === 0);
  useEffect(() => {
    const timer = setTimeout(() => {
      setVisible(true);
    }, delayMs);
    return () => {
      clearTimeout(timer);
    };
  }, [delayMs]);

  return (
    <div className="col g3" role="status" aria-label={label} aria-busy="true">
      {visible &&
        Array.from({ length: rows }, (_, row) => (
          <div className="row skel-row" key={row}>
            {columns.map((width, column) => (
              <Skeleton key={column} width={width} />
            ))}
          </div>
        ))}
    </div>
  );
}

interface HandoffProps {
  readonly loading: boolean;
  readonly skeleton: ReactNode;
  readonly children: ReactNode;
}

const HANDOFF_MS = 200; // keep in step with --dur-2

/** The skeleton fades out over the loaded content as it fades in. The skeleton leaves the flow at once (it overlays), so the fade moves nothing. */
export function SkeletonHandoff({ loading, skeleton, children }: HandoffProps) {
  const still = useMediaQuery('(prefers-reduced-motion: reduce)');
  const [gone, setGone] = useState(false);
  if (loading && gone) setGone(false);
  // Content that was there on first render (cached) does not fade in again.
  const [fades, setFades] = useState(loading);
  if (loading && !fades) setFades(true);
  useEffect(() => {
    if (loading) return;
    const timer = setTimeout(() => { setGone(true); }, HANDOFF_MS);
    return () => { clearTimeout(timer); };
  }, [loading]);
  const lingering = !gone && !still;
  return (
    <div className="handoff">
      {!loading && <div className={cx('handoff-in', fades && 'fade')}>{children}</div>}
      {(loading || lingering) && <div className={cx('handoff-out', !loading && 'leaving')} aria-hidden={loading ? undefined : true}>{skeleton}</div>}
    </div>
  );
}
