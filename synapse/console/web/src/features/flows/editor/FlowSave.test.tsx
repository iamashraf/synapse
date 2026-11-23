import { act, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { setTransport, type Scenario } from '@/api';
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
  await userEvent.click(await screen.findByRole('menuitem', { name: `Add step: ${label}` }));
};
const addSay = () => addStep('Say');
/** Answers the given routes with a scenario; the rest as normal. */
const scenarioFor = (path: RegExp, scenario: Scenario) => { setTransport((req) => fixtureTransport(path.test(req.url) ? { ...req, scenario } : req)); };

describe('validate and save draft', () => {
  it('checks the loaded flow, then says there are no errors, and explains why Save is off', async () => {
    await open();
    expect(await screen.findByText('Checking…')).toBeTruthy();
    expect(await screen.findByText('No errors')).toBeTruthy();
    expect(saveButton().getAttribute('aria-disabled')).toBe('true');
    expect(screen.getByText('No changes to save.')).toBeTruthy();
  });

  it('keeps "No changes to save." as text and gives the Publish reason through aria-describedby, not beside the button', async () => {
    await open();
    expect(screen.getByText('No changes to save.').getAttribute('role')).toBeNull();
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
    await screen.findByText('No errors');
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

  it('keeps the edits and offers a reload on stale_base, and never says saved', async () => {
    await open('/flows/card-lost?version=v003');
    await addSay();
    // someone else saves first: the fixture's latest moves to v004
    const { request, endpoints } = await import('@/api');
    const { fixtureGraph } = await import('@/api/fixtures/data');
    await request(endpoints.createDraft, { params: { name: 'card-lost' }, body: { graph: fixtureGraph('card-lost'), base: { version: 'v003', sha256: 'x' } } });
    await userEvent.click(saveButton());
    expect(await screen.findByText(/Someone else saved a newer version/)).toBeTruthy();
    expect(screen.queryByText('Draft saved.')).toBeNull();
    expect(screen.getByText('Unsaved changes')).toBeTruthy();
    await userEvent.click(screen.getByRole('button', { name: 'Open the latest version' }));
    expect(await screen.findByRole('dialog', { name: /Leave without saving/ })).toBeTruthy();
  });

  it('shows the issues of a refused save and keeps the edits', async () => {
    await open();
    await addStep('Action');
    await userEvent.click(saveButton()); // before the debounced check answers
    expect(await screen.findByText(/The flow has problems/)).toBeTruthy();
    expect(screen.getByText('Fix 1 error before saving.')).toBeTruthy();
    expect(screen.getByText('1 problem')).toBeTruthy(); // the bar shows the problems in place of the Unsaved pill, to stay on one row
    expect(screen.getByText(/Your edits are still here/)).toBeTruthy();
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
    expect(screen.queryByText('No errors')).toBeNull();
  });
});
