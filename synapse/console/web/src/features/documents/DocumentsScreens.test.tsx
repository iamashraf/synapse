import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it } from 'vitest';
import { setFixtureUser } from '@/api/fixtures/control';
import { renderApp } from '@/test/helpers';
import { MAX_BYTES, precheck } from './DocumentsListScreen';
import { allDocumentsWire, fixtureControl, resetDocumentsFixtures } from './fixtureApi';

const mountList = () => renderApp('/knowledge/documents');
const mountDetail = (doc: string) => renderApp(`/knowledge/documents/${doc}`);
const rows = () => within(screen.getByRole('table', { name: 'Knowledge documents' })).getAllByRole('row').slice(1);
const row = (i: number): HTMLElement => { const r = rows()[i]; if (r === undefined) throw new Error('missing row'); return r; };
const pick = (name: string, body = '# T\n\ntext') => userEvent.upload(screen.getByLabelText(/^File/), new File([body], name, { type: 'text/plain' }));

beforeEach(() => { setFixtureUser('admin'); resetDocumentsFixtures(); });

describe('precheck', () => {
  it.each(['../x.md', 'a/b.md', 'Wire.md', 'x.exe', 'x.md.exe', 'x y.md', '1x.md', `${'a'.repeat(50)}.md`, '.md', 'x.MD'])('refuses %s', (name) => {
    expect(precheck({ name, size: 10 })).not.toBeNull();
  });
  it('accepts a good name and refuses empty or oversize', () => {
    expect(precheck({ name: 'wire-fees.pdf', size: 10 })).toBeNull();
    expect(precheck({ name: 'a.md', size: 0 })).toMatch(/empty/);
    expect(precheck({ name: 'a.md', size: MAX_BYTES + 1 })).toMatch(/larger than 2 MB/);
    expect(precheck({ name: 'a.md', size: MAX_BYTES })).toBeNull();
  });
});

describe('documents list', () => {
  it('shows name, audience, status and size, a draft and an approved one', async () => {
    mountList();
    await screen.findByRole('table', { name: 'Knowledge documents' });
    expect(rows().length).toBe(2);
    expect(within(row(1)).getByText('Draft')).toBeTruthy();
    expect(within(row(0)).getByText('Approved')).toBeTruthy();
    expect(screen.getByRole('heading', { name: 'Documents' })).toBeTruthy();
    expect(within(row(0)).getByText('17 Nov 2026')).toBeTruthy();   // a date-only value is not shifted by the viewer's zone
  });

  it('uploads a good file as a draft and shows it', async () => {
    mountList();
    await screen.findByRole('table', { name: 'Knowledge documents' });
    await pick('new-policy.md');
    await userEvent.click(screen.getByRole('button', { name: 'Upload as draft' }));
    expect(await screen.findByText('Uploaded as a draft.')).toBeTruthy();
    await waitFor(() => { expect(rows().length).toBe(3); });
  });

  it('refuses a bad name in the browser and sends nothing', async () => {
    mountList();
    await screen.findByRole('table', { name: 'Knowledge documents' });
    await pick('Bad Name.md');
    await userEvent.click(screen.getByRole('button', { name: 'Upload as draft' }));
    expect(await screen.findByText(/must be lowercase letters/)).toBeTruthy();
    expect(rows().length).toBe(2);
  });

  it('shows the server refusal as text and stores nothing', async () => {
    fixtureControl.scenario = 'refuse';
    mountList();
    await screen.findByRole('table', { name: 'Knowledge documents' });
    await pick('fees.md');
    await userEvent.click(screen.getByRole('button', { name: 'Upload as draft' }));
    expect(await screen.findByText('The document was not stored.')).toBeTruthy();
    expect(screen.getByText(/Fixture error/)).toBeTruthy();   // the server's own sentence, shown as inert text
    expect(rows().length).toBe(2);
  });

  it('a name that exists is refused by the server', async () => {
    mountList();
    await screen.findByRole('table', { name: 'Knowledge documents' });
    await pick('card-fees.md');
    await userEvent.click(screen.getByRole('button', { name: 'Upload as draft' }));
    expect(await screen.findByText('The document was not stored.')).toBeTruthy();
    expect(rows().length).toBe(2);
  });

  it('a supervisor is stopped at the route and sees no upload', async () => {
    setFixtureUser('supervisor');
    mountList();
    expect(await screen.findByText(/the documents page/i)).toBeTruthy();
    expect(screen.queryByText('Upload a document')).toBeNull();
  });

  it.each([
    ['empty', 'No documents yet'],
    ['error', 'Could not load documents.'],
    ['notWired', 'Documents are not connected to the knowledge service'],
  ] as const)('%s', async (scenario, text) => {
    fixtureControl.scenario = scenario;
    mountList();
    expect(await screen.findByText(text)).toBeTruthy();
  });

  it('forbidden', async () => {
    fixtureControl.scenario = 'forbidden';
    mountList();
    expect(await screen.findByText(/Documents need the admin role/)).toBeTruthy();
  });

  it('loading shows a labelled skeleton first', async () => {
    fixtureControl.scenario = 'slow';
    mountList();
    expect(await screen.findByLabelText('Loading documents')).toBeTruthy();
  });
});

