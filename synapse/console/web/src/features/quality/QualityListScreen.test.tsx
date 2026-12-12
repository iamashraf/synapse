import { QueryClientProvider, type QueryClient } from '@tanstack/react-query';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it } from 'vitest';
import { setFixtureUser } from '@/api/fixtures/control';
import { testQueryClient } from '@/test/helpers';
import { ParamsProvider, RouterProvider, ToastProvider } from '@/ui';
import { addFixtureCall, fixtureControl, resetQualityFixtures } from './fixtureApi';
import QualityListScreen from './QualityListScreen';

let client: QueryClient;
function mount(search = '') {
  window.history.replaceState(null, '', `/quality${search}`);
  client = testQueryClient();
  render(
    <QueryClientProvider client={client}>
      <RouterProvider>
        <ToastProvider>
          <ParamsProvider pattern="/quality" params={{}}><QualityListScreen /></ParamsProvider>
        </ToastProvider>
      </RouterProvider>
    </QueryClientProvider>,
  );
}
const at = <T,>(list: readonly T[], i: number): T => { const v = list[i]; if (v === undefined) throw new Error('missing'); return v; };
const callers = () => within(screen.getByRole('table', { name: 'Calls to review' })).getAllByRole('row').slice(1).map((r) => /Caller ending \d+/.exec(r.textContent)?.[0]);

beforeEach(() => { setFixtureUser('supervisor'); resetQualityFixtures(); });

describe('quality list', () => {
  it('shows unreviewed calls by default, flagged first, with the audit and AI notes', async () => {
    mount();
    await screen.findByRole('table', { name: 'Calls to review' });
    expect(callers()).toEqual(['Caller ending 6042', 'Caller ending 1180', 'Caller ending 5521']);
    expect(screen.queryByText(/recorded in the audit log/)).toBeNull();
    const third = within(at(screen.getAllByRole('row'), 3));
    expect(third.getByText('Not checked')).toBeTruthy();
    expect(third.queryByText('OK')).toBeNull();
    expect(screen.getByText(/Finished calls and the scores staff give them/)).toBeTruthy();
    const first = within(at(screen.getAllByRole('row'), 1));
    expect(first.getByText('Flagged')).toBeTruthy();
    expect(first.getByText('Verification')).toBeTruthy();
    expect(first.getByText('Unreviewed')).toBeTruthy();
  });

  it('filters reviewed and all, and keeps the filter in the URL', async () => {
    mount();
    await screen.findByRole('table', { name: 'Calls to review' });
    await userEvent.click(screen.getByRole('button', { name: 'Reviewed' }));
    await waitFor(() => { expect(callers()).toEqual(['Caller ending 3090', 'Caller ending 7733']); });
    expect(screen.getAllByText('Reviewed by Ana').length).toBe(2);
    expect(window.location.search).toBe('?state=reviewed');
    await userEvent.click(screen.getByRole('button', { name: 'All' }));
    await waitFor(() => { expect(callers().length).toBe(5); });
  });

  it('starts on the filter named in the URL', async () => {
    mount('?state=all');
    await waitFor(() => { expect(callers().length).toBe(5); });
    expect(screen.getByRole('button', { name: 'All' }).getAttribute('aria-pressed')).toBe('true');
  });

  it('holds new calls behind a banner and never moves a row', async () => {
    mount();
    await screen.findByRole('table', { name: 'Calls to review' });
    addFixtureCall();
    await act(async () => { await client.invalidateQueries(); });
    expect(await screen.findByText(/1 new call/)).toBeTruthy();
    expect(callers().length).toBe(3);
    await userEvent.click(screen.getByRole('button', { name: 'Show' }));
    expect(callers().length).toBe(4);
    expect(callers()[0]).toBe('Caller ending 9918');
    expect(screen.queryByText(/new call/)).toBeNull();
  });

  it('opens a call with the arrow keys and Enter', async () => {
    mount();
    await screen.findByRole('table', { name: 'Calls to review' });
    const rows = within(screen.getByRole('table', { name: 'Calls to review' })).getAllByRole('row');
    at(rows, 1).focus();
    fireEvent.keyDown(at(rows, 1), { key: 'ArrowDown' });
    expect(document.activeElement).toBe(rows[2]);
    fireEvent.keyDown(at(rows, 2), { key: 'Enter' });
    expect(window.location.pathname).toBe('/quality/q-1002');
  });

  it('says so when nothing is flagged', async () => {
    fixtureControl.scenario = 'empty';
    mount();
    expect(await screen.findByText('Nothing to review')).toBeTruthy();
  });

  it('says the feature is not connected yet', async () => {
    fixtureControl.scenario = 'notWired';
    mount();
    expect(await screen.findByText('Quality review is not connected to the server yet')).toBeTruthy();
  });

  it('shows forbidden with the roles', async () => {
    fixtureControl.scenario = 'forbidden';
    mount();
    expect(await screen.findByText(/Quality review needs a supervisor/)).toBeTruthy();
  });

  it('shows an error with the reference and retries', async () => {
    fixtureControl.scenario = 'error';
    mount();
    expect(await screen.findByText('Error ref e-7f31c2')).toBeTruthy();
    fixtureControl.scenario = 'ok';
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }));
    await screen.findByRole('table', { name: 'Calls to review' });
  });

  it('keeps the loaded rows and shows the error when a refetch fails', async () => {
    mount();
    await screen.findByRole('table', { name: 'Calls to review' });
    fixtureControl.scenario = 'error';
    await act(async () => { await client.invalidateQueries(); });
    expect(await screen.findByText('Error ref e-7f31c2')).toBeTruthy();
    expect(callers().length).toBe(3);
  });
});
