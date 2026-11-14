import { useCallback, useEffect, useRef, useState } from 'react';
import type { CallSummary } from '@/api';
import { messages } from './messages';

const FADE_MS = 2400;
const ANNOUNCE_GAP_MS = 5000;

/**
 * Turns the cached call list into what the wall shows (design language 10.1).
 * A call that arrives after the first load is "fresh" for 2.4 s. When the user is scrolled down it is
 * held back instead, so nothing moves; `release()` (the "N new" chip) shows the held calls.
 * Arrivals also feed one batched announcement, at most once per 5 s.
 */
export function useWallRows(items: readonly CallSummary[] | undefined, isScrolled: () => boolean) {
  const seen = useRef<Set<string> | null>(null);
  const [held, setHeld] = useState<ReadonlySet<string>>(new Set());
  const [fresh, setFresh] = useState<ReadonlySet<string>>(new Set());
  const [announcement, setAnnouncement] = useState('');
  const pending = useRef<CallSummary[]>([]);
  const lastAnnounced = useRef(Number.NEGATIVE_INFINITY);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);

  const markFresh = useCallback((ids: readonly string[]) => {
    setFresh((current) => new Set([...current, ...ids]));
    setTimeout(() => {
      setFresh((current) => new Set([...current].filter((id) => !ids.includes(id))));
    }, FADE_MS);
  }, []);

  const flush = useCallback(() => {
    timer.current = undefined;
    const batch = pending.current;
    pending.current = [];
    const [only] = batch;
    if (!only) return;
    lastAnnounced.current = Date.now();
    setAnnouncement(batch.length === 1 ? messages.announceOne(only.id, only.line) : messages.announceMany(batch.length));
  }, []);

  useEffect(() => {
    if (!items) return;
    if (seen.current === null) {
      seen.current = new Set(items.map((call) => call.id));
      return;
    }
    const known = seen.current;
    const arrived = items.filter((call) => !known.has(call.id));
    if (arrived.length === 0) return;
    arrived.forEach((call) => known.add(call.id));
    const ids = arrived.map((call) => call.id);
    if (isScrolled()) setHeld((current) => new Set([...current, ...ids]));
    else markFresh(ids);
    pending.current.push(...arrived);
    timer.current ??= setTimeout(flush, Math.max(0, lastAnnounced.current + ANNOUNCE_GAP_MS - Date.now()));
  }, [items, isScrolled, markFresh, flush]);

  useEffect(
    () => () => {
      clearTimeout(timer.current);
    },
    [],
  );

  const release = useCallback(() => {
    markFresh([...held]);
    setHeld(new Set());
  }, [held, markFresh]);

  return {
    rows: items?.filter((call) => !held.has(call.id)),
    heldCount: held.size,
    fresh,
    release,
    announcement,
  };
}
