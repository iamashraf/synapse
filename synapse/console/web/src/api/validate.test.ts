import { describe, expect, it } from 'vitest';
import { arrayOf, bool, droppedOf, field, literal, num, object, optional, rowsOf, ShapeError, str } from './validate';

describe('validators', () => {
  it('accept the right primitive and reject the wrong one with the path', () => {
    expect(str('a')).toBe('a');
    expect(num(3)).toBe(3);
    expect(bool(false)).toBe(false);
    expect(() => str(3)).toThrow(ShapeError);
    expect(() => num(Number.NaN)).toThrow(ShapeError);
    expect(() => num('3')).toThrow(/expected number/);
  });

  it('literal accepts only listed strings', () => {
    const role = literal('agent', 'admin');
    expect(role('agent')).toBe('agent');
    expect(() => role('root')).toThrow(/"agent" \| "admin"/);
  });

  it('optional accepts a missing value and null', () => {
    const maybe = optional(str);
    expect(maybe(undefined)).toBeUndefined();
    expect(maybe(null)).toBeUndefined();
    expect(maybe('x')).toBe('x');
    expect(() => maybe(5)).toThrow(ShapeError);
  });

  it('rowsOf drops a bad row and droppedOf counts it from the same wire key', () => {
    const page = object({ items: rowsOf(object({ id: str })), dropped: field('items', droppedOf(object({ id: str }))) });
    expect(page({ items: [{ id: 'a' }, { id: 7 }, { id: 'b' }] })).toEqual({ items: [{ id: 'a' }, { id: 'b' }], dropped: 1 });
    expect(page({ items: [] })).toEqual({ items: [], dropped: 0 });
    expect(() => page({ items: 'x' })).toThrow(ShapeError);
  });

  it('object checks every key, ignores extra keys, and names the failing path', () => {
    const parse = object({ id: str, tags: arrayOf(str), owner: optional(object({ name: str })) });
    expect(parse({ id: 'a', tags: ['x'], extra: 1 })).toEqual({ id: 'a', tags: ['x'], owner: undefined });
    expect(() => parse({ id: 'a', tags: ['x', 2] })).toThrow('$.tags[1]: expected string');
    expect(() => parse({ id: 'a', tags: [], owner: {} })).toThrow('$.owner.name: expected string');
    expect(() => parse(null)).toThrow('$: expected object');
    expect(() => parse([])).toThrow('$: expected object');
  });
});

describe('field', () => {
  it('reads a snake_case wire key into a camelCase property and names the wire key in errors', () => {
    const parse = object({ liveUpdates: field('live_updates', bool), id: str });
    expect(parse({ live_updates: true, id: 'a' })).toEqual({ liveUpdates: true, id: 'a' });
    expect(() => parse({ liveUpdates: true, id: 'a' })).toThrow('$.live_updates');
  });
});

describe('nav entry path', () => {
  const entry = (path: string) => ({ id: 'a', label: 'A', group: 'g', path, icon: 'i' });
  it('accepts a path inside the console and rejects one that leaves it', async () => {
    const { parseNavEntry } = await import('./schemas');
    expect(parseNavEntry(entry('/wall')).path).toBe('/wall');
    for (const bad of ['//evil.example', '/\\evil.example', 'https://evil.example', 'wall']) expect(() => parseNavEntry(entry(bad))).toThrow();
  });
});
