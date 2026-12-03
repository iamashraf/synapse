import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { setTransport, type TransportRequest } from '@/api';
import { setFixtureUser } from '@/api/fixtures/control';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderApp } from '@/test/helpers';

const heading = 'Shadowed studio lines';
const answer = (reply: (req: TransportRequest) => Response | Promise<Response>) => {
  setTransport((req) => (req.url === '/api/lines/shadowed' ? Promise.resolve(reply(req)) : fixtureTransport(req)));
};
const region = () => screen.findByRole('region', { name: heading });

describe('shadowed studio lines on the phone numbers page', () => {
  it('lists each line with its reason and the line callers reach', async () => {
    setFixtureUser('supervisor');
    renderApp('/lines');
    const rows = within(await within(await region()).findByRole('table', { name: heading })).getAllByRole('row').slice(1);
    expect(rows.map((r) => within(r).getAllByRole('cell').map((c) => c.textContent))).toEqual([
      ['Untrusted text: cards_helpcards_help', 'Same phone number', 'Callers to the number reach main. The studio line still works by its ID.'],
      ['Untrusted text: mainmain', 'Same line ID', 'Callers reach the registry line main, not the studio line.'],
    ]);
  });

  it('says so when none is shadowed', async () => {
    setFixtureUser('supervisor');
    answer(() => new Response(JSON.stringify({ items: [] })));
    renderApp('/lines');
    expect(await within(await region()).findByText('No studio line is shadowed')).toBeTruthy();
  });

  it('never says none when the check failed', async () => {
    setFixtureUser('supervisor');
    answer(() => new Response(JSON.stringify({ error: { code: 'not_configured', message: 'x' } }), { status: 503 }));
    renderApp('/lines');
    expect(await within(await region()).findByText('Could not check for shadowed lines.', undefined, { timeout: 5000 })).toBeTruthy();
    expect(screen.queryByText('No studio line is shadowed')).toBeNull();
  });

  it('takes focus when the page is opened at its anchor', async () => {
    setFixtureUser('supervisor');
    window.history.replaceState(null, '', '/lines#shadowed');
    renderApp('/lines#shadowed');
    const anchor = await screen.findByRole('group', { name: heading });
    await waitFor(() => { expect(document.activeElement).toBe(anchor); });
  });

  it('is not asked for by someone who cannot read lines', async () => {
    setFixtureUser('agent');
    const asked: string[] = [];
    setTransport((req) => { asked.push(req.url); return fixtureTransport(req); });
    renderApp('/lines');
    await screen.findAllByRole('heading');
    expect(screen.queryByRole('region', { name: heading })).toBeNull();
    expect(asked).not.toContain('/api/lines/shadowed');
  });
});
