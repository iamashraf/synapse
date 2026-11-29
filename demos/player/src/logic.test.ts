import { afterEach, describe, expect, it, vi } from 'vitest';
import { activeChapter, activeCue, DEFAULT_PREFS, demoHash, keyAction, loadPrefs, parseHash, savePrefs, type Target } from './logic.ts';

const cues = [{ id: 'a', text: 'A', start: 0, end: 3 }, { id: 'b', text: 'B', start: 3, end: 7.5 }];

describe('caption sync', () => {
  it('picks the cue whose span holds the time, start inclusive and end exclusive', () => {
    expect(activeCue(cues, 0)?.id).toBe('a');
    expect(activeCue(cues, 2.99)?.id).toBe('a');
    expect(activeCue(cues, 3)?.id).toBe('b');
    expect(activeCue(cues, 7.5)).toBeNull();
    expect(activeCue([], 1)).toBeNull();
  });
  it('picks the last chapter that started', () => {
    const ch = [{ title: 'x', start: 5 }, { title: 'y', start: 60 }];
    expect(activeChapter(ch, 1)).toBe(-1);
    expect(activeChapter(ch, 5)).toBe(0);
    expect(activeChapter(ch, 61)).toBe(1);
  });
});

describe('hash routes', () => {
  it('reads slug, time and tab', () => {
    expect(parseHash('#/demo/transfer-and-coach?t=83')).toEqual({ view: 'demo', slug: 'transfer-and-coach', t: 83, tab: null });
    expect(parseHash('#/demo/x?tab=guide')).toEqual({ view: 'demo', slug: 'x', t: null, tab: 'guide' });
    expect(parseHash('#/demo/x?t=-4&tab=evil')).toEqual({ view: 'demo', slug: 'x', t: null, tab: null });
    expect(parseHash('#/demo/../etc')).toEqual({ view: 'library' });
    expect(parseHash('')).toEqual({ view: 'library' });
  });
  it('round-trips', () => {
    expect(parseHash(demoHash('a-b', { t: 12.7, tab: 'guide' }))).toEqual({ view: 'demo', slug: 'a-b', t: 12, tab: 'guide' });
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
    expect(k('c')).toEqual({ kind: 'captions' });
    expect(k('m')).toEqual({ kind: 'mute' });
    expect(k('x')).toBeNull();
  });
  it('leaves keys to the focused control that owns them', () => {
    expect(k(' ', 'button')).toBeNull(); // the button's own click
    expect(k('k', 'button')).toEqual({ kind: 'toggle' });
    expect(k('ArrowLeft', 'range')).toBeNull(); // the slider moves itself
    expect(k(' ', 'video')).toBeNull(); // native controls
    expect(k('k', 'text')).toBeNull();
    expect(k('ArrowDown', 'select')).toBeNull();
    expect(k('f', 'other', { metaKey: true })).toBeNull();
  });
});

describe('stored preferences', () => {
  afterEach(() => { localStorage.clear(); });
  it('round-trips and rejects bad values', () => {
    savePrefs({ volume: 0.4, muted: true, rate: 1.5, captions: false, autoNext: true });
    expect(loadPrefs()).toEqual({ volume: 0.4, muted: true, rate: 1.5, captions: false, autoNext: true });
    localStorage.setItem('synapse-demo-player:prefs', '{"volume":7,"rate":3,"captions":"yes"}');
    expect(loadPrefs()).toEqual(DEFAULT_PREFS);
  });
  it('works when storage throws', () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new Error('blocked'); });
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('blocked'); });
    expect(loadPrefs()).toEqual(DEFAULT_PREFS);
    expect(() => { savePrefs(DEFAULT_PREFS); }).not.toThrow();
  });
});
