import { afterEach, describe, expect, it, vi } from 'vitest';
import { DEFAULT_PREFS, demoHash, keyAction, loadPrefs, parseHash, savePrefs, slugOf, type Target } from './logic.ts';

describe('hash routes', () => {
  it('reads slug and time', () => {
    expect(parseHash('#/demo/build-a-tool?t=83')).toEqual({ view: 'demo', slug: 'build-a-tool', t: 83 });
    expect(parseHash('#/demo/x?t=-4')).toEqual({ view: 'demo', slug: 'x', t: null });
    expect(parseHash('#/demo/../etc')).toEqual({ view: 'library' });
    expect(parseHash('')).toEqual({ view: 'library' });
  });
  it('round-trips', () => {
    expect(parseHash(demoHash('a-b', { t: 12.7 }))).toEqual({ view: 'demo', slug: 'a-b', t: 12 });
  });
  it('takes the slug from the video file name', () => {
    expect(slugOf('media/build-a-tool.mp4')).toBe('build-a-tool');
    expect(slugOf('build-a-tool.mp4')).toBe('build-a-tool');
  });
});

describe('keyboard', () => {
  const k = (key: string, target: Target = 'other', mods = {}) => keyAction({ key, ctrlKey: false, metaKey: false, altKey: false, ...mods }, target);
  it('maps the player keys', () => {
    expect(k(' ')).toEqual({ kind: 'toggle' });
    expect(k('k')).toEqual({ kind: 'toggle' });
    expect(k('j')).toEqual({ kind: 'seek', by: -10 });
    expect(k('l')).toEqual({ kind: 'seek', by: 10 });
    expect(k('ArrowLeft')).toEqual({ kind: 'seek', by: -5 });
    expect(k('ArrowRight')).toEqual({ kind: 'seek', by: 5 });
    expect(k('ArrowUp')).toEqual({ kind: 'volume', by: 0.1 });
    expect(k('ArrowDown')).toEqual({ kind: 'volume', by: -0.1 });
    expect(k('f')).toEqual({ kind: 'fullscreen' });
    expect(k('c')).toBeNull();
    expect(k('m')).toEqual({ kind: 'mute' });
    expect(k('x')).toBeNull();
  });
  it('leaves keys to the focused control that owns them', () => {
    expect(k(' ', 'button')).toBeNull();
    expect(k('k', 'button')).toEqual({ kind: 'toggle' });
    expect(k('ArrowLeft', 'range')).toBeNull();
    expect(k(' ', 'video')).toBeNull();
    expect(k('k', 'text')).toBeNull();
    expect(k('ArrowDown', 'select')).toBeNull();
    expect(k('f', 'other', { metaKey: true })).toBeNull();
  });
});

describe('stored preferences', () => {
  afterEach(() => { localStorage.clear(); });
  it('round-trips and rejects bad values', () => {
    savePrefs({ volume: 0.4, muted: true, rate: 1.5, autoNext: true });
    expect(loadPrefs()).toEqual({ volume: 0.4, muted: true, rate: 1.5, autoNext: true });
    localStorage.setItem('synapse-demo-player:prefs', '{"volume":7,"rate":3,"autoNext":"yes"}');
    expect(loadPrefs()).toEqual(DEFAULT_PREFS);
  });
  it('works when storage throws', () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new Error('blocked'); });
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('blocked'); });
    expect(loadPrefs()).toEqual(DEFAULT_PREFS);
    expect(() => { savePrefs(DEFAULT_PREFS); }).not.toThrow();
  });
});
