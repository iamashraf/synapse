import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it } from 'vitest';
import { setFixtureUser } from '@/api/fixtures/control';
import { renderApp } from '@/test/helpers';
import { fixtureControl, resetDocumentsFixtures, uploadCalls } from './fixtureApi';

const mountList = () => renderApp('/knowledge/documents');
const providers = async () => within(await screen.findByRole('table', { name: 'Knowledge providers' }));
const pick = (name: string) => userEvent.upload(screen.getByLabelText(/^File/), new File(['# T\n\ntext'], name, { type: 'text/plain' }));
const formatControl = () => screen.queryByRole('group', { name: 'Ingest format' });

beforeEach(() => { setFixtureUser('admin'); resetDocumentsFixtures(); });

describe('knowledge providers, shipped config: nothing new in the upload', () => {
  it('lists the one entry with its ground path, no flags, its store and health', async () => {
    mountList();
    const t = await providers();
    expect(t.getAllByRole('row').length).toBe(2);
    for (const text of ['citetrail', '/v1/ground', 'Nothing', 'Ready']) expect(t.getAllByText(text).length).toBeGreaterThan(0);
  });

  it('puts Health right after the entry name and shows the breaker, so a narrow screen that scrolls sideways still shows the health', async () => {
    mountList();
    const t = await providers();
    const heads = t.getAllByRole('columnheader').map((h) => h.textContent);
    expect(heads.slice(0, 2)).toEqual(['Entry', 'Health']);
    expect(heads).toContain('Breaker');
    expect(t.getByText('Closed')).toBeTruthy();
  });

  it('keeps the table off the note above it with a spacing wrapper', async () => {
    mountList();
    await providers();
    expect(screen.getByRole('table', { name: 'Knowledge providers' }).closest('.dc-prov-table')).not.toBeNull();
  });

  it('offers no ingest format and sends the same upload body as before', async () => {
    mountList();
    await providers();
    expect(formatControl()).toBeNull();
    await pick('golden.md');
    await userEvent.click(screen.getByRole('button', { name: 'Upload as draft' }));
    await waitFor(() => { expect(uploadCalls.length).toBe(1); });
    expect(Object.keys(uploadCalls[0] ?? {})).toEqual(['filename', 'content_b64', 'audience', 'tags']);
  });
});

describe('knowledge providers, an OKF v2 entry', () => {
  it('offers OKF v2 while its provider confirms okf_nav, and sends it only when chosen', async () => {
    fixtureControl.providers = 'okf';
    mountList();
    const t = await providers();
    expect(t.getByText('/v2/ground')).toBeTruthy();
    expect(t.getByText('okf_nav met')).toBeTruthy();
    const group = await screen.findByRole('group', { name: 'Ingest format' });
    await pick('plain.md');
    await userEvent.click(screen.getByRole('button', { name: 'Upload as draft' }));
    await waitFor(() => { expect(uploadCalls.length).toBe(1); });
    expect(uploadCalls[0]).not.toHaveProperty('format');
    await userEvent.click(within(group).getByRole('button', { name: 'OKF v2' }));
    await pick('okf.md');
    await userEvent.click(await screen.findByRole('button', { name: 'Upload as draft' }, { timeout: 2000 }));
    await waitFor(() => { expect(uploadCalls.length).toBe(2); });
    expect(uploadCalls[1]).toHaveProperty('format', 'okf_v2');
  });

  it('says exactly what OKF v2 means: the navigation path, not a change to what is stored', async () => {
    fixtureControl.providers = 'okf';
    mountList();
    await screen.findByRole('group', { name: 'Ingest format' });
    expect(screen.getByText('OKF v2 marks the knowledge source as served over the OKF v2 navigation path. It does not change what is stored.')).toBeTruthy();
  });

  it('when OKF v2 goes away while chosen, the form says so and goes back to Standard', async () => {
    fixtureControl.providers = 'okf';
    mountList();
    const group = await screen.findByRole('group', { name: 'Ingest format' });
    await userEvent.click(within(group).getByRole('button', { name: 'OKF v2' }));
    fixtureControl.providers = 'okfDown';   // the provider leaves while the reader fills the form
    await pick('flip.md');
    await userEvent.click(screen.getByRole('button', { name: 'Upload as draft' }));
    await waitFor(() => { expect(uploadCalls.length).toBe(1); });
    expect(uploadCalls[0]).toHaveProperty('format', 'okf_v2');
    expect(await screen.findByText('OKF v2 is no longer offered, so the format is back to Standard.')).toBeTruthy();
    expect(formatControl()).toBeNull();
    await pick('flip.md');
    await userEvent.click(await screen.findByRole('button', { name: 'Upload as draft' }, { timeout: 2000 }));
    await waitFor(() => { expect(uploadCalls.length).toBe(2); });
    expect(uploadCalls[1]).not.toHaveProperty('format');
  });

  it('hides OKF v2 when the provider is not reachable: the flag reads unknown, never met', async () => {
    fixtureControl.providers = 'okfDown';
    mountList();
    const t = await providers();
    expect(t.getByText('okf_nav unknown')).toBeTruthy();
    expect(t.getByText('Not reachable')).toBeTruthy();
    expect(formatControl()).toBeNull();
  });

  it('shows an empty state when no provider is configured', async () => {
    fixtureControl.providers = 'none';
    mountList();
    expect(await screen.findByText('No knowledge providers')).toBeTruthy();
  });

  it('hides OKF v2 when the providers view itself fails', async () => {
    fixtureControl.providers = 'okf';
    fixtureControl.scenario = 'error';
    mountList();
    expect(await screen.findByText('Provider status is not available right now.')).toBeTruthy();
    expect(formatControl()).toBeNull();
  });
});
