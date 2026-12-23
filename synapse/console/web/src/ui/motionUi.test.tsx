import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { Button } from './Button';
import { ConfirmDialog } from './ConfirmDialog';
import { HOLD_MS } from './HoldToConfirm';
import { SkeletonHandoff } from './Skeleton';
import { Tabs } from './Tabs';

function reduced(on: boolean) {
  vi.stubGlobal('matchMedia', (query: string) => ({ matches: on && query.includes('reduced-motion'), media: query, addEventListener: () => undefined, removeEventListener: () => undefined }));
}
beforeEach(() => { reduced(false); });
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); });

describe('Button progress', () => {
  const steps = ['Reading the file', 'Uploading', 'Stored as a draft'];
  it('shows the current real stage, announces it, and keeps every label for a stable width', () => {
    const { container } = render(<Button loading progress={{ steps, step: 1 }}>Upload</Button>);
    expect(screen.getByRole('status').textContent).toBe('Uploading');
    expect(container.querySelectorAll('.btn-prog-l')).toHaveLength(3);
    expect(container.querySelector('.btn-prog-l.on')?.textContent).toBe('Uploading');
    expect(container.querySelector<HTMLElement>('.btn-prog-fill')?.style.getPropertyValue('--prog')).toBe(String(2 / 3));
  });
  it('is the plain label when not loading', () => {
    render(<Button progress={{ steps, step: 0 }}>Upload</Button>);
    expect(screen.getByRole('button', { name: 'Upload' })).toBeTruthy();
    expect(screen.queryByRole('status')).toBeNull();
  });
});

describe('ConfirmDialog hold', () => {
  const dialog = (extra: Partial<Parameters<typeof ConfirmDialog>[0]> = {}) => {
    const onConfirm = vi.fn();
    render(<ConfirmDialog open title="Withdraw?" consequence="Gone." confirmLabel="Withdraw document" tone="danger" hold onConfirm={onConfirm} onCancel={() => undefined} {...extra} />);
    return onConfirm;
  };
  it('keeps the plain confirm button, says both ways in a live line, and confirms on a full hold', () => {
    vi.useFakeTimers();
    const onConfirm = dialog();
    const d = screen.getByRole('dialog');
    expect(within(d).getByText('Hold to confirm, or press Withdraw document.').getAttribute('aria-live')).toBe('polite');
    fireEvent.pointerDown(within(d).getByRole('button', { name: 'Hold to confirm' }));
    act(() => { vi.advanceTimersByTime(HOLD_MS); });
    expect(onConfirm).toHaveBeenCalledTimes(1);
  });
  it('the plain button still confirms by click', () => {
    const onConfirm = dialog();
    fireEvent.click(screen.getByRole('button', { name: 'Withdraw document' }));
    expect(onConfirm).toHaveBeenCalledTimes(1);
  });
  it('a hold cannot confirm while the typed name is missing', () => {
    vi.useFakeTimers();
    const onConfirm = dialog({ requireText: 'wire-fees' });
    fireEvent.pointerDown(screen.getByRole('button', { name: 'Hold to confirm' }));
    act(() => { vi.advanceTimersByTime(HOLD_MS * 2); });
    expect(onConfirm).not.toHaveBeenCalled();
  });
  it('reduced motion: no hold button, no hold hint, plain confirm only', () => {
    reduced(true);
    dialog();
    expect(screen.queryByRole('button', { name: 'Hold to confirm' })).toBeNull();
    expect(screen.queryByText(/Hold to confirm, or press/)).toBeNull();
    expect(screen.getByRole('button', { name: 'Withdraw document' })).toBeTruthy();
  });
  it('without hold nothing changes', () => {
    dialog({ hold: false });
    expect(screen.queryByRole('button', { name: 'Hold to confirm' })).toBeNull();
  });
});

describe('SkeletonHandoff', () => {
  const view = (loading: boolean) => <SkeletonHandoff loading={loading} skeleton={<p>skeleton</p>}>{loading ? null : <p>content</p>}</SkeletonHandoff>;
  it('overlays the skeleton over the content, then removes it', () => {
    vi.useFakeTimers();
    const { rerender, container } = render(view(true));
    expect(screen.getByText('skeleton')).toBeTruthy();
    rerender(view(false));
    expect(screen.getByText('content')).toBeTruthy();
    expect(container.querySelector('.handoff-out.leaving')?.getAttribute('aria-hidden')).toBe('true');
    act(() => { vi.advanceTimersByTime(250); });
    expect(screen.queryByText('skeleton')).toBeNull();
  });
  it('removes the skeleton at once under reduced motion', () => {
    reduced(true);
    const { rerender } = render(view(true));
    rerender(view(false));
    expect(screen.queryByText('skeleton')).toBeNull();
  });
});

describe('Tabs indicator', () => {
  it('has one gliding indicator that is not a tab', () => {
    const { container } = render(<Tabs label="Demo" tabs={[{ id: 'a', label: 'A', content: 'a' }, { id: 'b', label: 'B', content: 'b' }]} />);
    expect(container.querySelectorAll('.tabs-ind')).toHaveLength(1);
    expect(screen.getAllByRole('tab')).toHaveLength(2);
  });
});
