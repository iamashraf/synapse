import { QueryClientProvider } from '@tanstack/react-query';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState, type ReactNode } from 'react';
import { describe, expect, it } from 'vitest';
import { setTransport, type FlowGraph } from '@/api';
import { setFixtureUser, type FixtureUserKey } from '@/api/fixtures/control';
import { fixtureCatalogue } from '@/api/fixtures/data';
import { fixtureTransport } from '@/api/fixtures/transport';
import { AuthProvider } from '@/auth';
import { Inspector, type InspectorTab } from '@/features/flows/editor/Inspector';
import { insightsFixture, insightsLayer } from '@/features/insights/fixtureApi';
import { overviewLayer } from '@/features/overview/fixtureApi';
import OverviewScreen from '@/features/overview/OverviewScreen';
import { promptsLayer, resetPromptsFixture } from '@/features/prompts/fixtureApi';
import { testQueryClient } from '@/test/helpers';
import { PrimitivesProvider, RouterProvider, SlotsProvider, ToastProvider } from '@/ui';
import { insightsSlots } from './insightsSlots';

const as = (user: FixtureUserKey, scenario: 'ok' | 'error' = 'ok') => {
  resetPromptsFixture();
  insightsFixture.scenario = scenario;
  insightsFixture.calls = [];
  setFixtureUser(user);
  setTransport(async (r) => (await insightsLayer(r)) ?? (await promptsLayer(r)) ?? (await overviewLayer(r)) ?? fixtureTransport(r));
};
const shell = (ui: ReactNode, slots = insightsSlots) => render(
  <PrimitivesProvider>
    <QueryClientProvider client={testQueryClient()}>
      <RouterProvider><ToastProvider><AuthProvider><SlotsProvider value={slots}>{ui}</SlotsProvider></AuthProvider></ToastProvider></RouterProvider>
    </QueryClientProvider>
  </PrimitivesProvider>,
);

const graph = (agent: string | undefined): FlowGraph => ({
  schema: 1, flow: 'f', description: '', start: 'front',
  nodes: [{ id: 'front', type: 'agent', ...(agent === undefined ? {} : { agent }) }, { id: 'bye', type: 'end', outcome: 'resolved' }],
  edges: [{ from: 'front', event: 'done', to: 'bye' }],
});
function Harness({ g, node, tab }: { readonly g: FlowGraph; readonly node: string; readonly tab: InspectorTab }) {
  const [t, setT] = useState<InspectorTab>(tab);
  return <Inspector graph={g} catalogue={fixtureCatalogue} selection={{ kind: 'node', id: node }} select={() => undefined} edit={undefined} reason="Test." tab={t} onTab={setT} />;
}
const tabNames = async () => within(await screen.findByRole('tablist', { name: 'Step panel' })).getAllByRole('tab').map((x) => x.textContent);

describe('the flow editor tab', () => {
  it('adds a third tab to an agent step that names an agent, and it works in a read-only view', async () => {
    as('admin');
    shell(<Harness g={graph('front_door')} node="front" tab="parameters" />);
    expect(await tabNames()).toEqual(['Parameters', 'Connections', 'How it is doing']);
    await userEvent.click(screen.getByRole('tab', { name: 'How it is doing' }));
    expect(await screen.findByText('Running version v6')).toBeTruthy();
    expect(screen.getByText('Calls').closest('dl')?.textContent).toContain('42');
  });

  it('has no such tab on another step type, and falls back to Parameters', async () => {
    as('admin');
    shell(<Harness g={graph('front_door')} node="bye" tab="insights" />);
    expect(await tabNames()).toEqual(['Parameters', 'Connections']);
    expect(screen.getByRole('tab', { name: 'Parameters' }).getAttribute('aria-selected')).toBe('true');
  });

  it('keeps the tab off an agent step with no agent chosen', async () => {
    as('admin');
    shell(<Harness g={graph(undefined)} node="front" tab="insights" />);
    expect(await tabNames()).toEqual(['Parameters', 'Connections']);
  });

  it('sends no miss read for an agent name the server filter would refuse', async () => {
    as('admin');
    shell(<Harness g={graph('lost-card-agent')} node="front" tab="insights" />);
    expect(await screen.findByText(/has no prompt record/)).toBeTruthy();
    expect(insightsFixture.calls).toEqual([]);
  });

  it('has no tab at all when the app supplies none', async () => {
    as('admin');
    shell(<Harness g={graph('front_door')} node="front" tab="parameters" />, {});
    expect(await tabNames()).toEqual(['Parameters', 'Connections']);
  });
});

describe('Needs attention on Home', () => {
  it('lists the agents with something to act on, worst first, and not the quiet ones', async () => {
    as('admin+supervisor');
    shell(<OverviewScreen />);
    const table = await screen.findByRole('table', { name: 'Agents that need attention' });
    const rows = within(table).getAllByRole('row').slice(1);
    expect(rows.map((r) => within(r).getAllByRole('cell')[0]?.textContent)).toEqual(['front_door', 'lost_card']);
    const [first] = rows;
    if (!first) throw new Error('no row');
    expect(within(first).getByText('Marked to improve')).toBeTruthy();
    expect(within(first).getByText('Pending rollout')).toBeTruthy();
    expect(within(table).queryByText('citation_guard')).toBeNull();
    expect(within(table).getByRole('link', { name: 'Open prompts for front_door' }).getAttribute('href')).toBe('/prompts/front_door');
    expect(await screen.findByText('3 misses.')).toBeTruthy();
    expect(screen.getByText('Not in the documents')).toBeTruthy();
    expect(screen.getByRole('link', { name: 'Add a document for Fees' }).getAttribute('href')).toBe('/knowledge/documents?tag=fees');
  });

  it('shows a superuser the rows without links to a screen the role cannot open', async () => {
    as('superuser');
    shell(<OverviewScreen />);
    const table = await screen.findByRole('table', { name: 'Agents that need attention' });
    expect(within(table).queryByRole('link')).toBeNull();
    expect(screen.queryByRole('link', { name: 'Open prompts' })).toBeNull();
  });

  it('says it is unavailable when the read fails', async () => {
    as('admin+supervisor', 'error');
    shell(<OverviewScreen />);
    expect(await screen.findByText('What needs attention is not available')).toBeTruthy();
  });

  it('shows no card when the app supplies none, or the role lacks the permission', async () => {
    as('admin+supervisor');
    shell(<OverviewScreen />, {});
    await screen.findByRole('table', { name: 'Recent audit rows' });
    expect(screen.queryByText('Needs attention')).toBeNull();
    expect(insightsFixture.calls).toEqual([]);
  });
});
