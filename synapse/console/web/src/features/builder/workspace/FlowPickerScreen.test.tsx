import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it } from 'vitest';
import { setTransport } from '@/api';
import { resetAssistantFixture, seedFixtureFlowDraft } from '@/api/fixtures/assistant';
import { setFixtureUser } from '@/api/fixtures/control';
import { fixtureGraph } from '@/api/fixtures/data';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderApp } from '@/test/helpers';

beforeEach(() => {
  resetAssistantFixture();
  setTransport(fixtureTransport);
  setFixtureUser('admin');
  seedFixtureFlowDraft('card-lost', fixtureGraph('card-lost'), 3);
  seedFixtureFlowDraft('branch-hours', fixtureGraph('card-lost'), 1);
});

describe('flow picker', () => {
  it('lists the studio flows only, with their draft state, and opens one in the workspace', async () => {
    renderApp('/builder/flows');
    const table = await screen.findByRole('table', { name: 'Flows' });
    expect(within(table).getAllByRole('link').map((l) => l.textContent)).toEqual(['branch-hours', 'card-lost']);
    expect(within(table).getByText('Draft rev 3')).toBeTruthy();
    expect(screen.queryByText('triage')).toBeNull(); // an agent block, not a flow
    await userEvent.click(within(table).getByRole('link', { name: 'Open card-lost' }));
    expect(await screen.findByRole('heading', { level: 1, name: 'card-lost' })).toBeTruthy();
  });

  it('filters by name and says when nothing matches', async () => {
    renderApp('/builder/flows');
    await userEvent.type(await screen.findByRole('searchbox', { name: 'Find a flow by name' }), 'hours');
    expect(screen.getAllByRole('link', { name: /^Open / }).map((l) => l.textContent)).toEqual(['branch-hours']);
    await userEvent.type(screen.getByRole('searchbox'), 'x');
    expect(await screen.findByText('No flow matches that name.')).toBeTruthy();
  });

  it('is reached from Builder chat', async () => {
    renderApp('/builder');
    await userEvent.click(await screen.findByRole('link', { name: 'Open a flow with its canvas and chat' }));
    expect(await screen.findByRole('table', { name: 'Flows' })).toBeTruthy();
  });
});
