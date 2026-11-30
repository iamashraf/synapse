import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { setTransport, type Scenario } from '@/api';
import { setFixtureUser } from '@/api/fixtures/control';
import { fixtureTransport } from '@/api/fixtures/transport';
import { fixtureFlowList } from '@/api/fixtures/data';
import type { EventSourceLike } from '@/live';
import { renderApp } from '@/test/helpers';

/** Gives only the flows request a scenario; /api/me and the rest stay real. */
function flowsScenario(scenario: Scenario): void {
  setTransport((request) => fixtureTransport(request.url === '/api/flows' ? { ...request, scenario } : request));
}

function rowOf(rows: readonly HTMLElement[], name: string): HTMLElement {
  const row = rows.find((candidate) => within(candidate).queryByText(name));
  if (!row) throw new Error(`no row for ${name}`);
  return row;
}

const cardLost = () => screen.findByRole('button', { name: 'Show versions of card-lost' });

describe('flows list', () => {
  it('lists flows from the fixtures with the active marker and the latest state', async () => {
    setFixtureUser('supervisor');
    renderApp('/flows');
    await screen.findByRole('heading', { level: 1, name: 'Call flows' });
    const table = await screen.findByRole('table', { name: 'Call flows list' });
    const rows = within(table).getAllByRole('row');
    expect(rows).toHaveLength(1 + fixtureFlowList.items.length);
    const card = within(rowOf(rows, 'card-lost'));
    expect(card.getByText('Published v2')).toBeTruthy();
    expect(card.getByText('2 phone numbers')).toBeTruthy();
    expect(card.getByText('Block a lost card and order a replacement.')).toBeTruthy();
    const branch = within(rowOf(rows, 'branch-hours'));
    expect(branch.getByText('Not published')).toBeTruthy();
    expect(branch.getByText('1 phone number')).toBeTruthy();
    expect(branch.getByText('Draft')).toBeTruthy();
  });

  it('shows version history newest first with a short sha, the full sha in the tooltip and an Open link', async () => {
    setFixtureUser('supervisor');
    renderApp('/flows');
    const toggle = await cardLost();
    expect(toggle.getAttribute('aria-expanded')).toBe('false');
    await userEvent.click(toggle);
    expect(toggle.getAttribute('aria-expanded')).toBe('true');
    const history = await screen.findByRole('table', { name: 'Versions of card-lost' });
    const versions = within(history).getAllByRole('row').slice(1).map((row) => within(row).getAllByRole('cell')[0]?.textContent);
    expect(versions).toEqual(['v3', 'v2', 'v1']);
    const full = fixtureFlowList.items[0]?.versions[1]?.sha256 ?? '';
    const copy = within(history).getByRole('button', { name: 'Copy full SHA-256 of v2' });
    expect(copy.textContent).toBe(full.slice(0, 8));
    expect(within(history).getByText(full)).toBeTruthy();
    const open = within(history).getByRole('link', { name: 'Open card-lost v2' });
    expect(open.getAttribute('href')).toBe('/flows/card-lost?version=v002');
    expect(within(history).getByText('Retired')).toBeTruthy();
  });

  it('copies the full sha', async () => {
    setFixtureUser('supervisor');
    const writeText = vi.fn(() => Promise.resolve());
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } });
    renderApp('/flows');
    await userEvent.click(await cardLost());
    await userEvent.click(await screen.findByRole('button', { name: 'Copy full SHA-256 of v2' }));
    expect(writeText).toHaveBeenCalledWith(fixtureFlowList.items[0]?.versions[1]?.sha256);
    expect(await screen.findByText('Copied.')).toBeTruthy();
  });

  it('expands from the keyboard with Enter and Space', async () => {
    setFixtureUser('supervisor');
    renderApp('/flows');
    const toggle = await cardLost();
    toggle.focus();
    await userEvent.keyboard('{Enter}');
    expect(toggle.getAttribute('aria-expanded')).toBe('true');
    await userEvent.keyboard(' ');
    expect(toggle.getAttribute('aria-expanded')).toBe('false');
    expect(screen.queryByRole('table', { name: 'Versions of card-lost' })).toBeNull();
  });

  it('has no New draft control for a supervisor, a disabled one with a reason for an admin', async () => {
    setFixtureUser('supervisor');
    const view = renderApp('/flows');
    await cardLost();
    expect(screen.queryByRole('button', { name: 'New draft' })).toBeNull();
    view.unmount();

    setFixtureUser('admin');
    renderApp('/flows');
    const draft = await screen.findByRole('button', { name: 'New draft' });
    expect(draft.getAttribute('aria-disabled')).toBe('true');
    expect(screen.getByText('Opens in the editor')).toBeTruthy();
  });

  it('gives a role without flows.read the forbidden screen and loads no data', async () => {
    renderApp('/flows');
    expect(await screen.findByText('Not available')).toBeTruthy();
    expect(screen.queryByRole('heading', { name: 'Call flows' })).toBeNull();
  });

  it('shows the empty state', async () => {
    setFixtureUser('supervisor');
    flowsScenario('empty');
    renderApp('/flows');
    expect(await screen.findByText('No call flows yet')).toBeTruthy();
  });

  it('shows the error with its ref', async () => {
    setFixtureUser('supervisor');
    flowsScenario('error');
    renderApp('/flows');
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('Could not load call flows.');
    expect(await screen.findByText(/Error ref /)).toBeTruthy();
  });

  it('shows forbidden when the API refuses the list', async () => {
    setFixtureUser('supervisor');
    flowsScenario('forbidden');
    renderApp('/flows');
    expect(await screen.findByText(/The call flows page needs a supervisor, a flow designer, an administrator or a superuser/)).toBeTruthy();
  });

  it('shows a loading skeleton while the request is pending', async () => {
    setFixtureUser('supervisor');
    flowsScenario('hang');
    renderApp('/flows');
    expect(await screen.findByRole('status', { name: 'Loading call flows' })).toBeTruthy();
  });

  it('dims the table while the live stream is down', async () => {
    setFixtureUser('supervisor');
    const listeners = new Map<string, (event: MessageEvent<string>) => void>();
    const source: EventSourceLike = { addEventListener: (type, listener) => { listeners.set(type, listener); }, close: () => undefined };
    renderApp('/flows', { createSource: () => source });
    await cardLost();
    act(() => { listeners.get('error')?.(new MessageEvent('error')); });
    await waitFor(() => { expect(screen.getByRole('table', { name: 'Call flows list' }).parentElement?.className).toContain('stale'); });
  });

  it('renders flow text as text, never as markup', async () => {
    setFixtureUser('supervisor');
    const [first, ...rest] = fixtureFlowList.items;
    if (!first) throw new Error('no fixture flow');
    const data = { ...fixtureFlowList, items: [{ ...first, description: 'Hello <b>x</b>' }, ...rest] };
    setTransport((request) =>
      request.url === '/api/flows' ? Promise.resolve(new Response(JSON.stringify({ items: data.items.map(wire), next: null }), { status: 200 })) : fixtureTransport(request),
    );
    renderApp('/flows');
    expect(await screen.findByText(/Hello <b>x<\/b>/)).toBeTruthy();
    expect(document.querySelector('.untrusted b')).toBeNull();
  });
});

type Item = (typeof fixtureFlowList.items)[number];
const wire = (item: Item) => ({
  ...item,
  versions: item.versions.map(({ createdAt, ...rest }) => ({ ...rest, created_at: createdAt })),
  bindings: (item.bindings ?? []).map(({ testOnly, ...rest }) => ({ ...rest, test_only: testOnly })),
});
