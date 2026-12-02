import { render, screen } from '@testing-library/react';
import { createRef } from 'react';
import { describe, expect, it } from 'vitest';
import { PageHeader } from './PageHeader';

const screens = import.meta.glob<string>('/src/features/**/*.tsx', { query: '?raw', import: 'default', eager: true });
// Full-page forms outside the shell (no nav, own card layout) and the flow editor's ruled toolbar keep their own h1.
const ownHeading = ['/src/features/login/LoginScreen.tsx', '/src/features/activate/ActivateScreen.tsx', '/src/features/settings/SetPasswordScreen.tsx', '/src/features/flows/FlowEditorScreen.tsx', '/src/features/builder/workspace/WorkspaceScreen.tsx'];

describe('PageHeader', () => {
  it('puts the back link, the title with its status, the sentence and the actions in one header', () => {
    render(<PageHeader title="Call a210" back={<a href="/wall">Wall</a>} status={<span>Live</span>} actions={<button type="button">Copy</button>}>Started 14:02</PageHeader>);
    const header = screen.getByRole('heading', { level: 1, name: 'Call a210' }).closest('.page-h');
    expect(header?.querySelector('.page-h-back a')?.textContent).toBe('Wall');
    expect(header?.querySelector('.page-h-status')?.textContent).toBe('Live');
    expect(header?.textContent).toContain('Started 14:02');
    expect(header?.querySelector('button')?.textContent).toBe('Copy');
  });

  it('makes the title a focus target only when asked', () => {
    const ref = createRef<HTMLHeadingElement>();
    const { rerender } = render(<PageHeader title="Settings" headingRef={ref} />);
    expect(ref.current?.getAttribute('tabindex')).toBe('-1');
    rerender(<PageHeader title="Settings" />);
    expect(screen.getByRole('heading', { level: 1 }).hasAttribute('tabindex')).toBe(false);
  });

  it('is the only h1 in shell screens, so the gap under every header is the same', () => {
    expect(Object.keys(screens).length).toBeGreaterThan(20);
    const own = Object.entries(screens).filter(([path, source]) => !path.endsWith('.test.tsx') && !ownHeading.includes(path) && /<h1[\s>]/.test(source)).map(([path]) => path);
    expect(own).toEqual([]);
  });
});
