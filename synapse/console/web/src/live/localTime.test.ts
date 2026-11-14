import { describe, expect, it } from 'vitest';
import { localClock } from './localTime';

describe('localClock', () => {
  it('is hh:mm:ss, 24 hour, in the default time zone', () => {
    const at = Date.UTC(2026, 10, 13, 14, 2, 11);
    const date = new Date(at);
    const part = (n: number) => String(n).padStart(2, '0');
    expect(localClock(at)).toBe(`${part(date.getHours())}:${part(date.getMinutes())}:${part(date.getSeconds())}`);
  });
  it('pads and uses 24 h at midnight and noon', () => {
    expect(localClock(new Date(2026, 0, 1, 0, 5, 9).getTime())).toBe('00:05:09');
    expect(localClock(new Date(2026, 0, 1, 23, 59, 59).getTime())).toBe('23:59:59');
  });
});
