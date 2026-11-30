import { screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { setFixtureUser } from '@/api/fixtures/control';
import { renderApp } from '@/test/helpers';

async function openFloor(user: 'supervisor' | 'admin+supervisor' | 'agent+supervisor') {
  setFixtureUser(user);
  renderApp('/wall');
  await screen.findByRole('table', { name: 'Live calls' });
}

describe('the Floor', () => {
  it('shows the KPI strip with the oldest wait against its target', async () => {
    await openFloor('supervisor');
    const kpis = await screen.findAllByTestId('floor-kpi');
    expect(kpis.map((k) => k.getAttribute('data-kpi'))).toEqual(['service_level', 'oldest', 'containment', 'escalation']);
    expect(kpis.at(0)?.textContent).toContain('88%');
    expect(kpis.at(1)?.textContent).toContain('General · target 00:30 · over target');
  });

  it('merges alerts and a queue over target in one list, the guard lock first, each with one next action', async () => {
    await openFloor('supervisor');
    const list = await screen.findByRole('list', { name: 'Needs attention' });
    const rows = within(list).getAllByTestId('floor-attention-row');
    expect(rows[0]?.textContent).toContain('Locked by the guard');
    expect(rows.map((r) => r.textContent).join('|')).toContain('General queue over target');
    for (const row of rows) expect(within(row).getAllByRole('button')).toHaveLength(1);
  });

  it('counts the team by presence', async () => {
    await openFloor('supervisor');
    const counts = (await screen.findAllByTestId('floor-presence')).map((li) => li.textContent);
    expect(counts).toEqual(['2On a call', '1Wrap-up', '2Ready', '1Not ready', '1Offline']);
  });

  it.each(['admin+supervisor', 'agent+supervisor'] as const)('opens for %s too, since calls.watch decides', async (user) => {
    await openFloor(user);
    expect(await screen.findByRole('region', { name: 'Needs attention' })).toBeTruthy();
  });
});
