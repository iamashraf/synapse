const formatter = new Intl.DateTimeFormat(undefined, { hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' });

/** hh:mm:ss in the viewer's own time zone, 24 hour. */
export function localClock(epochMs: number): string {
  return formatter.format(epochMs);
}
