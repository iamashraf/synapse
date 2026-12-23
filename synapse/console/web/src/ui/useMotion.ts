import { useCallback, useEffect, useState } from 'react';
import { useMediaQuery } from './useMediaQuery';

/** True where decorative pointer motion is off: reduced motion, or a touch screen with no hover. */
export function useStill(): boolean {
  const reduced = useMediaQuery('(prefers-reduced-motion: reduce)');
  const touch = useMediaQuery('(pointer: coarse)');
  return reduced || touch;
}

const blocked = (el: HTMLElement) => el.getAttribute('aria-disabled') === 'true' || el.getAttribute('aria-busy') === 'true' || (el as HTMLButtonElement).disabled;

/**
 * Subtle pull toward the pointer on one primary button. While the pointer is over it, sets data-near and --mx and --my in -0.5..0.5; motion.css turns them into a hair of translate.
 * The rect is read once on enter and the style is written once per frame. Off for touch, reduced motion and a disabled or busy button. Never for destructive buttons or buttons in dialogs.
 * Returns a callback ref, so a node that remounts behind a gate gets its listeners again.
 */
export function useMagnetic(): (node: HTMLElement | null) => void {
  const [el, setEl] = useState<HTMLElement | null>(null);
  const still = useStill();
  useEffect(() => {
    if (el === null || still) return;
    el.classList.add('magnetic');
    let rect: DOMRect | null = null;
    let at: PointerEvent | null = null;
    let frame = 0;
    const draw = () => {
      frame = 0;
      if (rect === null || at === null || rect.width === 0 || rect.height === 0) return;
      el.style.setProperty('--mx', String((at.clientX - rect.left) / rect.width - 0.5));
      el.style.setProperty('--my', String((at.clientY - rect.top) / rect.height - 0.5));
    };
    const enter = () => {
      if (blocked(el)) return;
      rect = el.getBoundingClientRect();
      el.setAttribute('data-near', '');
    };
    const move = (e: PointerEvent) => {
      if (rect === null) return;
      at = e;
      frame ||= window.requestAnimationFrame(draw);
    };
    const leave = () => {
      window.cancelAnimationFrame(frame);
      frame = 0;
      rect = null;
      at = null;
      el.removeAttribute('data-near');
      el.style.removeProperty('--mx');
      el.style.removeProperty('--my');
    };
    el.addEventListener('pointerenter', enter);
    el.addEventListener('pointermove', move);
    el.addEventListener('pointerleave', leave);
    return () => {
      el.removeEventListener('pointerenter', enter);
      el.removeEventListener('pointermove', move);
      el.removeEventListener('pointerleave', leave);
      leave();
      el.classList.remove('magnetic');
    };
  }, [el, still]);
  return useCallback((node: HTMLElement | null) => { setEl(node); }, []);
}

const TILT_MAX = 1.5;
/** Degrees of tilt for a pointer moving dx (client units) in dt ms: proportional to speed, capped. */
export function tiltFor(dx: number, dt: number): number {
  if (dt <= 0) return 0;
  return Math.max(-TILT_MAX, Math.min(TILT_MAX, (dx / dt) * 2));
}

/** A faint tilt that follows how fast the pointer crosses a decorative surface, and settles when it stops. While the pointer is over it, sets data-near and --tilt (degrees, unitless); at rest it has no transform. */
export function useTilt(): (node: HTMLElement | null) => void {
  const [el, setEl] = useState<HTMLElement | null>(null);
  const still = useStill();
  useEffect(() => {
    if (el === null || still) return;
    el.classList.add('tilt');
    let last: { x: number; t: number } | null = null;
    let settle = 0;
    const enter = () => { el.setAttribute('data-near', ''); };
    const move = (e: PointerEvent) => {
      if (last !== null) el.style.setProperty('--tilt', String(tiltFor(e.clientX - last.x, e.timeStamp - last.t)));
      last = { x: e.clientX, t: e.timeStamp };
      window.clearTimeout(settle);
      settle = window.setTimeout(() => { el.style.removeProperty('--tilt'); }, 120);
    };
    const leave = () => { last = null; window.clearTimeout(settle); el.removeAttribute('data-near'); el.style.removeProperty('--tilt'); };
    el.addEventListener('pointerenter', enter);
    el.addEventListener('pointermove', move);
    el.addEventListener('pointerleave', leave);
    return () => {
      el.removeEventListener('pointerenter', enter);
      el.removeEventListener('pointermove', move);
      el.removeEventListener('pointerleave', leave);
      leave();
      el.classList.remove('tilt');
    };
  }, [el, still]);
  return useCallback((node: HTMLElement | null) => { setEl(node); }, []);
}
