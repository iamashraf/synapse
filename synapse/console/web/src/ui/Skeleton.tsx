import { useEffect, useState } from 'react';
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
  /** Under this time nothing shows (design language 10.7). */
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
