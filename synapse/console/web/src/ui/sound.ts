import { useCallback, useEffect, useRef, useState } from 'react';

let ctx: AudioContext | undefined;
const context = (): AudioContext | undefined => {
  if (typeof AudioContext === 'undefined') return undefined;
  return (ctx ??= new AudioContext());
};

/** Call inside a click: browsers only let audio start after a user gesture. True when sound can play. */
export async function unlockSound(): Promise<boolean> {
  const c = context();
  if (!c) return false;
  if (c.state !== 'running') await c.resume().catch(() => undefined);
  return c.state === 'running';
}

/** A short generated beep, no asset file. False when the browser still blocks audio. */
export function beep(): boolean {
  const c = context();
  if (c?.state !== 'running') { void c?.resume().catch(() => undefined); return false; }
  const osc = c.createOscillator();
  const gain = c.createGain();
  osc.frequency.value = 880;
  gain.gain.setValueAtTime(0.15, c.currentTime);
  gain.gain.exponentialRampToValueAtTime(0.001, c.currentTime + 0.3);
  osc.connect(gain).connect(c.destination);
  osc.start();
  osc.stop(c.currentTime + 0.3);
  return true;
}

/** The only storage keys for sound settings; `useLocalFlag` takes nothing else. */
export const SOUND_KEYS = { alerts: 'synapse.sound.alerts', desk: 'synapse.desk.sound' } as const;
export type SoundKey = (typeof SOUND_KEYS)[keyof typeof SOUND_KEYS];
/** Alert kinds loud enough to beep for (the queue and the floor both use this list). */
export const LOUD_ALERT_KINDS: readonly string[] = ['long_wait', 'queue_backlog'];

/** A yes/no sound setting kept in this browser only. Storage can be missing or blocked: then it lasts for the page. */
export function useLocalFlag(key: SoundKey, initial: boolean): [boolean, (next: boolean) => void] {
  const [value, setValue] = useState(() => {
    try { const v = window.localStorage.getItem(key); return v === null ? initial : v === '1'; } catch { return initial; }
  });
  const set = useCallback((next: boolean) => {
    setValue(next);
    try { window.localStorage.setItem(key, next ? '1' : '0'); } catch { /* kept for this page only */ }
  }, [key]);
  return [value, set];
}

/** Beeps once for each id not seen before (the first list read is the baseline, so opening the page is silent, unless
 *  `first` is set: then ids already there on the first read count as new). `onNew` runs for each such read, sound on or off.
 *  `blocked` is true after a beep the browser refused; `enable` is for the click that lifts it. */
export function useNewIdBeep(ids: readonly string[] | undefined, on: boolean, options: { readonly first?: boolean; readonly onNew?: () => void } = {}): { blocked: boolean; enable: () => void } {
  const seen = useRef<Set<string> | undefined>(undefined);
  const [blocked, setBlocked] = useState(false);
  const key = ids?.join('\n');
  useEffect(() => {
    if (!ids) return;
    const before = seen.current;
    seen.current = new Set(ids);
    if ((before || options.first) && ids.some((id) => !before?.has(id))) {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- whether the browser let the beep play is only known here
      if (on) setBlocked(!beep());
      options.onNew?.();
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps -- `key` stands for the id list
  }, [key, on]);
  return { blocked: blocked && on, enable: () => { void unlockSound().then((ok) => { setBlocked(!ok); }); } };
}
