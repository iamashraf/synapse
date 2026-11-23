import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { setTransport } from '@/api';
import { setFixtureUser } from '@/api/fixtures/control';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderApp } from '@/test/helpers';

const canvas = () => screen.findByRole('group', { name: 'Flow canvas' });
const versionSelect = () => screen.findByRole('combobox', { name: 'Flow version' });

describe('flow page', () => {
  it('opens the active version by default, with its state and short sha', async () => {
    setFixtureUser('supervisor');
    renderApp('/flows/card-lost');
    await screen.findByRole('heading', { level: 1, name: 'card-lost' });
    expect(((await versionSelect()) as HTMLSelectElement).value).toBe('v002');
    expect(screen.getByText('Published', { selector: '.pill' })).toBeTruthy();
    expect(within(await canvas()).getAllByRole('button', { name: /, (Say|Collect|AI|Confirm|Action|End|Hand to a person)$/ })).toHaveLength(8);
    expect(screen.getByRole('link', { name: 'All call flows' }).getAttribute('href')).toBe('/flows');
  });

  it('falls back to the latest version when none is active', async () => {
    setFixtureUser('supervisor');
    renderApp('/flows/dispute-intake');
    expect(((await versionSelect()) as HTMLSelectElement).value).toBe('v002');
    expect(screen.getByText('Draft', { selector: '.pill' })).toBeTruthy();
  });

  it('follows ?version= and changes it from the select', async () => {
    setFixtureUser('supervisor');
    renderApp('/flows/card-lost?version=v003');
    const select = (await versionSelect()) as HTMLSelectElement;
    expect(select.value).toBe('v003');
    await canvas();
    await userEvent.selectOptions(select, 'v001');
    expect(select.value).toBe('v001');
    expect(window.location.search).toBe('?version=v001');
    expect(screen.getByText('Retired', { selector: '.pill' })).toBeTruthy();
  });

  it('reads Set up / Flow editor in the breadcrumb', async () => {
    setFixtureUser('supervisor');
    renderApp('/flows/card-lost');
    await versionSelect();
    expect(screen.getByRole('navigation', { name: 'Breadcrumb' }).textContent).toBe('Set up / Flow editor');
  });

  it('says so when the version in the URL does not exist', async () => {
    setFixtureUser('supervisor');
    renderApp('/flows/card-lost?version=v099');
    expect(await screen.findByText('There is no version v99 of this flow.')).toBeTruthy();
  });

  it('renders the 40-step flow', async () => {
    setFixtureUser('supervisor');
    renderApp('/flows/branch-hours');
    expect(await within(await canvas()).findAllByRole('button', { name: /, (Say|Collect|End)$/ })).toHaveLength(40);
  });

  it('gives a role without flows.read the forbidden screen', async () => {
    renderApp('/flows/card-lost');
    expect(await screen.findByText('Not available')).toBeTruthy();
    expect(screen.queryByRole('group', { name: 'Flow canvas' })).toBeNull();
  });
});

describe('flow editor bar', () => {
  it('holds the flow name as the page heading in one toolbar, with a View switch of Editor, Changes and Versions', async () => {
    setFixtureUser('supervisor');
    renderApp('/flows/card-lost');
    const bar = await screen.findByRole('toolbar', { name: 'Flow' });
    expect(within(bar).getByRole('heading', { level: 1, name: 'card-lost' })).toBeTruthy();
    const view = within(bar).getByRole('group', { name: 'View' });
    expect(within(view).getAllByRole('button').map((b) => b.textContent)).toEqual(['Editor', 'Changes', 'Versions']);
    expect(within(bar).queryByRole('button', { name: 'Runs' })).toBeNull();
  });

  it('shows the bar with the version select while the version request is pending', async () => {
    setFixtureUser('supervisor');
    setTransport((request) => (request.url.includes('/versions/') ? new Promise<Response>(() => undefined) : fixtureTransport(request)));
    renderApp('/flows/card-lost');
    const bar = await screen.findByRole('toolbar', { name: 'Flow' });
    expect(within(bar).getByRole('combobox', { name: 'Flow version' })).toBeTruthy();
  });
});

describe('flow canvas states', () => {
  const failing = (status: number, code: string) => {
    setTransport((request) =>
      request.url.includes('/versions/')
        ? Promise.resolve(new Response(JSON.stringify({ error: { code, message: 'no', ref: 'e-1' } }), { status }))
        : fixtureTransport(request),
    );
  };

  it('shows forbidden when the API refuses the version', async () => {
    setFixtureUser('supervisor');
    failing(403, 'forbidden');
    renderApp('/flows/card-lost');
    expect(await screen.findByText(/This flow needs a supervisor, an administrator or a superuser/)).toBeTruthy();
  });

  it('shows the error with its ref', async () => {
    setFixtureUser('supervisor');
    failing(500, 'internal');
    renderApp('/flows/card-lost');
    const alert = await screen.findByText('Could not load this flow version.');
    expect(alert).toBeTruthy();
    await waitFor(() => { expect(screen.getByText(/Error ref e-1/)).toBeTruthy(); });
  });

  it('shows a loading skeleton while the version is pending', async () => {
    setFixtureUser('supervisor');
    setTransport((request) => (request.url.includes('/versions/') ? new Promise<Response>(() => undefined) : fixtureTransport(request)));
    renderApp('/flows/card-lost');
    expect(await screen.findByRole('status', { name: 'Loading flow version' })).toBeTruthy();
  });
});

