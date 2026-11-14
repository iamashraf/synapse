import { describe, expect, it } from 'vitest';
import { formatClock, formatDate, formatDateTime, formatDurationWords } from './time';

const at = '2026-11-13T14:02:09Z';
const utc = { timeZone: 'UTC' };

describe('time', () => {
  it('formats the clock, 24 hour', () => {
    expect(formatClock(at, utc)).toBe('14:02:09');
    expect(formatClock('2026-11-13T00:05:09Z', utc)).toBe('00:05:09');
    expect(formatClock(Date.parse(at), { timeZone: 'Asia/Tokyo' })).toBe('23:02:09');
  });
  it('formats dates', () => {
    expect(formatDate(at, utc)).toBe('13 Nov 2026');
    expect(formatDateTime(new Date(at), utc)).toBe('13 Nov 2026, 14:02');
  });
  it('defaults to the local zone', () => {
    const d = new Date(at);
    expect(formatClock(d)).toBe([d.getHours(), d.getMinutes(), d.getSeconds()].map((n) => String(n).padStart(2, '0')).join(':'));
  });
  it('writes durations in words', () => {
    expect(formatDurationWords(45)).toBe('45 s');
    expect(formatDurationWords(180)).toBe('3 min');
    expect(formatDurationWords(3900)).toBe('1 h 5 min');
    expect(formatDurationWords(7200)).toBe('2 h');
    expect(formatDurationWords(-3)).toBe('0 s');
  });
});
