import { act, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { setFixtureUser } from '@/api/fixtures/control';
import { renderApp } from '@/test/helpers';
import { pickOption } from '@/test/pick';

afterEach(() => {
  vi.useRealTimers();
});

function panel(stateLabel: string): HTMLElement {
  const label = screen.getAllByText(stateLabel).find((element) => element.closest('section'));
  const section = label?.closest('section');
  if (!section) throw new Error(`no panel labelled ${stateLabel}`);
  return section;
}

describe('states reference feature', () => {
  it('shows every state of a panel from the fixture API', async () => {
    renderApp('/states');
    await screen.findByRole('heading', { level: 1, name: 'Panel states' });

    // Loading: a request that never finishes keeps its skeleton.
    expect(within(panel('Loading')).getByRole('status', { name: 'Loading recent calls' })).toBeTruthy();
    // Empty, error and permission denied come from the server's answer, not from the screen.
    expect(await within(panel('Empty')).findByText('No calls in the last hour')).toBeTruthy();
    const error = await within(panel('Error')).findByRole('alert');
    expect(error.textContent).toContain('Could not load recent calls.');
    expect(within(panel('Error')).getByText('Error ref e-7f31c2')).toBeTruthy();
    expect(await within(panel('Permission denied')).findByText('Not available')).toBeTruthy();
    // Disconnected is the look of the stale state.
    expect(within(panel('Disconnected')).getByText('Live updates paused.')).toBeTruthy();
  });

  it('retries from the error state', async () => {
    renderApp('/states');
    await screen.findByRole('heading', { level: 1, name: 'Panel states' });
    const retry = await within(panel('Error')).findByRole('button', { name: 'Try again' });
    await userEvent.click(retry);
    expect(await within(panel('Error')).findByRole('alert')).toBeTruthy();
  });

  it('lets an agent see that live data is forbidden, and a supervisor see the table', async () => {
    renderApp('/states');
    await screen.findByRole('heading', { level: 1, name: 'Panel states' });
    const live = () => panel('Live data, depends on your role');
    expect(await within(live()).findByText('Not available')).toBeTruthy();
    expect(within(live()).getByText(/Your role is agent/)).toBeTruthy();

    await pickOption(userEvent.setup(), screen.getByLabelText('Fixture user'), 'supervisor');
    expect(await within(live()).findByText('a210')).toBeTruthy();
    expect(within(live()).getByRole('table')).toBeTruthy();
  });

  it('hides take-over from an agent and shows it to a supervisor', async () => {
    renderApp('/states');
    expect(await screen.findByText('Take over is not shown. It needs a supervisor role.')).toBeTruthy();
    expect(screen.queryByRole('button', { name: /Take over/ })).toBeNull();
    expect(screen.getByText('Needs level 2. Caller is level 1.')).toBeTruthy();

    await pickOption(userEvent.setup(), screen.getByLabelText('Fixture user'), 'supervisor');
    expect(await screen.findByRole('button', { name: /Take over/ })).toBeTruthy();
  });

  it('asks for the typed name before the dangerous action, then confirms with a toast', async () => {
    renderApp('/states');
    await userEvent.click(await screen.findByRole('button', { name: /Take Lost-card specialist out of service/ }));
    const dialog = screen.getByRole('dialog', { name: 'Take Lost-card specialist out of service?' });
    const confirm = within(dialog).getByRole('button', { name: 'Take out of service' });
    expect(confirm.getAttribute('aria-disabled')).toBe('true');
    await userEvent.type(within(dialog).getByRole('textbox'), 'lost-card-specialist');
    await userEvent.click(confirm);
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(await screen.findByText('Out of service.')).toBeTruthy();
  });

  it('keeps a masked value masked until Reveal, then hides it again after 10 s', async () => {
    renderApp('/states');
    const reveal = await screen.findByRole('button', { name: 'Reveal' });
    expect(screen.queryByText('4000 0000 0000 1111')).toBeNull();
    vi.useFakeTimers({ shouldAdvanceTime: true });
    await userEvent.click(reveal, { advanceTimers: vi.advanceTimersByTime });
    expect(screen.getByText('4000 0000 0000 1111')).toBeTruthy();
    expect(screen.getByText(/Written to the audit log/)).toBeTruthy();
    act(() => {
      vi.advanceTimersByTime(10_100);
    });
    expect(screen.queryByText('4000 0000 0000 1111')).toBeNull();
  });

  it('is reachable by role: an admin sees the same screen with the same components', async () => {
    setFixtureUser('admin');
    renderApp('/states');
    expect(await screen.findByRole('heading', { level: 1, name: 'Panel states' })).toBeTruthy();
  });
});
