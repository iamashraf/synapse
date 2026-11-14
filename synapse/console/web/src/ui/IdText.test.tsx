import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { Grid } from './Grid';
import { IdText } from './IdText';
import { Panel } from './Panel';
import { Pill } from './Pill';
import { ToastProvider } from './Toast';

const long = 'sha256:' + 'ab12'.repeat(40);

afterEach(() => {
  vi.restoreAllMocks();
});

describe('IdText', () => {
  it('renders the value, focusable, with the full value as the tooltip on hover and focus', async () => {
    const { container } = render(<IdText value={long} />);
    const value = container.querySelector<HTMLElement>('.idtext-value');
    if (!value) throw new Error('no value');
    expect(value.textContent).toContain(long);
    expect(value.tabIndex).toBe(0);
    const tip = screen.getByRole('tooltip', { hidden: true });
    expect(tip.textContent).toBe(long);
    expect(value.getAttribute('aria-describedby')).toBe(tip.id);
    await userEvent.hover(value);
    await userEvent.tab();
    expect(document.activeElement).toBe(value);
    expect(value.style.width).toBe('');
  });

  it('copies the full value and names the button', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    vi.stubGlobal('navigator', { clipboard: { writeText } });
    render(<ToastProvider><IdText value={long} label="checksum" copy /></ToastProvider>);
    await userEvent.click(screen.getByRole('button', { name: 'Copy checksum' }));
    expect(writeText).toHaveBeenCalledWith(long);
  });

  it('shows a toast when copying fails', async () => {
    vi.stubGlobal('navigator', { clipboard: { writeText: vi.fn().mockRejectedValue(new Error('no')) } });
    render(<ToastProvider><IdText value="abc" label="id" copy /></ToastProvider>);
    await userEvent.click(screen.getByRole('button', { name: 'Copy id' }));
    expect((await screen.findByRole('alert')).textContent).toContain('Could not copy');
  });
});

describe('Panel fill', () => {
  it('is a scrolling, focusable, named body only when asked', () => {
    const { container, rerender } = render(<Panel title="Transcript" fill>x</Panel>);
    expect(container.querySelector('.panel')?.classList.contains('fill')).toBe(true);
    const body = screen.getByRole('group', { name: 'Transcript' });
    expect(body.tabIndex).toBe(0);
    rerender(<Panel title="Transcript">x</Panel>);
    expect(container.querySelector('.panel')?.classList.contains('fill')).toBe(false);
    expect(screen.queryByRole('group')).toBeNull();
  });
});

describe('Grid', () => {
  it('takes a fixed size class', () => {
    const { container } = render(<Grid min="lg"><p>a</p></Grid>);
    expect(container.firstElementChild?.className).toBe('grid-auto lg');
  });
});

describe('Pill wrapping', () => {
  it('wraps only long labels', () => {
    render(<><Pill tone="verified">Short</Pill><Pill tone="verified">{'x'.repeat(30)}</Pill></>);
    expect(screen.getByText('Short').classList.contains('wrap')).toBe(false);
    expect(screen.getByText('x'.repeat(30)).classList.contains('wrap')).toBe(true);
  });
});
