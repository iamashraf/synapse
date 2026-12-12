import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { setFixtureUser } from '@/api/fixtures/control';
import { renderApp } from '@/test/helpers';

async function openFloor(user: 'supervisor' | 'admin+supervisor' | 'agent+supervisor') {
  setFixtureUser(user);
  renderApp('/wall');
  await screen.findAllByTestId('wall-row');
}

describe('the Floor', () => {
  it('shows the KPI strip with the oldest wait against its target', async () => {
    await openFloor('supervisor');
    const kpis = await screen.findAllByTestId('floor-kpi');
    expect(kpis.map((k) => k.getAttribute('data-kpi'))).toEqual(['service_level', 'oldest', 'containment', 'escalation']);
    expect(kpis.at(0)?.textContent).toContain('88%');
    expect(kpis.at(1)?.textContent).toContain('General · target 00:30 · over target');
  });

  it('merges alerts and a queue over target in one list, the locked caller first, then the service alert, each with one next action', async () => {
    await openFloor('supervisor');
    const list = await screen.findByRole('list', { name: 'Service alerts, approvals and queues' });
    const rows = within(list).getAllByTestId('floor-attention-row');
    expect(rows[0]?.textContent).toContain('Locked by the guard');
    expect(rows[1]?.textContent).toContain('Agents not answering');
    expect(rows.map((r) => r.textContent).join('|')).toContain('General queue over target');
    for (const row of rows) expect(within(row).getAllByRole('button')).toHaveLength(1);
  });

  it('puts a service alert right after the locked caller, with the alerts page as its next action', async () => {
    await openFloor('supervisor');
    const list = await screen.findByRole('list', { name: 'Service alerts, approvals and queues' });
    const first = within(list).getAllByTestId('floor-attention-row')[1];
    expect(first?.textContent).toContain('Agents not answering');
    if (!first) throw new Error('no row');
    await userEvent.click(within(first).getByRole('button', { name: 'Open alerts' }));
    expect(window.location.pathname).toBe('/alerts');
  });

  it('counts the team by presence', async () => {
    await openFloor('supervisor');
    const counts = (await screen.findAllByTestId('floor-presence')).map((li) => li.textContent);
    expect(counts).toEqual(['2On a call', '1Wrapping up', '2Ready', '1Not ready', '1Offline']);
  });

  it.each(['admin+supervisor', 'agent+supervisor'] as const)('opens for %s too, since calls.watch decides', async (user) => {
    await openFloor(user);
    expect(await screen.findByRole('region', { name: 'Service alerts, approvals and queues' })).toBeTruthy();
  });
});
