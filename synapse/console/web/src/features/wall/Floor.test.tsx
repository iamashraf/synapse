import { screen } from '@testing-library/react';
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

  it('no longer shows a second Needs attention block above the calls', async () => {
    await openFloor('supervisor');
    expect(screen.queryByRole('list', { name: 'Needs attention' })).toBeNull();
    expect(screen.getAllByText('Needs attention').length).toBeGreaterThan(0);
  });

  it('counts the team by presence', async () => {
    await openFloor('supervisor');
    const counts = (await screen.findAllByTestId('floor-presence')).map((li) => li.textContent);
    expect(counts).toEqual(['2On a call', '1Wrapping up', '2Ready', '1Not ready', '1Offline']);
  });

  it.each(['admin+supervisor', 'agent+supervisor'] as const)('opens for %s too, since calls.watch decides', async (user) => {
    await openFloor(user);
    expect(await screen.findByRole('region', { name: 'Floor now' })).toBeTruthy();
  });
});
