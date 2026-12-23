import { useId } from 'react';
import './LiquidHeart.css';

interface HeartProps {
  readonly pressed: boolean;
  readonly onChange: (pressed: boolean) => void;
  /** Names the toggle: "Mark helpful". */
  readonly label: string;
}

const HEART = 'M12 21s-8-5.2-8-11a4.5 4.5 0 0 1 8-2.8A4.5 4.5 0 0 1 20 10c0 5.8-8 11-8 11z';

/** A toggle button: a heart that fills like a liquid when on. The state is the aria-pressed value; the fill is only paint. */
export function LiquidHeart({ pressed, onChange, label }: HeartProps) {
  const clip = useId();
  return (
    <button type="button" className="heart" aria-pressed={pressed} aria-label={label} onClick={() => { onChange(!pressed); }}>
      <svg viewBox="0 0 24 24" aria-hidden="true">
        <defs><clipPath id={clip}><path d={HEART} /></clipPath></defs>
        <g clipPath={`url(#${clip})`}>
          <g className="heart-fill">
            <path className="heart-wave" d="M-12 4q3-3 6 0t6 0t6 0t6 0t6 0t6 0t6 0V30h-42z" />
          </g>
        </g>
        <path className="heart-line" d={HEART} />
      </svg>
    </button>
  );
}