describe('document detail', () => {
  it('shows the preview as inert text, never markup', async () => {
    mountDetail('wire-fees');
    expect(await screen.findByText(/<img src=x onerror=alert\(1\)>/)).toBeTruthy();
    expect(document.querySelector('img')).toBeNull();
    expect(screen.getByText('Document text, untrusted')).toBeTruthy();
  });

  it('approve needs the typed name, then the draft is approved', async () => {
    mountDetail('wire-fees');
    await userEvent.click(await screen.findByRole('button', { name: 'Approve' }));
    const dialog = await screen.findByRole('dialog');
    const go = within(dialog).getByRole('button', { name: 'Approve' });
    expect(go.getAttribute('aria-disabled') === 'true' || (go as HTMLButtonElement).disabled).toBe(true);
    await userEvent.type(within(dialog).getByRole('textbox'), 'wire-fees');
    await userEvent.click(go);
    expect(await screen.findByText(/Approved\. The knowledge agent can now find it/)).toBeTruthy();
    await waitFor(() => { expect(screen.queryByRole('button', { name: 'Approve' })).toBeNull(); });
  });

  it('reject deletes the draft', async () => {
    mountDetail('wire-fees');
    await userEvent.click(await screen.findByRole('button', { name: 'Reject' }));
    const dialog = await screen.findByRole('dialog');
    await userEvent.type(within(dialog).getByRole('textbox'), 'wire-fees');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Delete draft' }));
    await waitFor(() => { expect(window.location.pathname).toBe('/knowledge/documents'); });
  });

  it('a built-in document has no buttons', async () => {
    mountDetail('card-fees');
    expect(await screen.findByText(/read only here/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Approve' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Reject' })).toBeNull();
  });

  it('a missing document says so', async () => {
    mountDetail('nothing-here');
    expect(await screen.findByText('This document is not available')).toBeTruthy();
  });
});

it('no wire fixture carries a card number or an unmasked secret', () => {
  expect(JSON.stringify(allDocumentsWire())).not.toMatch(/\d{12,}/);
});

it('a timeout on a write says the result is not known', async () => {
  fixtureControl.scenario = 'unknown';
  mountDetail('wire-fees');
  await userEvent.click(await screen.findByRole('button', { name: 'Approve' }));
  const dialog = await screen.findByRole('dialog');
  await userEvent.type(within(dialog).getByRole('textbox'), 'wire-fees');
  await userEvent.click(within(dialog).getByRole('button', { name: 'Approve' }));
  expect(await screen.findByText('The result is not known.')).toBeTruthy();
  expect(screen.queryByText('Nothing was changed.')).toBeNull();
});
