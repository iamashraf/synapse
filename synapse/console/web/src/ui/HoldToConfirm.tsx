import { useEffect, useRef, useState, type KeyboardEvent, type PointerEvent } from 'react';
import { Button } from './Button';
import { useMediaQuery } from './useMediaQuery';
import './HoldToConfirm.css';

/** How long the pointer or key must stay down. Keep in step with --dur-hold in motion.css. */
export const HOLD_MS = 1200;

interface HoldProps {
  readonly onConfirm: () => void;
  readonly label: string;
  readonly disabledReason?: string | undefined;
}

/**
 * An extra way to confirm, beside the plain confirm button, which always stays. Holding fills a ring, then confirms.
 * A click or a short press does nothing. Under reduced motion it is not drawn at all: the plain button is the only way.
 */
export function HoldToConfirm({ onConfirm, label, disabledReason }: HoldProps) {
  const still = useMediaQuery('(prefers-reduced-motion: reduce)');
  const [holding, setHolding] = useState(false);
  const timer = useRef<number | undefined>(undefined);
  const stop = () => { window.clearTimeout(timer.current); timer.current = undefined; setHolding(false); };
  const start = (e: PointerEvent<HTMLElement> | null) => {
    if ((e !== null && e.button !== 0) || disabledReason !== undefined || timer.current !== undefined) return;
    setHolding(true);
    timer.current = window.setTimeout(() => { stop(); onConfirm(); }, HOLD_MS);
  };
  useEffect(() => () => { window.clearTimeout(timer.current); }, []);
  // Reduced motion switched on mid-hold: the button disappears, so the hold must not finish unseen.
  useEffect(() => { if (still) { window.clearTimeout(timer.current); timer.current = undefined; } }, [still]);
  if (still) return null;
  const onKey = (e: KeyboardEvent, down: boolean) => {
    if (e.key !== ' ' && e.key !== 'Enter') return;
    e.preventDefault();
    if (down) { if (!e.repeat) start(null); } else stop();
  };
  return (
    <Button
      variant="danger"
      {...(disabledReason === undefined ? {} : { disabledReason, reasonAs: 'tooltip' as const })}
      data-hold=""
      data-holding={holding || undefined}
      onPointerDown={start}
      onContextMenu={(e) => { e.preventDefault(); }}
      onPointerUp={stop}
      onPointerLeave={stop}
      onPointerCancel={stop}
      onBlur={stop}
      onKeyDown={(e) => { onKey(e, true); }}
      onKeyUp={(e) => { onKey(e, false); }}
    >
      <svg className="hold-ring" viewBox="0 0 20 20" aria-hidden="true"><circle className="hold-track" cx="10" cy="10" r="8" /><circle className="hold-fill" cx="10" cy="10" r="8" pathLength="1" /></svg>
      {label}
    </Button>
  );
}
