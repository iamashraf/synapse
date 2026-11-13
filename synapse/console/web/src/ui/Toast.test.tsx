import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { Toast, ToastProvider, useToast } from './Toast';

function Pusher({ tone }: { readonly tone: 'success' | 'danger' }) {
  const { push } = useToast();
  return (
    <button type="button" onClick={() => { push({ tone, title: 'Published.', body: 'v7 is active.' }); }}>
      go
    </button>
  );
}

afterEach(() => {
  vi.useRealTimers();
});

describe('Toast', () => {
  it('is a status, and an error is an alert', () => {
    render(
      <>
        <Toast tone="success" title="Saved." />
        <Toast tone="danger" title="Failed." />
      </>,
    );
    expect(screen.getByRole('status').textContent).toContain('Saved.');
    expect(screen.getByRole('alert').textContent).toContain('Failed.');
  });

  it('auto-dismisses after 6 s', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    render(
      <ToastProvider>
        <Pusher tone="success" />
      </ToastProvider>,
    );
    await userEvent.click(screen.getByRole('button', { name: 'go' }));
    expect(screen.getByRole('status').textContent).toContain('Published.');
    act(() => {
      vi.advanceTimersByTime(6100);
    });
    expect(screen.queryByRole('status')).toBeNull();
  });

  it('keeps an error until Escape dismisses it', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    render(
      <ToastProvider>
        <Pusher tone="danger" />
      </ToastProvider>,
    );
    await userEvent.click(screen.getByRole('button', { name: 'go' }));
    act(() => {
      vi.advanceTimersByTime(10_000);
    });
    expect(screen.getByRole('alert')).toBeTruthy();
    await userEvent.keyboard('{Escape}');
    expect(screen.queryByRole('alert')).toBeNull();
  });
});
