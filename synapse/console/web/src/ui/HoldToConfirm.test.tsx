import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { HoldToConfirm, HOLD_MS } from './HoldToConfirm';
import css from './HoldToConfirm.css?raw';

function reduced(on: boolean) {
  vi.stubGlobal('matchMedia', (query: string) => ({ matches: on && query.includes('reduced-motion'), media: query, addEventListener: () => undefined, removeEventListener: () => undefined }));
}
beforeEach(() => { vi.useFakeTimers(); reduced(false); });
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); });

describe('HoldToConfirm', () => {
  it('confirms once after a full hold and not before', () => {
    const onConfirm = vi.fn();
    render(<HoldToConfirm onConfirm={onConfirm} label="Hold to confirm" />);
    const b = screen.getByRole('button', { name: 'Hold to confirm' });
    fireEvent.pointerDown(b);
    expect(b.hasAttribute('data-holding')).toBe(true);
    act(() => { vi.advanceTimersByTime(HOLD_MS - 1); });
    expect(onConfirm).not.toHaveBeenCalled();
    act(() => { vi.advanceTimersByTime(1); });
    expect(onConfirm).toHaveBeenCalledTimes(1);
    expect(b.hasAttribute('data-holding')).toBe(false);
  });

  it('cancels when the pointer is released or leaves', () => {
    const onConfirm = vi.fn();
    render(<HoldToConfirm onConfirm={onConfirm} label="Hold" />);
    const b = screen.getByRole('button');
    fireEvent.pointerDown(b);
    act(() => { vi.advanceTimersByTime(600); });
    fireEvent.pointerUp(b);
    act(() => { vi.advanceTimersByTime(2000); });
    fireEvent.pointerDown(b);
    fireEvent.pointerLeave(b);
    act(() => { vi.advanceTimersByTime(2000); });
    expect(onConfirm).not.toHaveBeenCalled();
  });

  it('a click alone does nothing', () => {
    const onConfirm = vi.fn();
    render(<HoldToConfirm onConfirm={onConfirm} label="Hold" />);
    fireEvent.click(screen.getByRole('button'));
    act(() => { vi.advanceTimersByTime(2000); });
    expect(onConfirm).not.toHaveBeenCalled();
  });

  it('holds a key too, and a repeat does not restart it', () => {
    const onConfirm = vi.fn();
    render(<HoldToConfirm onConfirm={onConfirm} label="Hold" />);
    const b = screen.getByRole('button');
    fireEvent.keyDown(b, { key: ' ' });
    act(() => { vi.advanceTimersByTime(1000); });
    fireEvent.keyDown(b, { key: ' ', repeat: true });
    act(() => { vi.advanceTimersByTime(200); });
    expect(onConfirm).toHaveBeenCalledTimes(1);
  });

  it('does not start while blocked', () => {
    const onConfirm = vi.fn();
    render(<HoldToConfirm onConfirm={onConfirm} label="Hold" disabledReason="Type the name" />);
    fireEvent.pointerDown(screen.getByRole('button'));
    act(() => { vi.advanceTimersByTime(2000); });
    expect(onConfirm).not.toHaveBeenCalled();
  });

  it('is not drawn under reduced motion', () => {
    reduced(true);
    render(<HoldToConfirm onConfirm={() => undefined} label="Hold" />);
    expect(screen.queryByRole('button')).toBeNull();
  });

  it.each([['pointercancel', (b: HTMLElement) => fireEvent.pointerCancel(b)], ['blur', (b: HTMLElement) => fireEvent.blur(b)]])('cancels on %s mid-hold', (_n, act1) => {
    const onConfirm = vi.fn();
    render(<HoldToConfirm onConfirm={onConfirm} label="Hold" />);
    const b = screen.getByRole('button');
    fireEvent.pointerDown(b);
    act(() => { vi.advanceTimersByTime(600); });
    act1(b);
    expect(b.hasAttribute('data-holding')).toBe(false);
    act(() => { vi.advanceTimersByTime(2000); });
    expect(onConfirm).not.toHaveBeenCalled();
  });

  it('does not confirm after unmount mid-hold', () => {
    const onConfirm = vi.fn();
    const { unmount } = render(<HoldToConfirm onConfirm={onConfirm} label="Hold" />);
    fireEvent.pointerDown(screen.getByRole('button'));
    unmount();
    act(() => { vi.advanceTimersByTime(2000); });
    expect(onConfirm).not.toHaveBeenCalled();
  });

  it('ignores the right and middle mouse buttons and the long-press menu', () => {
    const onConfirm = vi.fn();
    render(<HoldToConfirm onConfirm={onConfirm} label="Hold" />);
    const b = screen.getByRole('button');
    fireEvent.pointerDown(b, { button: 2 });
    fireEvent.pointerDown(b, { button: 1 });
    act(() => { vi.advanceTimersByTime(2000); });
    expect(onConfirm).not.toHaveBeenCalled();
    expect(fireEvent.contextMenu(b)).toBe(false);
  });

  it('a touch long-press is not stolen by the browser (no scroll, selection or callout)', () => {
    expect(css).toMatch(/touch-action: none/);
    expect(css).toMatch(/user-select: none/);
    expect(css).toMatch(/-webkit-touch-callout: none/);
  });
});
