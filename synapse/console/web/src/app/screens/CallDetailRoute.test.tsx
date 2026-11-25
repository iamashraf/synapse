import { describe, expect, it } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import { setFixtureUser } from '@/api/fixtures/control';
import { setTransport, type TransportRequest } from '@/api';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderApp } from '@/test/helpers';

describe('call detail route', () => {
  it('fills the wall flow slot with the read-only flow, current step marked', async () => {
    setFixtureUser('supervisor');
    renderApp('/wall/a210');
    const canvas = await screen.findByRole('group', { name: 'Flow canvas' }, { timeout: 4000 });
    await waitFor(() => { expect(within(canvas).getByRole('button', { current: 'step' })).toBeTruthy(); });
  });

  it('shows the actions panel for a supervisor', async () => {
    setFixtureUser('supervisor');
    renderApp('/wall/a210');
    expect(await screen.findAllByTestId('call-actions-row', undefined, { timeout: 4000 })).toHaveLength(2);
  });

  it('shows the refused attempts panel with rows from the fixture', async () => {
    setFixtureUser('supervisor');
    renderApp('/wall/a210');
    expect(await screen.findAllByTestId('call-refusals-row', undefined, { timeout: 4000 })).toHaveLength(2);
    expect(screen.queryByTestId('call-refusals-error')).toBeNull();
  });

  it('hides the panel and asks for nothing without calls.watch', async () => {
    setFixtureUser('agent');
    const seen: TransportRequest[] = [];
    setTransport((r) => { seen.push(r); return fixtureTransport(r); });
    renderApp('/wall/a210');
    await new Promise((r) => setTimeout(r, 300));
    expect(screen.queryByTestId('call-actions')).toBeNull();
    expect(seen.some((r) => r.url.includes('/actions'))).toBe(false);
    expect(seen.some((r) => r.url.includes('/refusals'))).toBe(false);
  });
});
