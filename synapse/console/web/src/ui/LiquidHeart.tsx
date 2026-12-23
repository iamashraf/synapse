import { useId } from 'react';
import './LiquidHeart.css';

const HEART = 'M12 21s-8-5.2-8-11a4.5 4.5 0 0 1 8-2.8A4.5 4.5 0 0 1 20 10c0 5.8-8 11-8 11z';

/** Paint for a verdict button: a heart that fills like a liquid when the button is pressed. It is not a control and has no name; the button around it keeps its own label and state. */
export function HeartMark() {
  const clip = useId();
  return (
    <svg className="heart-mark" viewBox="0 0 24 24" aria-hidden="true">
      <defs><clipPath id={clip}><path d={HEART} /></clipPath></defs>
      <g clipPath={`url(#${clip})`}>
        <g className="heart-fill">
          <path className="heart-wave" d="M-12 4q3-3 6 0t6 0t6 0t6 0t6 0t6 0t6 0V30h-42z" />
        </g>
      </g>
      <path className="heart-line" d={HEART} />
    </svg>
  );
}
