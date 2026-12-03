import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { ToastProvider } from '@/ui';
import { CallerCard } from './CallerCard';

const show = (ui: React.ReactElement) => render(<ToastProvider>{ui}</ToastProvider>);

describe('caller card', () => {
  it('shows the name, a neutral pill and the last 4, labelled by its heading', () => {
    show(<CallerCard name="Marta Lindqvist" last4="1111" />);
    const region = screen.getByRole('region', { name: 'Pretend to be' });
    expect(within(region).getByText('Marta Lindqvist')).toBeTruthy();
    expect(within(region).getByText('Test customer')).toBeTruthy();
    expect(within(region).getByText('1111').className).toContain('last4');
    expect(within(region).getByText('The test PIN comes from the demo seed.')).toBeTruthy();
  });

  it('shows a name with markup literally', () => {
    const { container } = show(<CallerCard name="<b>Eve</b>" last4="1111" />);
    expect(screen.getByText(/<b>Eve<\/b>/)).toBeTruthy();
    expect(container.querySelector('.tcname b')).toBeNull();
  });

  it('shows only the info line when the details are unavailable, with the live slot kept out', () => {
    show(<CallerCard />);
    expect(screen.getByText('Test customer details are not available in this demo.')).toBeTruthy();
    expect(screen.queryByText('Test customer')).toBeNull();
    expect(screen.queryByText(/Card ending/)).toBeNull();
  });

  it('keeps one polite live region in the waiting state', () => {
    show(<CallerCard name="Marta" last4="1111" />);
    const live = screen.getByRole('status');
    expect(live.getAttribute('aria-live')).toBe('polite');
    expect(live.className).toContain('waiting');
    expect(live.className).not.toContain('empty');
    expect(live.textContent).toBe('One-time code: appears here when requested');
    expect(screen.queryByRole('button', { name: /Copy/ })).toBeNull();
  });

  it('holds the digit-by-digit text in the same live region when a code arrives', () => {
    const { rerender } = show(<CallerCard name="Marta" last4="1111" />);
    const live = screen.getByRole('status');
    rerender(<ToastProvider><CallerCard name="Marta" last4="1111" code="482917" /></ToastProvider>);
    expect(screen.getByRole('status')).toBe(live);
    expect(live.textContent).toContain('One-time code 4 8 2 9 1 7');
    expect(live.querySelector('[aria-hidden="true"]')?.textContent).toBe('482917');
    expect(live.className).not.toContain('waiting');
  });

  it('keeps the live region when details are unavailable, and the code still works', () => {
    show(<CallerCard code="482917" />);
    expect(screen.getByRole('status').textContent).toContain('One-time code 4 8 2 9 1 7');
  });

  it('copies the code and announces Copied in the live region', async () => {
    const u = userEvent.setup();
    const writeText = vi.spyOn(navigator.clipboard, 'writeText').mockResolvedValue();
    show(<CallerCard name="Marta" last4="1111" code="482917" />);
    await u.click(screen.getByRole('button', { name: /Copy/ }));
    expect(writeText).toHaveBeenCalledWith('482917');
    await screen.findAllByText('Copied');
    expect(within(screen.getByRole('region', { name: 'Pretend to be' })).getByRole('status').textContent).toContain('Copied');
  });
});
