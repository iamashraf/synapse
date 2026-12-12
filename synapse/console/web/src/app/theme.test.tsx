import { act, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ThemeProvider, useTheme } from './theme';

function Resolved() {
  return <p>{useTheme().resolved}</p>;
}

describe('ThemeProvider', () => {
  afterEach(() => { vi.restoreAllMocks(); });

  it('follows the system colour scheme while the choice is "system", and clears data-theme on unmount', () => {
    let listener: (() => void) | undefined;
    const query = { matches: false, media: '', addEventListener: (_: string, fn: () => void) => { listener = fn; }, removeEventListener: () => { listener = undefined; } };
    vi.spyOn(window, 'matchMedia').mockImplementation(() => query as unknown as MediaQueryList);
    const view = render(<ThemeProvider userId="u-theme"><Resolved /></ThemeProvider>);
    expect(screen.getByText('light')).toBeTruthy();
    query.matches = true;
    act(() => { listener?.(); });
    expect(screen.getByText('dark')).toBeTruthy();
    document.documentElement.setAttribute('data-theme', 'dark');
    view.unmount();
    expect(document.documentElement.hasAttribute('data-theme')).toBe(false);
    expect(listener).toBeUndefined();
  });
});
