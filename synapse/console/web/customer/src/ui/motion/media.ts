import { useEffect, useState } from 'react';

const query = (q: string): boolean => typeof window !== 'undefined' && typeof window.matchMedia === 'function' && window.matchMedia(q).matches;

/** Live value of a media query. Re-reads on change, so a setting switched mid-visit applies at once. */
function useMedia(q: string): boolean {
  const [on, setOn] = useState(() => query(q));
  useEffect(() => {
    if (typeof window.matchMedia !== 'function') return undefined;
    const list = window.matchMedia(q);
    const update = () => { setOn(list.matches); };
    update();
    list.addEventListener('change', update);
    return () => { list.removeEventListener('change', update); };
  }, [q]);
  return on;
}

export const useReducedMotion = (): boolean => useMedia('(prefers-reduced-motion: reduce)');
/** True when the main pointer is a mouse or pen. Touch (coarse) gets no pointer-follow effects. */
export function useFinePointer(): boolean {
  const fine = useMedia('(pointer: fine)');
  const coarse = useMedia('(pointer: coarse)');
  return fine && !coarse;
}
