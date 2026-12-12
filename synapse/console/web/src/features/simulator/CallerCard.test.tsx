import { render, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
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

  it('shows only the info line when the details are unavailable', () => {
    show(<CallerCard />);
    expect(screen.getByText('Test customer details are not available in this demo.')).toBeTruthy();
    expect(screen.queryByText('Test customer')).toBeNull();
    expect(screen.queryByText(/Card ending/)).toBeNull();
  });
});
