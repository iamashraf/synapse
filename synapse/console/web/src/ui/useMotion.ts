import { useEffect, useRef, type RefObject } from 'react';
import { useMediaQuery } from './useMediaQuery';

/** True where decorative pointer motion is off: reduced motion, or a touch screen with no hover. */
export function useStill(): boolean {
  const reduced = useMediaQuery('(prefers-reduced-motion: reduce)');
  const touch = useMediaQuery('(pointer: coarse)');
  return reduced || touch;
}

/** Subtle pull toward the pointer on one primary button. Sets --mx and --my in -0.5..0.5; motion.css turns them into a small translate. Never for destructive buttons or buttons in dialogs. */
export function useMagnetic<T extends HTMLElement>(): RefObject<T | null> {
  const ref = useRef<T>(null);
  const still = useStill();
  useEffect(() => {
    const el = ref.current;
    if (el === null || still) return;
    el.classList.add('magnetic');
    const move = (e: PointerEvent) => {
      const r = el.getBoundingClientRect();
      if (r.width === 0 || r.height === 0) return;
      el.style.setProperty('--mx', String((e.clientX - r.left) / r.width - 0.5));
      el.style.setProperty('--my', String((e.clientY - r.top) / r.height - 0.5));
    };
    const leave = () => { el.style.removeProperty('--mx'); el.style.removeProperty('--my'); };
    el.addEventListener('pointermove', move);
    el.addEventListener('pointerleave', leave);
    return () => {
      el.removeEventListener('pointermove', move);
      el.removeEventListener('pointerleave', leave);
      el.classList.remove('magnetic');
      leave();
    };
  }, [still]);
  return ref;
}

const TILT_MAX = 3;
/** Degrees of tilt for a pointer moving dx (client units) in dt ms: proportional to speed, capped. */
export function tiltFor(dx: number, dt: number): number {
  if (dt <= 0) return 0;
  return Math.max(-TILT_MAX, Math.min(TILT_MAX, (dx / dt) * 2));
}

/** A faint tilt that follows how fast the pointer crosses a decorative surface, and settles when it stops. Sets --tilt (degrees, unitless). */
export function useTilt<T extends HTMLElement>(): RefObject<T | null> {
  const ref = useRef<T>(null);
  const still = useStill();
  useEffect(() => {
    const el = ref.current;
    if (el === null || still) return;
    el.classList.add('tilt');
    let last: { x: number; t: number } | null = null;
    let settle = 0;
    const move = (e: PointerEvent) => {
      if (last !== null) el.style.setProperty('--tilt', String(tiltFor(e.clientX - last.x, e.timeStamp - last.t)));
      last = { x: e.clientX, t: e.timeStamp };
      window.clearTimeout(settle);
      settle = window.setTimeout(() => { el.style.removeProperty('--tilt'); }, 120);
    };
    const leave = () => { last = null; window.clearTimeout(settle); el.style.removeProperty('--tilt'); };
    el.addEventListener('pointermove', move);
    el.addEventListener('pointerleave', leave);
    return () => {
      el.removeEventListener('pointermove', move);
      el.removeEventListener('pointerleave', leave);
      window.clearTimeout(settle);
      el.classList.remove('tilt');
      el.style.removeProperty('--tilt');
    };
  }, [still]);
  return ref;
}
