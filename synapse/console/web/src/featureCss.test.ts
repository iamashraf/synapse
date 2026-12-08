/**
 * Feature CSS loads with its lazy chunk but then applies to the whole page, so every selector in it must carry a class
 * (README rule 8: prefix classes with the feature name). A bare element rule such as `h2:focus-visible` or
 * `input[aria-disabled="true"]` would restyle every screen once the feature was opened. The shell (app/) and ui/ CSS
 * load with the main bundle and may style elements on purpose.
 */
import { describe, expect, it } from 'vitest';

const files = import.meta.glob<string>('/src/features/**/*.css', { query: '?raw', import: 'default', eager: true });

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

/** Px other than 1px hairlines, outside shadows. */
const pxOf = (css: string) => css.replace(/\/\*[\s\S]*?\*\//g, '').replace(/box-shadow:[^;}]*/g, '')
  .match(/(?<![\w.])\d*\.?\d+px/g)?.filter((v) => v !== '1px') ?? [];

/** Owner rule: no static pixel sizes in screens, so layouts follow the text size. The flow canvas is exempt: its node
 *  geometry is shared with the layout code in features/flows/canvas. */
describe('feature CSS sizes in relative units', () => {
  it('uses no px but 1px hairlines and shadows', () => {
    const bad = Object.entries(files).filter(([path]) => !path.endsWith('/FlowCanvas.css')).flatMap(([path, css]) => pxOf(css).map((v) => `${path}: ${v}`));
    expect(bad).toEqual([]);
  });

  it('proves the scan', () => {
    expect(pxOf('.a { width: 12px; border: 1px solid; box-shadow: 0 2px 4px red; margin: 1.5rem; top: -2px }')).toEqual(['12px', '2px']);
  });
});
