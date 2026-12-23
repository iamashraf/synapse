import { useEffect, useId, useRef, useState, type KeyboardEvent, type ReactNode } from 'react';
import { useReducedMotion } from './media';

/** How long the press is held, in ms. Same value as --dur-hold in motion.css (a test pins them together). */
export const HOLD_MS = 900;

/**
 * A second, slower way to confirm. Hold the button (pointer, Enter or Space) until the fill completes. It sits beside
 * the plain confirm button, which stays on the page for anyone who cannot hold. With reduced motion there is no
 * hold: one press confirms. Letting go, leaving the button or pressing Escape cancels.
 */
export function HoldConfirm({ onConfirm, hint, children }: { onConfirm: () => void; hint: string; children: ReactNode }) {
  const reduced = useReducedMotion();
  const hintId = useId();
  const [holding, setHolding] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const done = useRef(false);
  const cancel = () => {
    if (timer.current) clearTimeout(timer.current);
    timer.current = null;
    setHolding(false);
  };
  const start = () => {
    if (done.current || timer.current) return;
    setHolding(true);
    timer.current = setTimeout(() => { done.current = true; cancel(); onConfirm(); }, HOLD_MS);
  };
  useEffect(() => cancel, []);
  const key = (e: KeyboardEvent, down: boolean) => {
    if (e.key === 'Escape') { cancel(); return; }
    if (e.key !== 'Enter' && e.key !== ' ') return;
    e.preventDefault();
    if (down) { if (!e.repeat) start(); } else cancel();
  };
  return (
    <>
      <button
        type="button" className={`btn end hold${holding ? ' holding' : ''}`} aria-describedby={hintId}
        onPointerDown={(e) => { if (e.button === 0 && !reduced) start(); }} onPointerUp={cancel} onPointerLeave={cancel} onPointerCancel={cancel} onContextMenu={(e) => { e.preventDefault(); }}
        onKeyDown={reduced ? undefined : (e) => { key(e, true); }} onKeyUp={reduced ? undefined : (e) => { key(e, false); }} onBlur={cancel}
        onClick={reduced ? () => { onConfirm(); } : undefined}
      >
        <span className="holdfill" aria-hidden="true" />
        <span className="holdtext">{children}</span>
      </button>
      <span className="sr" id={hintId}>{hint}</span>
    </>
  );
}
