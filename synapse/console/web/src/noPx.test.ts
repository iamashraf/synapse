// At the root: it scans the console and the customer page together.
/**
 * No static pixel sizes: lengths are rem, em, %, ch, viewport units, clamp/min/max or tokens, so the UI follows the
 * reader's text size and the window. Allowed px: 0 and 1, hairline borders and outlines, shadows, and the stroke
 * tokens (--bw, --bw-2, --spine, --ring, --ring-offset) plus --attach-label-w (flow canvas geometry, in canvas px).
 */
import { describe, expect, it } from 'vitest';

const files = {
  ...import.meta.glob<string>('/src/**/*.{ts,tsx,css}', { query: '?raw', import: 'default', eager: true }),
  ...import.meta.glob<string>('/customer/src/**/*.{ts,tsx,css}', { query: '?raw', import: 'default', eager: true }),
};

/**
 * Files that held px when the rule came in, with their count. A file may only go down. Each is a screen owned by
 * features/ work: convert it, then delete its line here.
 */
const KNOWN: Readonly<Record<string, number>> = {
  '/src/features/agents/AgentsScreen.css': 1,
  '/src/features/alerts/AlertsScreen.css': 1,
  '/src/features/answers/answers.css': 2,
  '/src/features/approvals/approvals.css': 4,
  '/src/features/builder/workspace/workspace.css': 3,
  '/src/features/desk/desk.css': 3,
  '/src/features/documents/documents.css': 1,
  '/src/features/flows/FlowEditorScreen.css': 3,
  '/src/features/flows/canvas/FlowCanvas.css': 5,
  '/src/features/flows/editor/Chrome.css': 5,
  '/src/features/flows/editor/Inspector.css': 1,
  '/src/features/health/HealthScreen.css': 4,
  '/src/features/quality/quality.css': 2,
  '/src/features/queue/QueueScreen.css': 2,
  '/src/features/team/TeamScreen.css': 2,
  '/src/features/users/UsersScreen.css': 1,
  '/src/features/wall/CallDetailScreen.tsx': 1,
  '/src/features/wall/detail.css': 4,
  '/src/features/wall/wall.css': 2,
};

const KEEP = /^\s*(?:--shadow[\w-]*|box-shadow|text-shadow|border(?!-radius)[\w-]*|outline[\w-]*|--bw[\w-]*|--spine|--ring[\w-]*|--attach-label-w)\s*:/;
const PX = /(?<![\w.-])-?(\d*\.?\d+)px\b/g;

/** The px lengths in a source, comments and allowed declarations removed. */
function staticPx(source: string): string[] {
  const code = source.replace(/\/\*[\s\S]*?\*\//g, '').replace(/^\s*\/\/.*$/gm, '');
  return code
    .split(/[;{}]/)
    .filter((part) => !KEEP.test(part))
    .flatMap((part) => [...part.matchAll(PX)].filter((m) => Number(m[1]) > 1).map((m) => m[0]));
}

describe('no static px', () => {
  it('reads both apps', () => {
    expect(Object.keys(files).some((p) => p.startsWith('/customer/src/styles/'))).toBe(true);
    expect(Object.keys(files).filter((p) => p.endsWith('.css')).length).toBeGreaterThan(30);
  });

  it('catches px sizes and lets hairlines and shadows through', () => {
    for (const bad of ['width: 24px', 'padding:2px 8px', '@media (max-width: 767.98px) {', 'top:-80px', 'const q = "(min-width: 900px)"']) expect(staticPx(bad), bad).not.toEqual([]);
    for (const fine of ['border: 1px solid var(--line)', 'border-left:3px solid red', 'outline: 2px solid', 'box-shadow: 0 8px 24px x', '--shadow-pop: 0 8px 24px x', '--bw-2: 2px', 'width: 1px', 'width: 1.5rem', '/* 44 px */']) {
      expect(staticPx(fine), fine).toEqual([]);
    }
  });

  it('has no px outside the allowed cases, and the known files only shrink', () => {
    const over = Object.entries(files)
      .filter(([path]) => !/\.test\.tsx?$/.test(path))
      .map(([path, source]) => [path, staticPx(source).length] as const)
      .filter(([path, n]) => n > (KNOWN[path] ?? 0));
    expect(over).toEqual([]);
  });
});
