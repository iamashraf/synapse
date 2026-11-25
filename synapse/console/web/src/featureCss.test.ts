/**
 * Feature CSS loads with its lazy chunk but then applies to the whole page, so every selector in it must carry a class
 * (README rule 8: prefix classes with the feature name). A bare element rule such as `h2:focus-visible` or
 * `input[aria-disabled="true"]` would restyle every screen once the feature was opened. The shell (app/) and ui/ CSS
 * load with the main bundle and may style elements on purpose.
 */
import { describe, expect, it } from 'vitest';

const files = import.meta.glob<string>('/src/features/**/*.css', { query: '?raw', import: 'default', eager: true });

/** Top-level comma split: commas inside :is()/:where()/:not() stay with their selector. */
function splitSelectors(list: string): string[] {
  const out: string[] = [];
  let depth = 0;
  let current = '';
  for (const ch of list) {
    if (ch === '(') depth++;
    if (ch === ')') depth--;
    if (ch === ',' && depth === 0) { out.push(current.trim()); current = ''; } else current += ch;
  }
  return [...out, current.trim()].filter(Boolean);
}

/** Every rule selector in a stylesheet, skipping at-rule preludes and keyframe steps. */
function selectorsOf(css: string): string[] {
  const clean = css.replace(/\/\*[\s\S]*?\*\//g, '').replace(/@keyframes[^{]*\{(?:[^{}]*\{[^{}]*\})*[^{}]*\}/g, '');
  return [...clean.matchAll(/([^{}]+)\{/g)].map((m) => (m[1] ?? '').trim()).filter((s) => !s.startsWith('@')).flatMap(splitSelectors);
}

const unscoped = (selector: string) => !selector.includes('.');

describe('feature CSS is scoped', () => {
  it('reads the feature stylesheets', () => {
    expect(Object.keys(files).length).toBeGreaterThan(20);
  });

  it('has no selector without a class', () => {
    const offenders = Object.entries(files).flatMap(([path, css]) => selectorsOf(css).filter(unscoped).map((s) => `${path}: ${s}`));
    expect(offenders).toEqual([]);
  });

  it('proves the scan: it catches bare element rules with state and keeps scoped ones', () => {
    const css = 'h2:focus-visible { x: 1 } input[aria-disabled="true"], .a select { x: 1 } @media (max-width: 1px) { button:hover { x: 1 } } @keyframes k { from { x: 1 } to { x: 2 } } .flows-editor :is(input, textarea)[aria-disabled="true"] { x: 1 }';
    expect(selectorsOf(css).filter(unscoped)).toEqual(['h2:focus-visible', 'input[aria-disabled="true"]', 'button:hover']);
  });
});
