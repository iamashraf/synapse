// At the root (spec 6.2 lets root tests import any layer): it ties a styles token to a feature constant.
import { expect, it } from 'vitest';
import tokens from '@/styles/tokens.css?raw';
import canvasCss from '@/features/flows/canvas/FlowCanvas.css?raw';
import { ATTACH_STEP, LABEL_W } from '@/features/flows/canvas/constants';

it('the tool label is as wide as one attachment step, in the layout and in the CSS token', () => {
  expect(LABEL_W).toBe(ATTACH_STEP);
  expect(tokens).toContain(`--attach-label-w: ${String(LABEL_W)}px;`);
  expect(canvasCss).toMatch(/\.flows-canvas-attach-label\s*\{[^}]*width:\s*var\(--attach-label-w\)/);
});
