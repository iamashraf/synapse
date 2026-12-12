import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { useState } from 'react';
import { Dialog } from './Dialog';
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
  it('sits in a Notifications landmark', async () => {
    render(<ToastProvider><Pusher tone="success" /></ToastProvider>);
    await userEvent.click(screen.getByRole('button', { name: 'go' }));
    expect(screen.getByRole('region', { name: 'Notifications' }).textContent).toContain('Published.');
  });

  it('an error stays until its Dismiss button closes it', async () => {
    render(<ToastProvider><Pusher tone="danger" /></ToastProvider>);
    await userEvent.click(screen.getByRole('button', { name: 'go' }));
    expect(screen.getByRole('alert')).toBeTruthy();
    await userEvent.click(screen.getByRole('button', { name: 'Dismiss' }));
    expect(screen.queryByRole('alert')).toBeNull();
  });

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

  it('shows one toast at a time: the newest replaces the last', async () => {
    function Steps() {
      const { push } = useToast();
      return (
        <button type="button" onClick={() => { push({ tone: 'success', title: 'Gate passed.' }); push({ tone: 'success', title: 'v1 is in test.' }); }}>
          steps
        </button>
      );
    }
    render(<ToastProvider><Steps /></ToastProvider>);
    await userEvent.click(screen.getByRole('button', { name: 'steps' }));
    expect(screen.getAllByRole('status')).toHaveLength(1);
    expect(screen.getByRole('status').textContent).toContain('v1 is in test.');
  });

  it('keeps a danger toast when a quieter one follows', async () => {
    function Both() {
      const { push } = useToast();
      return <button type="button" onClick={() => { push({ tone: 'danger', title: 'Failed.' }); push({ tone: 'success', title: 'Saved.' }); }}>both</button>;
    }
    render(<ToastProvider><Both /></ToastProvider>);
    await userEvent.click(screen.getByRole('button', { name: 'both' }));
    expect(screen.getByRole('alert').textContent).toContain('Failed.');
    expect(screen.getByRole('status').textContent).toContain('Saved.');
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

  it('does not lose an error toast when Escape closes a dialog', async () => {
    function Both() {
      const { push } = useToast();
      const [open, setOpen] = useState(true);
      return (
        <>
          <button type="button" onClick={() => { push({ tone: 'danger', title: 'Failed.' }); }}>
            fail
          </button>
          <Dialog open={open} title="Confirm" onClose={() => { setOpen(false); }}>
            <button type="button">ok</button>
          </Dialog>
        </>
      );
    }
    render(
      <ToastProvider>
        <Both />
      </ToastProvider>,
    );
    await userEvent.click(screen.getByRole('button', { name: 'fail', hidden: true }));
    // the rest of the page is inert under the modal: the toast lives inside the open dialog
    await waitFor(() => { expect(screen.getByRole('dialog').contains(screen.getByRole('alert'))).toBe(true); });
    screen.getByRole('button', { name: 'ok' }).focus();
    await userEvent.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(screen.getByRole('alert')).toBeTruthy();
    await userEvent.keyboard('{Escape}');
    expect(screen.queryByRole('alert')).toBeNull();
  });
});
