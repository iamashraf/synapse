import { useEffect, useState } from 'react';

/** Whether a media query matches now; false where matchMedia is missing. */
export function useMediaQuery(query: string): boolean {
  const [matches, setMatches] = useState(() => typeof window.matchMedia === 'function' && window.matchMedia(query).matches);
  useEffect(() => {
    if (typeof window.matchMedia !== 'function') return;
    const list = window.matchMedia(query);
    const on = () => { setMatches(list.matches); };
    list.addEventListener('change', on);
    return () => { list.removeEventListener('change', on); };
  }, [query]);
  return matches;
}
