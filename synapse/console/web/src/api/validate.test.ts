import { describe, expect, it } from 'vitest';
import { arrayOf, bool, literal, num, object, optional, ShapeError, str } from './validate';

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

  it('object checks every key, ignores extra keys, and names the failing path', () => {
    const parse = object({ id: str, tags: arrayOf(str), owner: optional(object({ name: str })) });
    expect(parse({ id: 'a', tags: ['x'], extra: 1 })).toEqual({ id: 'a', tags: ['x'], owner: undefined });
    expect(() => parse({ id: 'a', tags: ['x', 2] })).toThrow('$.tags[1]: expected string');
    expect(() => parse({ id: 'a', tags: [], owner: {} })).toThrow('$.owner.name: expected string');
    expect(() => parse(null)).toThrow('$: expected object');
    expect(() => parse([])).toThrow('$: expected object');
  });
});
