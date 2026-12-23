import { useEffect, type RefObject } from 'react';
import { useFinePointer, useReducedMotion } from './media';

const clamp = (n: number, max: number) => Math.max(-max, Math.min(max, n));
const remPx = () => parseFloat(getComputedStyle(document.documentElement).fontSize) || 16;

/** Reach, in rem, around the button where it leans toward the pointer, and the most it moves. */
export const MAGNET_REACH_REM = 3;
export const MAGNET_MAX_REM = 0.3;
/** Most a card tilts, in degrees, at a fast pointer. */
export const TILT_MAX_DEG = 2;

/**
 * The element leans a little toward the pointer when it is near. Off for touch, reduced motion and a disabled
 * element. Transform only: the layout box never moves, so nothing around it shifts.
 */
export function useMagnet(ref: RefObject<HTMLElement | null>): void {
  const fine = useFinePointer();
  const reduced = useReducedMotion();
  useEffect(() => {
    const el = ref.current;
    if (!el || !fine || reduced) return undefined;
    const reset = () => { el.removeAttribute('data-near'); el.style.removeProperty('--mx'); el.style.removeProperty('--my'); };
    let frame = 0;
    let at: PointerEvent | null = null;
    const paint = (e: PointerEvent) => {
      if (el.getAttribute('aria-disabled') === 'true') { reset(); return; }
      const r = el.getBoundingClientRect();
      const dx = e.clientX - (r.left + r.width / 2);
      const dy = e.clientY - (r.top + r.height / 2);
      const reach = MAGNET_REACH_REM * remPx();
      if (Math.abs(dx) > r.width / 2 + reach || Math.abs(dy) > r.height / 2 + reach) { reset(); return; }
      el.setAttribute('data-near', '');
      el.style.setProperty('--mx', `${String(clamp(dx / 8 / remPx(), MAGNET_MAX_REM))}rem`);
      el.style.setProperty('--my', `${String(clamp(dy / 8 / remPx(), MAGNET_MAX_REM))}rem`);
    };
    // One layout read per frame, not per pointer event.
    const move = (e: PointerEvent) => {
      at = e;
      if (frame === 0) frame = requestAnimationFrame(() => { frame = 0; if (at) paint(at); });
    };
    window.addEventListener('pointermove', move);
    document.addEventListener('pointerleave', reset);
    return () => { window.removeEventListener('pointermove', move); document.removeEventListener('pointerleave', reset); cancelAnimationFrame(frame); reset(); };
  }, [ref, fine, reduced]);
}

/** The card tips toward the way the pointer is moving, by speed. Off for touch and reduced motion. */
export function useTilt(ref: RefObject<HTMLElement | null>): void {
  const fine = useFinePointer();
  const reduced = useReducedMotion();
  useEffect(() => {
    const el = ref.current;
    if (!el || !fine || reduced) return undefined;
    let last: { x: number; t: number } | null = null;
    const reset = () => { last = null; el.removeAttribute('data-near'); el.style.removeProperty('--ry'); };
    const move = (e: PointerEvent) => {
      el.setAttribute('data-near', '');
      if (last && e.timeStamp > last.t) el.style.setProperty('--ry', `${String(clamp(((e.clientX - last.x) / (e.timeStamp - last.t)) * 2, TILT_MAX_DEG))}deg`);
      last = { x: e.clientX, t: e.timeStamp };
    };
    el.addEventListener('pointermove', move);
    el.addEventListener('pointerleave', reset);
    return () => { el.removeEventListener('pointermove', move); el.removeEventListener('pointerleave', reset); reset(); };
  }, [ref, fine, reduced]);
}
