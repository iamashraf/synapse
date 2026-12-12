import { useEffect, useState } from 'react';

/** Dates and times in the viewer's own time zone. Tests pass `timeZone` to stay TZ-independent. */
interface Options {
  readonly timeZone?: string | undefined;
}
type When = Date | string | number;

const toDate = (when: When): Date => new Date(when);
// Building a formatter is slow and tables format every row: one per options and time zone.
const formatters = new Map<string, Intl.DateTimeFormat>();
const make = (options: Intl.DateTimeFormatOptions, timeZone?: string) => {
  const key = JSON.stringify([options, timeZone]);
  let format = formatters.get(key);
  if (format === undefined) {
    format = new Intl.DateTimeFormat('en-GB', { ...options, ...(timeZone === undefined ? {} : { timeZone }) });
    formatters.set(key, format);
  }
  return format;
};

/** hh:mm:ss, 24 hour. */
export const formatClock = (when: When, { timeZone }: Options = {}): string =>
  make({ hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' }, timeZone).format(toDate(when));

/** '13 Nov 2026'. */
export const formatDate = (when: When, { timeZone }: Options = {}): string =>
  make({ day: 'numeric', month: 'short', year: 'numeric' }, timeZone).format(toDate(when));

/** '13 Nov 2026, 14:02'. */
export const formatDateTime = (when: When, { timeZone }: Options = {}): string =>
  `${formatDate(when, { timeZone })}, ${make({ hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }, timeZone).format(toDate(when))}`;

/** In words: '45 s', '3 min', '1 h 5 min'. (Timer's formatDuration is the 04:12 clock.) */
export function formatDurationWords(seconds: number): string {
  const total = Math.max(0, Math.round(seconds));
  if (total < 60) return `${String(total)} s`;
  const minutes = Math.floor(total / 60);
  if (minutes < 60) return `${String(minutes)} min`;
  const rest = minutes % 60;
  return rest === 0 ? `${String(Math.floor(minutes / 60))} h` : `${String(Math.floor(minutes / 60))} h ${String(rest)} min`;
}

/** Epoch ms of a call time, or null when the gateway sent null (or text that is not a time). */
export const timeMs = (at: string | null): number | null => {
  const ms = at === null ? NaN : Date.parse(at);
  return Number.isNaN(ms) ? null : ms;
};

/** Epoch ms, refreshed every `intervalMs`, for countdowns and ages. */
export function useNow(intervalMs = 1000): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => { setNow(Date.now()); }, intervalMs);
    return () => { clearInterval(timer); };
  }, [intervalMs]);
  return now;
}
