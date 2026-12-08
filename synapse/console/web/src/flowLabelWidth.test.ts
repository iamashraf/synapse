// At the root: it ties a styles token to a feature constant.
import { expect, it } from 'vitest';
import tokens from '@/styles/tokens.css?raw';
import canvasCss from '@/features/flows/canvas/FlowCanvas.css?raw';
import { ATTACH_STEP, LABEL_W } from '@/features/flows/canvas/constants';

it('the tool label is as wide as one attachment step, in the layout and in the CSS token', () => {
  expect(LABEL_W).toBe(ATTACH_STEP);
  expect(tokens).toContain(`--attach-label-w: ${String(LABEL_W)}px;`);
  expect(canvasCss).toMatch(/\.flows-canvas-attach-label\s*\{[^}]*width:\s*var\(--attach-label-w\)/);
});

it('the canvas undoes the text scale with the same values as the tokens', () => {
  const block = /\.flows-canvas \.react-flow__viewport \{([^}]*)\}/.exec(canvasCss)?.[1] ?? '';
  const pairs = [...block.matchAll(/(--[a-z0-9-]+): calc\(([.\d]+rem) \* var\(--canvas-u, 1\)\)/g)];
  expect(pairs.length).toBeGreaterThan(10);
  for (const [, name = '', value = ''] of pairs) expect(tokens).toContain(`${name}: ${value};`);
});
