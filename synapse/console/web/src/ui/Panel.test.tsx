import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { Banner } from './Banner';
import { Panel } from './Panel';
import { PanelErrorBoundary } from './PanelErrorBoundary';

describe('Panel', () => {
  it('is a labelled region with its title, actions and footer', () => {
    render(
      <Panel title="Recent calls" actions={<span>Live</span>} footer={<span>Footer</span>}>
        Body
      </Panel>,
    );
    const region = screen.getByRole('region', { name: 'Recent calls' });
    expect(region.textContent).toContain('Body');
    expect(screen.getByRole('heading', { level: 3, name: 'Recent calls' })).toBeTruthy();
    expect(screen.getByText('Footer')).toBeTruthy();
  });

  it('takes the heading level it is given', () => {
    render(
      <Panel title="Team" headingLevel={2}>
        x
      </Panel>,
    );
    expect(screen.getByRole('heading', { level: 2 })).toBeTruthy();
  });
});

describe('Banner', () => {
  it('announces errors as an alert and everything else as a status', () => {
    render(
      <>
        <Banner tone="danger" title="Could not load.">
          Try again.
        </Banner>
        <Banner tone="warning" title="Over budget.">
          Shorten it.
        </Banner>
      </>,
    );
    expect(screen.getByRole('alert').textContent).toContain('Could not load.');
    expect(screen.getByRole('status').textContent).toContain('Over budget.');
  });
});

function Boom({ explode }: { readonly explode: boolean }): string {
  if (explode) throw new Error('internal detail that must not reach the user');
  return 'fine';
}

describe('PanelErrorBoundary', () => {
  it('shows an ErrorState for the failing panel only, and never the raw error', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    function Harness() {
      const [explode, setExplode] = useState(true);
      return (
        <>
          <p>other panel</p>
          <PanelErrorBoundary what="recent calls">
            <Boom explode={explode} />
          </PanelErrorBoundary>
          <button type="button" onClick={() => { setExplode(false); }}>
            fix
          </button>
        </>
      );
    }
    render(<Harness />);
    expect(screen.getByText('other panel')).toBeTruthy();
    expect(screen.getByRole('alert').textContent).toContain('Could not show recent calls.');
    expect(document.body.textContent).not.toContain('internal detail');

    await userEvent.click(screen.getByRole('button', { name: 'fix' }));
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }));
    expect(screen.getByText('fine')).toBeTruthy();
  });
});
