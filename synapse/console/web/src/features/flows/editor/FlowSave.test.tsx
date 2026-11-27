import { act, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { apiQuery, createQueryClient, setTransport, type Scenario } from '@/api';
import { fixtureTransport } from '@/api/fixtures/transport';
import { setFixtureUser } from '@/api/fixtures/control';
import { renderApp } from '@/test/helpers';

const open = async (path = '/flows/card-lost?version=v003') => {
  setFixtureUser('admin');
  renderApp(path);
  await screen.findByRole('group', { name: 'Flow canvas' });
};
const saveButton = () => screen.getByRole('button', { name: 'Save draft' });
const addStep = async (label: string) => {
  await userEvent.click(await screen.findByRole('button', { name: 'Add step' }));
  await userEvent.click(await screen.findByRole('option', { name: `Add step: ${label}` }));
};
const addSay = () => addStep('Say');
/** Answers the given routes with a scenario; the rest as normal. */
const scenarioFor = (path: RegExp, scenario: Scenario) => { setTransport((req) => fixtureTransport(path.test(req.url) ? { ...req, scenario } : req)); };

describe('validate and save draft', () => {
  it('checks the loaded flow, then says there are no errors, and explains why Save is off', async () => {
    await open();
    expect(await screen.findByText('Checking…')).toBeTruthy();
    expect(await screen.findByText('No problems')).toBeTruthy();
    expect(saveButton().getAttribute('aria-disabled')).toBe('true');
    expect(screen.getByText('No changes to save.')).toBeTruthy();
  });

  it('gives "No changes to save." and the Publish reason through aria-describedby, not beside the button', async () => {
    await open();
    expect(screen.getByText('No changes to save.').getAttribute('role')).toBe('tooltip');
    await addSay();
    const publish = screen.getByRole('button', { name: 'Publish v3' });
    const reason = document.getElementById(publish.getAttribute('aria-describedby') ?? '');
    expect(reason?.textContent).toBe('Save or discard your edits first. Publishing uses the saved version.');
    expect(reason?.getAttribute('role')).toBe('tooltip');
  });

  it('shows a warning on the step list without blocking Save', async () => {
    await open();
    await addSay();
    await userEvent.click(screen.getByRole('button', { name: 'List' }));
    await screen.findByRole('button', { name: '1 warning' });
    expect(saveButton().getAttribute('aria-disabled')).toBeNull();
    expect(screen.getAllByText(/1 issue/).length).toBeGreaterThan(0);
  });

  it('blocks Save with the reason when the check finds an error, and marks the step', async () => {
    await open();
    await addStep('Action');
    await userEvent.click(screen.getByRole('button', { name: 'List' }));
    expect(await screen.findByText('Fix 1 error before saving.')).toBeTruthy();
    expect(saveButton().getAttribute('aria-disabled')).toBe('true');
    expect(screen.getByText('1 problem')).toBeTruthy();
    // the canvas node carries the message for screen readers
    expect(screen.getAllByText(/needs a tool/).length).toBeGreaterThan(0);
  });

  it('saves a draft, opens the new version and says so', async () => {
    await open();
    await addSay();
    await userEvent.click(saveButton());
    expect(await screen.findByText('Draft saved.')).toBeTruthy();
    await waitFor(() => { expect(window.location.search).toBe('?version=v004'); });
    expect(screen.queryByText('Unsaved changes')).toBeNull();
  });

  const staleSave = async (message = /Ari Admin saved v4 at \d{1,2}:\d{2}( [AP]M)?\. Your edits are not saved and are still here\./) => {
    await open('/flows/card-lost?version=v003');
    await addSay();
    // someone else saves first: the fixture's latest moves to v004
    const { request, endpoints } = await import('@/api');
    const { fixtureGraph } = await import('@/api/fixtures/data');
    await request(endpoints.createDraft, { params: { name: 'card-lost' }, body: { graph: fixtureGraph('card-lost'), base: { version: 'v003', sha256: 'x' } } });
    const height = () => document.querySelector('.flows-editor-stage')?.getBoundingClientRect().height;
    const before = height();
    await userEvent.click(saveButton());
    expect(await screen.findByText(message)).toBeTruthy();
    expect(height()).toBe(before);
  };

  it('shows a conflict strip on stale_base, with no banner, Save draft off, and the edits kept', async () => {
    await staleSave();
    expect(document.querySelector('.banner')).toBeNull();
    expect(screen.queryByText('Draft saved.')).toBeNull();
    expect(screen.getByText('Unsaved changes')).toBeTruthy();
    expect(saveButton().getAttribute('aria-disabled')).toBe('true');
    expect(screen.getAllByText('A newer version was saved. Choose one of the two actions.').length).toBeGreaterThan(0);
  });

  it('says Someone when the newest version has no author or time the page can read', async () => {
    setTransport(async (req) => {
      const res = await fixtureTransport(req);
      if (req.method !== 'GET' || !req.url.endsWith('/api/flows')) return res;
      const body = (await res.json()) as { items: { versions: Record<string, unknown>[] }[] };
      for (const item of body.items) for (const v of item.versions) { v['by'] = ''; v['created_at'] = 'not a time'; }
      return new Response(JSON.stringify(body), { status: res.status, headers: res.headers });
    });
    await staleSave(/^Someone saved v4\. Your edits are not saved and are still here\./);
  });

  it('"Save mine" sends base = { version, sha256 } of the newest version and nothing else (no author, no time)', async () => {
    const bodies: { base?: Record<string, unknown> }[] = [];
    setTransport((req) => { if (req.method === 'POST' && req.url.endsWith("/drafts")) bodies.push(JSON.parse(String(req.body)) as { base?: Record<string, unknown> }); return fixtureTransport(req); });
    await staleSave();
    const { fixtureLatest } = await import('@/api/fixtures/data');
    const newest = fixtureLatest('card-lost');
    await userEvent.click(screen.getByRole('button', { name: 'Save mine as v5 and compare' }));
    await waitFor(() => { expect(bodies.length).toBeGreaterThan(2); });
    const base = bodies.at(-1)?.base;
    expect(Object.keys(base ?? {}).sort()).toEqual(['sha256', 'version']);
    expect(base).toEqual({ version: 'v004', sha256: newest?.sha256 });
  });

  it('"See what changed" opens Changes from the open version to the newest and the edit is still there on return', async () => {
    await staleSave();
    await userEvent.click(screen.getByRole('button', { name: 'See what changed in v4' }));
    expect(await screen.findByText(/Changes? from v3 to v4|v3.*v4/)).toBeTruthy();
    expect(window.location.search).toBe('?version=v003&view=changes&from=v003&to=v004');
    await userEvent.click(screen.getByRole('tab', { name: 'Editor' }));
    expect(screen.getByText('Unsaved changes')).toBeTruthy();
    expect(screen.getByRole('button', { name: /^say(_\d+)?, Say$/ })).toBeTruthy();
  });

  it('"Save mine" saves on top of the newest version and opens Changes from it to the new one', async () => {
    await staleSave();
    await userEvent.click(screen.getByRole('button', { name: 'Save mine as v5 and compare' }));
    expect(await screen.findByText('Draft saved.')).toBeTruthy();
    await waitFor(() => { expect(window.location.search).toBe('?version=v005&view=changes&from=v004'); });
  });

  it('keeps Save on an older version while there are edits, and the save then reports the conflict', async () => {
    const queryClient = createQueryClient();
    setFixtureUser('admin');
    renderApp('/flows/card-lost?version=v003', { queryClient });
    await screen.findByRole('group', { name: 'Flow canvas' });
    await addSay();
    const { request, endpoints } = await import('@/api');
    const { fixtureGraph } = await import('@/api/fixtures/data');
    await request(endpoints.createDraft, { params: { name: 'card-lost' }, body: { graph: fixtureGraph('card-lost'), base: { version: 'v003', sha256: 'x' } } });
    // the list refetches: v003 is no longer the newest
    await act(async () => { await queryClient.invalidateQueries({ queryKey: apiQuery(endpoints.flows).queryKey }); });
    await userEvent.click(screen.getByRole('combobox', { name: 'Flow version' }));
    await waitFor(() => { expect(screen.getByRole('option', { name: /^v4/ })).toBeTruthy(); });
    await userEvent.keyboard('{Escape}');
    expect(saveButton().getAttribute('aria-disabled')).toBeNull();
    await userEvent.click(saveButton());
    expect(await screen.findByText(/Ari Admin saved v4 at \d{1,2}:\d{2}( [AP]M)?\. Your edits are not saved/)).toBeTruthy();
  });

  it('shows the issues of a refused save and keeps the edits', async () => {
    await open();
    await addStep('Action');
    await userEvent.click(saveButton()); // before the debounced check answers
    expect(await screen.findByText(/The flow has problems/)).toBeTruthy();
    expect(screen.getByText('Fix 1 error before saving.')).toBeTruthy();
    expect(screen.getByText('Unsaved changes')).toBeTruthy();
    expect(screen.getByText('1 problem')).toBeTruthy();
    expect(screen.queryByText('Draft saved.')).toBeNull();
  });

  it('still saves when only the check is unavailable, because the save checks again', async () => {
    await open();
    await addSay();
    scenarioFor(/\/validate$/, 'unavailable');
    await userEvent.click(saveButton());
    expect(await screen.findByText('Draft saved.')).toBeTruthy();
  });

  it('says plainly when the store is not configured, with the reference, and keeps the edits', async () => {
    await open();
    await addSay();
    scenarioFor(/\/drafts$/, 'unavailable');
    await userEvent.click(saveButton());
    expect(await screen.findByText(/Flows are not available/)).toBeTruthy();
    expect(screen.getAllByText('e-7f31c2').length).toBeGreaterThan(0);
    expect(screen.queryByText('Draft saved.')).toBeNull();
    expect(screen.getByText('Unsaved changes')).toBeTruthy();
  });

  it('shows a 403 on save in plain words', async () => {
    await open();
    await addSay();
    scenarioFor(/\/drafts$/, 'forbidden');
    await userEvent.click(saveButton());
    expect(await screen.findByText(/You cannot save drafts/)).toBeTruthy();
  });

  it('does not validate or show Save to a view-only user', async () => {
    setFixtureUser('supervisor');
    renderApp('/flows/card-lost?version=v003');
    await screen.findByRole('group', { name: 'Flow canvas' });
    expect(screen.queryByRole('button', { name: 'Save draft' })).toBeNull();
    await act(async () => { await new Promise((r) => setTimeout(r, 700)); });
    expect(screen.queryByText('No problems')).toBeNull();
  });
});
