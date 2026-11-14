import { describe, expect, it } from 'vitest';
import { formatWhen, newestFirst, shortSha } from './format';

describe('flows format', () => {
  it('writes times in UTC', () => {
    expect(formatWhen('2026-11-08T09:00:00Z')).toBe('8 Nov 2026, 09:00');
  });
  it('keeps text it cannot read as a date', () => {
    expect(formatWhen('soon')).toBe('soon');
  });
  it('cuts a sha to 8 characters', () => {
    expect(shortSha('0123456789abcdef')).toBe('01234567');
  });
  it('sorts versions newest first, past v999 too', () => {
    const v = (version: string) => ({ version, state: 'retired' as const, sha256: '', createdAt: '', by: '' });
    expect(newestFirst([v('v002'), v('v1000'), v('v010')]).map((x) => x.version)).toEqual(['v1000', 'v010', 'v002']);
  });
});
