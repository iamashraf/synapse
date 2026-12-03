import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { setFixtureUser } from '@/api/fixtures/control';
import { renderApp } from '@/test/helpers';
import { myCallsControl, resetMyCallsFixture } from './myCallsFixture';

const open = async () => {
  renderApp('/desk/calls');
  await screen.findByRole('heading', { name: 'My calls', level: 1 });
};
const table = () => screen.findByRole('table', { name: 'Calls you handled' });
const bodyRows = async () => within(await table()).getAllByRole('row').slice(1);

beforeEach(() => { setFixtureUser('agent'); });
afterEach(() => { resetMyCallsFixture(); });

describe('My calls', () => {
  it('drops one unreadable row, lists the rest and says one entry could not be shown', async () => {
    myCallsControl.scenario = 'unreadable';
    await open();
    expect(await bodyRows()).toHaveLength(8);
    expect(screen.getByText('1 entry could not be shown.')).toBeTruthy();
  });

  it('lists the handled calls newest first, with the id tail and how each ended (mutant: the desk screen mounted here)', async () => {
    await open();
    const rows = await bodyRows();
    expect(rows.map((r) => within(r).getByLabelText(/^Call ending /).textContent)).toEqual(['…7c21', '…a9e4', '…03bd', '…5f18', '…e660', '…2b7a', '…91c0', '…d4f2']);
    const said = rows.map((r) => r.textContent);
    expect(said[0]).toContain('In progress');
    expect(said[1]).toContain('Resolved');
    expect(said[2]).toContain('Transferred to Specialists');
    expect(said[3]).toContain('Taken over by a supervisor');
    expect(said[4]).toContain('No answer');
    expect(said[5]).toContain('Callback needed');
    expect(said[6]).toContain('Not recorded');
    expect(said[7]).toContain('Not connected: back to the queue');
    expect(said[1]).toContain('5 min');
    expect(said[1]).toContain('Sent with the offer');
    expect(screen.queryByRole('button', { name: /Go Ready|Ready/ })).toBeNull(); // not the desk
    expect(screen.queryByRole('button', { name: 'Next page' })).toBeNull(); // one page: no pager
  });

  it('puts How it ended second, so a phone sees it before the table scrolls (mutant: it is last)', async () => {
    await open();
    const headers = within(await table()).getAllByRole('columnheader').map((h) => h.textContent);
    expect(headers.slice(0, 2)).toEqual(['When', 'How it ended']);
  });

  it('says so when nothing was handled yet', async () => {
    myCallsControl.scenario = 'empty';
    await open();
    expect(await screen.findByText('No handled calls yet')).toBeTruthy();
  });

  it('shows an error with retry when the desk service does not answer', async () => {
    myCallsControl.scenario = 'error';
    await open();
    expect(await screen.findByText('Could not load your calls.')).toBeTruthy();
    expect(screen.getAllByRole('button', { name: 'Try again' }).length).toBeGreaterThan(0);
  });

  it('pages by twenty (mutant: Next keeps the offset)', async () => {
    myCallsControl.scenario = 'many';
    await open();
    await table();
    expect(screen.getByRole('button', { name: /Previous page/ }).getAttribute('aria-disabled')).toBe('true');
    expect(screen.getByText('1 to 20 of 23')).toBeTruthy();
    await userEvent.click(screen.getByRole('button', { name: 'Next page' }));
    await waitFor(() => { expect(screen.getByText('21 to 23 of 23')).toBeTruthy(); });
    expect(myCallsControl.seen).toEqual([0, 20]);
    expect(screen.getByRole('button', { name: /Next page/ }).getAttribute('aria-disabled')).toBe('true');
  });

  it('a supervisor gets their own page too', async () => {
    setFixtureUser('supervisor');
    await open();
    expect(await table()).toBeTruthy();
    expect(myCallsControl.seen).toEqual([0]);
  });

  it('an admin gets the not-available gate and no data is asked for', async () => {
    setFixtureUser('admin');
    renderApp('/desk/calls');
    expect(await screen.findByText('Not available')).toBeTruthy();
    expect(myCallsControl.seen).toEqual([]);
  });
});
