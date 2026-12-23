/**
 * Tokens are the only source of visual values.
 * No file under src/ except styles/tokens.css may hold a raw colour, a px font size, a numeric font weight or a raw duration.
 */
import { describe, expect, it } from 'vitest';

const files = import.meta.glob<string>('/src/**/*.{ts,tsx,css}', { query: '?raw', import: 'default', eager: true });
const tokens = files['/src/styles/tokens.css'] ?? '';

const candidates = Object.entries(files).filter(
  ([path]) => path !== '/src/styles/tokens.css' && path !== '/src/styles/tokens.test.ts',
);

/** A hex colour, or rgb(), rgba(), hsl(), hsla(), hwb(), lab(), lch(), oklab(), oklch() or a bare named colour function. */
const RAW_COLOUR = /#[0-9a-fA-F]{3,8}(?![\w-])|\b(?:rgb|rgba|hsl|hsla|hwb|lab|lch|oklab|oklch)\s*\(/;
/** `font-size: 12px`, `font: 500 11px/16px ...`, or `fontSize: 12` in a style object. */
const RAW_FONT_SIZE = /font(?:-size)?\s*:[^;}{]*?\b\d+(?:\.\d+)?px|fontSize\s*:/;

/** `font-weight: 600`, `font: 500 var(--fs-sm)/...`, or `fontWeight: 600`. */
const RAW_FONT_WEIGHT = /font-weight\s*:\s*\d|font\s*:\s*\d{3}\b|fontWeight\s*:\s*\d/;
/** `transition: color 120ms`, `animation: x 2.4s ease-out`, `transition-duration: .2s`. */
const RAW_DURATION = /(?:transition|animation)[\w-]*\s*:[^;}{]*?(?:^|[\s,(])\.?\d+(?:\.\d+)?m?s\b/;

/** Removes comments so prose in a comment cannot trip the scan. */
function strip(source: string): string {
  return source.replace(/\/\*[\s\S]*?\*\//g, '').replace(/^\s*\/\/.*$/gm, '');
}

describe('tokens only', () => {
  it('reads real CSS, not an empty stub (otherwise every scan below would pass for nothing)', () => {
    const css = Object.entries(files).filter(([path]) => path.endsWith('.css'));
    expect(css.length).toBeGreaterThan(15);
    expect(css.every(([, source]) => source.length > 0)).toBe(true);
    expect(tokens).toContain('--bg-app');
  });

  it('has no raw colour outside tokens.css', () => {
    const offenders = candidates.filter(([, source]) => RAW_COLOUR.test(strip(source))).map(([path]) => path);
    expect(offenders).toEqual([]);
  });

  it('has no px font size outside tokens.css', () => {
    const offenders = candidates.filter(([, source]) => RAW_FONT_SIZE.test(strip(source))).map(([path]) => path);
    expect(offenders).toEqual([]);
  });

  it('has no numeric font weight outside tokens.css', () => {
    const offenders = candidates.filter(([, source]) => RAW_FONT_WEIGHT.test(strip(source))).map(([path]) => path);
    expect(offenders).toEqual([]);
  });

  it('has no raw duration in a transition or animation outside tokens.css', () => {
    // base.css: the reduced-motion reset (.001ms). Thread.css: the typing dots' own 1 s cycle and stagger.
    const allowed = ['/src/styles/base.css', '/src/ui/Thread.css'];
    const offenders = candidates.filter(([path, source]) => !allowed.includes(path) && RAW_DURATION.test(strip(source))).map(([path]) => path);
    expect(offenders).toEqual([]);
  });

  it('proves the weight and duration scans work', () => {
    for (const bad of ['font-weight: 600', 'font: 500 var(--fs-sm)/1 var(--font-mono)', 'const s = { fontWeight: 600 }']) expect(RAW_FONT_WEIGHT.test(bad), bad).toBe(true);
    for (const bad of ['animation: wall-fade 2.4s ease-out', 'transition: color 120ms var(--ease)', 'transition-duration: .2s']) expect(RAW_DURATION.test(bad), bad).toBe(true);
    for (const fine of ['font-weight: var(--fw-semibold)', 'font: var(--fw-medium) var(--fs-xs) / var(--lh-xs) var(--font-mono)', 'animation: spin var(--delay-spin) linear infinite', 'transition: background var(--dur-1) var(--ease)']) {
      expect(RAW_FONT_WEIGHT.test(fine) || RAW_DURATION.test(fine), fine).toBe(false);
    }
  });

  it('proves the scan works: it catches each kind of literal', () => {
    for (const bad of ['color: #fff', 'color: #1F5BC4;', 'background: rgba(0,0,0,.5)', 'x: hsl(10 20% 30%)']) {
      expect(RAW_COLOUR.test(bad), bad).toBe(true);
    }
    for (const bad of ['font-size: 12px', 'font: 500 11px/16px sans', 'const s = { fontSize: 12 }']) {
      expect(RAW_FONT_SIZE.test(bad), bad).toBe(true);
    }
    for (const fine of ['color: var(--text)', 'href="#main"', 'font-size: var(--fs-md)', 'width: 24px', 'color-mix(in srgb, var(--text) 40%, transparent)']) {
      expect(RAW_COLOUR.test(fine) || RAW_FONT_SIZE.test(fine), fine).toBe(false);
    }
  });
});


function blocks(css: string): Map<string, string> {
  const found = new Map<string, string>();
  for (const match of strip(css).matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    found.set((match[1] ?? '').trim(), match[2] ?? '');
  }
  return found;
}

function names(body: string): string[] {
  return [...body.matchAll(/(--[\w-]+)\s*:/g)].map((m) => m[1] ?? '');
}

describe('tokens.css theme blocks', () => {
  const all = blocks(tokens);
  const light = all.get(':root') ?? '';
  const darkAttr = all.get(':root[data-theme="dark"]') ?? '';
  const darkMedia = all.get(':root:not([data-theme="light"])') ?? '';

  /** Colour tokens: those whose light value is a hex. These are what a dark theme must redefine. */
  const colourTokens = [...light.matchAll(/(--[\w-]+)\s*:\s*#[0-9a-fA-F]{3,8}/g)].map((m) => m[1] ?? '');

  it('finds the three blocks', () => {
    expect(light).not.toBe('');
    expect(darkAttr).not.toBe('');
    expect(darkMedia).not.toBe('');
  });

  it('redefines every colour token in the dark theme, by attribute and by system setting', () => {
    expect(colourTokens.length).toBeGreaterThan(30);
    for (const block of [darkAttr, darkMedia]) {
      const defined = new Set(names(block));
      expect(colourTokens.filter((token) => !defined.has(token))).toEqual([]);
    }
  });

  it('gives both dark blocks the same tokens', () => {
    expect(new Set(names(darkAttr))).toEqual(new Set(names(darkMedia)));
  });

  it('defines every var(--token) that a component uses', () => {
    const defined = new Set(names(tokens));
    const used = new Set<string>();
    for (const [, source] of candidates) {
      for (const match of strip(source).matchAll(/var\((--[\w-]+)/g)) used.add(match[1] ?? '');
    }
    // These are set by the component that reads them (tone classes, spine colours, fonts, canvas node kind colour, the canvas text-scale undo and label drop, the Grid minimum), not by tokens.css.
    // Base UI's positioner sets the anchor and available sizes on each popup (ui/Popup.css reads them).
    const local = new Set(['--fg', '--bg', '--bd', '--sp', '--nk', '--grid-min', '--canvas-u', '--attach-drop', '--anchor-width', '--available-width', '--available-height',
      // Set on the Base UI tabs indicator and popup positioner (Tabs.css, Popup.css).
      '--active-tab-left', '--active-tab-width', '--transform-origin',
      // ui/motion.css tokens, and values the pointer hooks and Button set per element.
      '--dur-hold', '--scale-pop', '--squash-x', '--pull', '--mx', '--my', '--tilt', '--prog']);
    expect([...used].filter((name) => !defined.has(name) && !local.has(name))).toEqual([]);
  });
});
