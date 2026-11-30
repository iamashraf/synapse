import { describe, expect, it } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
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
    expect(await screen.findAllByTestId('call-refusals-row', undefined, { timeout: 4000 })).toHaveLength(3); // two refused checks and the guard's lock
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

  it('a supervisor takes over a live call from the wall and lands on the desk with it (fixture)', async () => {
    setFixtureUser('supervisor');
    renderApp('/wall/a210');
    await userEvent.click(await screen.findByRole('button', { name: /^Take over/ }, { timeout: 4000 }));
    const dialog = await screen.findByRole('dialog');
    await userEvent.click(within(dialog).getByRole('button', { name: /^Take over/ }));
    await waitFor(() => { expect(window.location.pathname).toBe('/desk/call/a210'); }, { timeout: 4000 });
    expect(await screen.findByRole('button', { name: /^Hand back to AI/ }, { timeout: 4000 })).toBeTruthy(); // the desk restored the taken call
  });

  it('an ended call refuses the take-over with the one fixed line (fixture)', async () => {
    setFixtureUser('supervisor');
    renderApp('/wall/g8c4');
    const button = await screen.findByRole('button', { name: /^Take over/ }, { timeout: 4000 });
    await userEvent.click(button);
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('a supervisor sees the correction panel on a live call, and none on an ended one (fixture)', async () => {
    setFixtureUser('supervisor');
    const view = renderApp('/wall/a210');
    expect(await screen.findByRole('group', { name: 'Use this card instead' }, { timeout: 4000 })).toBeTruthy();
    view.unmount();
    renderApp('/wall/g8c4');
    await screen.findByRole('button', { name: /^Take over/ }, { timeout: 4000 });
    expect(screen.queryByTestId('call-correction')).toBeNull();
  });
});
