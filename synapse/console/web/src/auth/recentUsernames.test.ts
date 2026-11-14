import { afterEach, describe, expect, it, vi } from 'vitest';
import { forgetRecentUsernames, readRecentUsernames, rememberUsername } from './recentUsernames';

const key = 'synapse.recent-usernames';
afterEach(() => {
  vi.restoreAllMocks();
  window.localStorage.clear();
});

describe('recent usernames', () => {
  it('round-trips, newest first, keeping case', () => {
    rememberUsername('Ari');
    rememberUsername('bo');
    expect(readRecentUsernames()).toEqual(['bo', 'Ari']);
  });

  it('de-duplicates case-insensitively and moves the repeat to the front', () => {
    rememberUsername('ari');
    rememberUsername('bo');
    rememberUsername('  ARI ');
    expect(readRecentUsernames()).toEqual(['ARI', 'bo']);
  });

  it('keeps at most five', () => {
    ['a', 'b', 'c', 'd', 'e', 'f'].forEach(rememberUsername);
    expect(readRecentUsernames()).toEqual(['f', 'e', 'd', 'c', 'b']);
  });

  it('rejects empty, too long and control-character names', () => {
    ['', '   ', 'x'.repeat(65), 'a\nb', 'a\u0000b', 'a\u007fb'].forEach(rememberUsername);
    expect(readRecentUsernames()).toEqual([]);
    rememberUsername('x'.repeat(64));
    expect(readRecentUsernames()).toHaveLength(1);
  });

  it('survives corrupt or wrongly shaped JSON', () => {
    window.localStorage.setItem(key, '{nope');
    expect(readRecentUsernames()).toEqual([]);
    window.localStorage.setItem(key, '{"a":1}');
    expect(readRecentUsernames()).toEqual([]);
    window.localStorage.setItem(key, '["ok", 3, null]');
    expect(readRecentUsernames()).toEqual(['ok']);
    rememberUsername('ari');
    expect(readRecentUsernames()).toEqual(['ari', 'ok']);
  });

  it('never throws when storage throws', () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new Error('blocked'); });
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('blocked'); });
    vi.spyOn(Storage.prototype, 'removeItem').mockImplementation(() => { throw new Error('blocked'); });
    expect(() => { rememberUsername('ari'); }).not.toThrow();
    expect(readRecentUsernames()).toEqual([]);
    expect(() => { forgetRecentUsernames(); }).not.toThrow();
  });

  it('forget clears, and only the one key is ever written', () => {
    rememberUsername('ari');
    expect(Object.keys(window.localStorage)).toEqual([key]);
    forgetRecentUsernames();
    expect(readRecentUsernames()).toEqual([]);
    expect(Object.keys(window.localStorage)).toEqual([]);
  });
});
