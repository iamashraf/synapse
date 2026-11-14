import { describe, expect, it } from 'vitest';
import { parseMe } from '@/api/schemas';
import { fixtureUsers } from '@/api/fixtures/data';
import { homeFor } from './home';

describe('homeFor', () => {
  it.each([
    ['admin', '/overview'],
    ['supervisor', '/wall'],
    ['agent', '/desk'],
    ['admin+supervisor', '/overview'],
    ['agent+supervisor', '/wall'],
  ] as const)('%s lands on %s', (key, path) => {
    expect(homeFor(fixtureUsers[key])).toBe(path);
  });

  it('uses the server home when it sends one', () => {
    expect(homeFor({ ...fixtureUsers.admin, home: '/flows' })).toBe('/flows');
  });

  it('falls back to the first nav entry, or to nothing without a nav', () => {
    const odd = { ...fixtureUsers.agent, nav: [{ id: 'x', label: 'X', group: 'G', path: '/x', icon: 'layers' }] };
    expect(homeFor(odd)).toBe('/x');
    expect(homeFor({ ...odd, nav: [] })).toBeNull();
  });
});

describe('parseMe roles and home', () => {
  const wire = { user: { id: 'u', name: 'N', role: 'supervisor' }, permissions: [], nav: [], csrf: 'c', live_updates: true };
  it('uses [role] and no home when the server sends neither', () => {
    expect(parseMe(wire)).toMatchObject({ roles: ['supervisor'], home: null });
  });
  it('reads roles and home', () => {
    expect(parseMe({ ...wire, roles: ['agent', 'supervisor'], home: '/wall' })).toMatchObject({ roles: ['agent', 'supervisor'], home: '/wall' });
  });
  it('ignores a home that is not an app path and rejects an unknown role', () => {
    expect(parseMe({ ...wire, home: '//evil.example' }).home).toBeNull();
    expect(() => parseMe({ ...wire, roles: ['root'] })).toThrow();
  });
});
