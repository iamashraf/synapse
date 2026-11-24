import { afterEach, describe, expect, it, vi } from 'vitest';
import { loadLayout, saveLayout } from './layoutStore';

const ids = new Set(['a', 'b']);
const layout = { a: { x: 1, y: 2 }, b: { x: 3, y: 4 } };
const raw = 'synapse.flow-layout.v1:u1:f@v1';

afterEach(() => { window.localStorage.clear(); vi.restoreAllMocks(); });

describe('layoutStore', () => {
  it('returns what was saved, for the same user, flow and version only', () => {
    saveLayout('u1', 'f', 'v1', layout);
    expect(loadLayout('u1', 'f', 'v1', ids)).toEqual(layout);
    expect(loadLayout('u2', 'f', 'v1', ids)).toBeNull();
    expect(loadLayout('u1', 'f', 'v2', ids)).toBeNull();
  });

  it.each([
    ['corrupt JSON', '{nope'],
    ['an array', '[1]'],
    ['a string', '"x"'],
    ['a non-number coordinate', '{"a":{"x":"1","y":2}}'],
    ['an infinite coordinate', '{"a":{"x":1e999,"y":2}}'],
  ])('returns null for %s and does not throw', (_name, text) => {
    window.localStorage.setItem(raw, text);
    expect(loadLayout('u1', 'f', 'v1', ids)).toBeNull();
  });

  it('drops steps that are gone and keeps a partial layout as it is', () => {
    saveLayout('u1', 'f', 'v1', { a: { x: 1, y: 2 }, gone: { x: 9, y: 9 } });
    expect(loadLayout('u1', 'f', 'v1', ids)).toEqual({ a: { x: 1, y: 2 } });
  });

  it('survives a localStorage that throws', () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new Error('blocked'); });
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('blocked'); });
    expect(() => { saveLayout('u1', 'f', 'v1', layout); }).not.toThrow();
    expect(loadLayout('u1', 'f', 'v1', ids)).toBeNull();
  });
});
