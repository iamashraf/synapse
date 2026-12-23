import { useId, useState } from 'react';

const HEART = 'M12 20.5s-8-4.9-8-11A4.5 4.5 0 0 1 12 6.8 4.5 4.5 0 0 1 20 9.5c0 6.1-8 11-8 11z';

/**
 * "Was this helpful": a heart that fills like liquid when pressed. Front end only. The choice lives in this
 * component and is not sent anywhere; pass onChange when a feedback action exists for answers.
 */
export function HelpfulHeart({ label, onChange }: { label: string; onChange?: (on: boolean) => void }) {
  const [on, setOn] = useState(false);
  const clip = `heart-${useId().replace(/\W/g, '')}`;
  return (
    <button type="button" className="heart" aria-pressed={on} onClick={() => { setOn(!on); onChange?.(!on); }}>
      <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
        <clipPath id={clip}><path d={HEART} /></clipPath>
        <g clipPath={`url(#${clip})`}><g className="liquid"><path className="wave" d="M-24 2Q-18 -1 -12 2T0 2T12 2T24 2T36 2T48 2V30H-24Z" /></g></g>
        <path className="outline" d={HEART} />
      </svg>
      <span>{label}</span>
    </button>
  );
}
