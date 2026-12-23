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
  it('shows the current real stage, announces it, and keeps every label and the idle label in one grid for a stable width', () => {
    const { container } = render(<Button loading progress={{ steps, step: 1, reserve: ['A long landed label'] }}>Upload</Button>);
    expect(screen.getByRole('status').textContent).toBe('Uploading');
    expect(container.querySelectorAll('.btn-prog-l')).toHaveLength(5);
    expect(container.querySelector('.btn-prog-l.on')?.textContent).toBe('Uploading');
    expect(container.querySelectorAll('.btn-prog-l[aria-hidden="true"]')).toHaveLength(4);
    expect(container.querySelector<HTMLElement>('.btn-prog-fill')?.style.getPropertyValue('--prog')).toBe(String(2 / 3));
  });
  it('idle: the plain label is the name, in the same grid, and the live region is already mounted and empty', () => {
    const { container } = render(<Button progress={{ steps, step: 0 }}>Upload</Button>);
    expect(screen.getByRole('button', { name: 'Upload' })).toBeTruthy();
    expect(screen.getByRole('status').textContent).toBe('');
    expect(container.querySelector('.btn-prog-l.on')?.textContent).toBe('Upload');
    expect(container.querySelector('.btn-prog-fill')).toBeNull();
  });
  it('announces the first stage: the region stays mounted and only its text changes', () => {
    const { rerender } = render(<Button progress={{ steps, step: 0 }}>Upload</Button>);
    const region = screen.getByRole('status');
    rerender(<Button loading progress={{ steps, step: 0 }}>Upload</Button>);
    expect(screen.getByRole('status')).toBe(region);
    expect(region.textContent).toBe('Reading the file');
  });
  it('two equal stage labels do not clash on a key', () => {
    const err = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    render(<Button loading progress={{ steps: ['Sending', 'Sending'], step: 1 }}>Approve</Button>);
    expect(err).not.toHaveBeenCalled();
    err.mockRestore();
  });
});

describe('ConfirmDialog hold', () => {
  const dialog = (extra: Partial<Parameters<typeof ConfirmDialog>[0]> = {}) => {
    const onConfirm = vi.fn();
    render(<ConfirmDialog open title="Withdraw?" consequence="Gone." confirmLabel="Withdraw document" tone="danger" hold onConfirm={onConfirm} onCancel={() => undefined} {...extra} />);
    return onConfirm;
  };
  it('keeps the plain confirm button, says both ways in a plain line, and confirms on a full hold', () => {
    vi.useFakeTimers();
    const onConfirm = dialog();
    const d = screen.getByRole('dialog');
    expect(within(d).getByText('Hold to confirm, or press Withdraw document.').hasAttribute('aria-live')).toBe(false);
    fireEvent.pointerDown(within(d).getByRole('button', { name: 'Hold to withdraw document' }));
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
    fireEvent.pointerDown(screen.getByRole('button', { name: 'Hold to withdraw document' }));
    act(() => { vi.advanceTimersByTime(HOLD_MS * 2); });
    expect(onConfirm).not.toHaveBeenCalled();
  });
  it('reduced motion: no hold button, no hold hint, plain confirm only', () => {
    reduced(true);
    dialog();
    expect(screen.queryByRole('button', { name: /^Hold to/ })).toBeNull();
    expect(screen.queryByText(/Hold to confirm, or press/)).toBeNull();
    expect(screen.getByRole('button', { name: 'Withdraw document' })).toBeTruthy();
  });
  it('without hold nothing changes', () => {
    dialog({ hold: false });
    expect(screen.queryByRole('button', { name: /^Hold to/ })).toBeNull();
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

describe('SkeletonHandoff cached remount', () => {
  it('does not fade content in when it was never loading', () => {
    const { container } = render(<SkeletonHandoff loading={false} skeleton={<p>skeleton</p>}>{<p>content</p>}</SkeletonHandoff>);
    expect(container.querySelector('.handoff-in')?.classList.contains('fade')).toBe(false);
  });
  it('fades in after a real load', () => {
    const { container, rerender } = render(<SkeletonHandoff loading skeleton={<p>skeleton</p>}>{null}</SkeletonHandoff>);
    rerender(<SkeletonHandoff loading={false} skeleton={<p>skeleton</p>}>{<p>content</p>}</SkeletonHandoff>);
    expect(container.querySelector('.handoff-in')?.classList.contains('fade')).toBe(true);
  });
});

describe('Tabs indicator', () => {
  it('has one gliding indicator that is not a tab', () => {
    const { container } = render(<Tabs label="Demo" tabs={[{ id: 'a', label: 'A', content: 'a' }, { id: 'b', label: 'B', content: 'b' }]} />);
    expect(container.querySelectorAll('.tabs-ind')).toHaveLength(1);
    expect(screen.getAllByRole('tab')).toHaveLength(2);
  });
});
