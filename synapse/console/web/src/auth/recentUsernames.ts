import { useCallback, useState } from 'react';

/** Usernames only: never a password, token or anything else. */
const key = 'synapse.recent-usernames';
const max = 5;
const maxLength = 64;

// eslint-disable-next-line no-control-regex -- the point is to reject control characters
const hasControl = /[\u0000-\u001f\u007f-\u009f]/;

export function readRecentUsernames(): string[] {
  try {
    const parsed: unknown = JSON.parse(window.localStorage.getItem(key) ?? '[]');
    if (!Array.isArray(parsed)) return [];
    return parsed.filter((name): name is string => typeof name === 'string').slice(0, max);
  } catch {
    return [];
  }
}

export function rememberUsername(name: string): void {
  const trimmed = name.trim();
  if (!trimmed || trimmed.length > maxLength || hasControl.test(trimmed)) return;
  const others = readRecentUsernames().filter((known) => known.toLowerCase() !== trimmed.toLowerCase());
  try {
    window.localStorage.setItem(key, JSON.stringify([trimmed, ...others].slice(0, max)));
  } catch {
    // Storage blocked or full: remembering is a convenience, so we go without it.
  }
}

export function forgetRecentUsernames(): void {
  try {
    window.localStorage.removeItem(key);
  } catch {
    // storage blocked: nothing to clear
  }
}

export function useRecentUsernames() {
  const [names, setNames] = useState(readRecentUsernames);
  const remember = useCallback((name: string) => {
    rememberUsername(name);
    setNames(readRecentUsernames());
  }, []);
  const forget = useCallback(() => {
    forgetRecentUsernames();
    setNames([]);
  }, []);
  return { names, remember, forget };
}

// Switch account hands the name it signed out of to the next login screen, once, in memory only.
let prefill = '';
export const setLoginPrefill = (name: string): void => { prefill = name; };
export function takeLoginPrefill(): string {
  const name = prefill;
  prefill = '';
  return name;
}
