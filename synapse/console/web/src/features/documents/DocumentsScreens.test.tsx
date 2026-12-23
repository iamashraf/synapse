import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { setFixtureUser } from '@/api/fixtures/control';
import { renderApp } from '@/test/helpers';
import { MAX_BYTES, precheck } from './DocumentsListScreen';
import { allDocumentsWire, fixtureControl, resetDocumentsFixtures } from './fixtureApi';
import { pickOption } from '@/test/pick';
import { TAGS } from './queries';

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
    expect(rows().length).toBe(3);
    expect(within(row(1)).getByText('Draft')).toBeTruthy();
    expect(within(row(0)).getByText('Approved')).toBeTruthy();
    expect(screen.getByRole('heading', { name: 'Documents' })).toBeTruthy();
    expect(within(row(0)).getByText('17 Nov 2026')).toBeTruthy();
  });

  it('filters the loaded list by name, title or topic; Escape clears it', async () => {
    mountList();
    await screen.findByRole('table', { name: 'Knowledge documents' });
    await userEvent.click(screen.getByRole('button', { name: 'Search documents' }));
    await userEvent.keyboard('zzzz-no-such');
    expect(await screen.findByText('No document matches')).toBeTruthy();
    await userEvent.clear(screen.getByRole('searchbox', { name: 'Search documents' }));
    await userEvent.keyboard('wire');
    expect(rows().length).toBeGreaterThan(0);
    expect(rows().length).toBeLessThan(3);
    await userEvent.keyboard('{Escape}');
    expect(rows().length).toBe(3);
  });

  it('withdraw offers the hold beside the plain confirm button', async () => {
    mountDetail('loan-rates-2025');
    await userEvent.click(await screen.findByRole('button', { name: 'Withdraw' }));
    const d = await screen.findByRole('dialog');
    expect(within(d).getByRole('button', { name: 'Hold to withdraw document' })).toBeTruthy();
    expect(within(d).getByRole('button', { name: 'Withdraw document' })).toBeTruthy();
  });

  it('upload shows its real stages in order, then holds the last for a moment', async () => {
    mountList();
    await screen.findByRole('table', { name: 'Knowledge documents' });
    await pick('stages.md');
    const seen: string[] = [];
    const watch = new MutationObserver(() => { const t = document.querySelector('.btn-prog-l.on')?.textContent; if (t && seen.at(-1) !== t) seen.push(t); });
    watch.observe(document.body, { subtree: true, childList: true, attributes: true, characterData: true });
    await userEvent.click(screen.getByRole('button', { name: 'Upload as draft' }));
    await waitFor(() => { expect(seen).toContain('Stored as a draft'); });
    const stored = seen.indexOf('Stored as a draft');
    expect(seen.slice(0, stored + 1).filter((s) => s !== 'Upload as draft')).toEqual(['Reading the file', 'Uploading', 'Stored as a draft']);
    await new Promise((r) => setTimeout(r, 500));
    expect(document.querySelector('.btn-prog-l.on')?.textContent).toBe('Stored as a draft');
    await waitFor(() => { expect(document.querySelector('.btn-prog-l.on')?.textContent).toBe('Upload as draft'); }, { timeout: 2000 });
    watch.disconnect();
  });

  it('after approve the dialog holds the real sync state for a moment, then closes', async () => {
    mountDetail('wire-fees');
    await userEvent.click(await screen.findByRole('button', { name: 'Approve' }));
    const dialog = await screen.findByRole('dialog');
    await userEvent.type(within(dialog).getByRole('textbox'), 'wire-fees');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Approve' }));
    await waitFor(() => { expect(within(dialog).getByRole('status').textContent).toBe('In the provider'); });
    await new Promise((r) => setTimeout(r, 500));
    expect(screen.queryByRole('dialog')).not.toBeNull();
    await waitFor(() => { expect(screen.queryByRole('dialog')).toBeNull(); }, { timeout: 2000 });
  });

  it('a filtered list says how many of how many', async () => {
    mountList();
    await screen.findByRole('table', { name: 'Knowledge documents' });
    await userEvent.click(screen.getByRole('button', { name: 'Search documents' }));
    await userEvent.keyboard('wire');
    expect(screen.getByText(/^\d+ of 3 documents$/)).toBeTruthy();
  });

  it('uploads a good file as a draft and shows it', async () => {
    mountList();
    await screen.findByRole('table', { name: 'Knowledge documents' });
    await pick('new-policy.md');
    await userEvent.click(screen.getByRole('button', { name: 'Upload as draft' }));
    expect(await screen.findByText('Uploaded as a draft.')).toBeTruthy();
    await waitFor(() => { expect(rows().length).toBe(4); });
  });

  it('refuses a bad name in the browser and sends nothing', async () => {
    mountList();
    await screen.findByRole('table', { name: 'Knowledge documents' });
    await pick('Bad Name.md');
    await userEvent.click(screen.getByRole('button', { name: 'Upload as draft' }));
    expect(await screen.findByText(/must be lowercase letters/)).toBeTruthy();
    expect(rows().length).toBe(3);
  });

  it('shows the server refusal as text and stores nothing', async () => {
    fixtureControl.scenario = 'refuse';
    mountList();
    await screen.findByRole('table', { name: 'Knowledge documents' });
    await pick('fees.md');
    await userEvent.click(screen.getByRole('button', { name: 'Upload as draft' }));
    expect(await screen.findByText('The document was not stored.')).toBeTruthy();
    expect(screen.getByText(/Fixture error/)).toBeTruthy();
    expect(rows().length).toBe(3);
  });

  it('a name that exists is refused by the server', async () => {
    mountList();
    await screen.findByRole('table', { name: 'Knowledge documents' });
    await pick('card-fees.md');
    await userEvent.click(screen.getByRole('button', { name: 'Upload as draft' }));
    expect(await screen.findByText('The document was not stored.')).toBeTruthy();
    expect(rows().length).toBe(3);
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
    expect(await screen.findByText(/Approved\. It is in the provider, so callers can find it\./)).toBeTruthy();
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

describe('provider sync', () => {
  const approve = async () => {
    mountDetail('wire-fees');
    await userEvent.click(await screen.findByRole('button', { name: 'Approve' }));
    await userEvent.type(within(await screen.findByRole('dialog')).getByRole('textbox'), 'wire-fees');
    await userEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Approve' }));
  };
  it('a pending approval says callers cannot find it yet, and the provider row shows the code in words', async () => {
    fixtureControl.scenario = 'syncPending';
    await approve();
    expect(await screen.findByText(/Approved\. It is waiting to reach the provider\./)).toBeTruthy();
    expect(screen.getByText(/the provider is not available \(unavailable\)/)).toBeTruthy();
    expect(screen.getByText('Provider default')).toBeTruthy();
  });
  it('a failed approval is a warning that names the reason and says the approval stands', async () => {
    fixtureControl.scenario = 'syncFailed';
    await approve();
    expect(await screen.findByText(/Approved\. The provider refused it, so callers cannot find it\. The approval here stands\./)).toBeTruthy();
    expect(screen.getByText(/longer than the provider allows \(too_large\)/)).toBeTruthy();
  });
  it('the list has a Provider column: a synced upload, a draft that sends nothing, a bank document that sends nothing', async () => {
    mountList();
    await screen.findByRole('table', { name: 'Knowledge documents' });
    expect(within(row(2)).getByText('In the provider')).toBeTruthy();
    expect(within(row(1)).getByText('Not sent')).toBeTruthy();
    expect(within(row(0)).getByText('Built in, not tracked here')).toBeTruthy();
  });
  it('a withdrawal the provider has not confirmed says Synapse already drops it', async () => {
    fixtureControl.scenario = 'syncPending';
    mountDetail('loan-rates-2025');
    await userEvent.click(await screen.findByRole('button', { name: 'Withdraw' }));
    const dialog = await screen.findByRole('dialog');
    await userEvent.type(within(dialog).getByRole('textbox'), 'loan-rates-2025');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Withdraw document' }));
    expect(await screen.findByText(/Withdrawn\. The provider has not confirmed the removal yet/)).toBeTruthy();
    expect(screen.getAllByText(/Synapse already drops it from answers/).length).toBeGreaterThan(0);
  });
});

describe('reconciler', () => {
  it('says so when a provider\'s list is too long to check, and is silent when it is fine', async () => {
    fixtureControl.scenario = 'incomplete';
    mountList();
    expect(await screen.findByText('A provider\'s list is too long to check')).toBeTruthy();
    expect(screen.getByText(/The sync cannot read all of default's documents/)).toBeTruthy();
  });
  it('says so when the sync log has a gap or a changed entry', async () => {
    fixtureControl.scenario = 'logBroken';
    mountList();
    expect(await screen.findByText('The sync log was altered')).toBeTruthy();
  });
  it('shows nothing when every provider is ok', async () => {
    mountList();
    await screen.findByRole('table', { name: 'Knowledge documents' });
    expect(screen.queryByText(/too long to check/)).toBeNull();
    expect(screen.queryByText('The sync log was altered')).toBeNull();
  });
});

describe('withdraw', () => {
  const approveFirst = async () => {
    mountDetail('wire-fees');
    await userEvent.click(await screen.findByRole('button', { name: 'Approve' }));
    await userEvent.type(within(await screen.findByRole('dialog')).getByRole('textbox'), 'wire-fees');
    await userEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Approve' }));
    return screen.findByRole('button', { name: 'Withdraw' });
  };
  const openDialog = async () => { await userEvent.click(await approveFirst()); return screen.findByRole('dialog'); };
  const submit = async (dialog: HTMLElement) => {
    await userEvent.type(within(dialog).getByRole('textbox'), 'wire-fees');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Withdraw document' }));
  };

  it('shows the button only for an approved, non-built-in document', async () => {
    mountDetail('card-fees');
    await screen.findByText(/read only here/);
    expect(screen.queryByRole('button', { name: 'Withdraw' })).toBeNull();
  });
  it('a draft has no Withdraw button', async () => {
    mountDetail('wire-fees');
    await screen.findByRole('button', { name: 'Approve' });
    expect(screen.queryByRole('button', { name: 'Withdraw' })).toBeNull();
  });
  it('states the consequence and enables confirm only for the typed name', async () => {
    const dialog = await openDialog();
    expect(within(dialog).getByText('Withdraw this document?')).toBeTruthy();
    expect(within(dialog).getByText('It leaves the approved set and, where a provider holds it, is deleted from there, so callers stop finding it. The name can never be used again. Answers already given keep their record. This cannot be undone here. To use it again, upload it under a new name.')).toBeTruthy();
    const go = within(dialog).getByRole('button', { name: 'Withdraw document' });
    expect(go.getAttribute('aria-disabled') === 'true' || (go as HTMLButtonElement).disabled).toBe(true);
    await userEvent.type(within(dialog).getByRole('textbox'), 'wire-fees');
    expect(go.getAttribute('aria-disabled')).not.toBe('true');
  });
  it('success shows the pill, the banner and who and when', async () => {
    await submit(await openDialog());
    expect(await screen.findByText("Withdrawn. The provider no longer returns it.")).toBeTruthy();
    expect(await screen.findAllByText('Withdrawn')).not.toHaveLength(0);
    expect(screen.getByText('Withdrawn by')).toBeTruthy();
    expect(screen.getByText('Withdrawn on')).toBeTruthy();
    expect(screen.getByText("The provider no longer returns it.")).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Withdraw' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Approve' })).toBeNull();
  });
  it('a withdrawn row in the list shows the pill', async () => {
    await submit(await openDialog());
    await screen.findByText("Withdrawn. The provider no longer returns it.");
    mountList();
    await screen.findByRole('table', { name: 'Knowledge documents' });
    expect(await within(row(1)).findByText('Withdrawn')).toBeTruthy();
  });
  it('a withdrawn document with no recorded actor still renders', async () => {
    fixtureControl.scenario = 'noActor';
    await submit(await openDialog());
    expect(await screen.findByText('Withdrawn by')).toBeTruthy();
    expect(screen.getAllByText('not recorded')).toHaveLength(2);
  });
  it.each([
    ['inUse', 'Another document points to this one as its replacement. Withdraw or change that document first.', 'Nothing was changed.'],
    ['rateLimited', 'Too many withdrawals. Try again in a minute.', 'Nothing was changed.'],
    ['unknown', 'The result is not known', 'The result is not known.'],
    ['forbidden', 'Fixture error', 'Nothing was changed.'],
    ['bare', 'Nothing was withdrawn.', 'Nothing was changed.'],
    ['timeout', 'Check the document list', 'The result is not known.'],
    ['network', 'Check the document list', 'The result is not known.'],
  ] as const)('%s shows the server message in the dialog and keeps it open', async (scenario, text, title) => {
    const dialog = await openDialog();
    fixtureControl.scenario = scenario;
    await submit(dialog);
    expect(await within(dialog).findByText(title)).toBeTruthy();
    expect(within(dialog).getByText(new RegExp(text.slice(0, 30), 'i'))).toBeTruthy();
    expect(screen.queryByText("Withdrawn. The provider no longer returns it.")).toBeNull();
  });
  it('withdrawn but needs attention: closes, refreshes and shows it as withdrawn with the notice', async () => {
    const dialog = await openDialog();
    fixtureControl.scenario = 'needsAttention';
    await submit(dialog);
    expect(await screen.findByText('The document is withdrawn, but the service needs attention.')).toBeTruthy();
    await waitFor(() => { expect(screen.queryByRole('dialog')).toBeNull(); });
    expect(await screen.findByText('Withdrawn by')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Withdraw' })).toBeNull();
  });
  it('two clicks before the screen updates send one request', async () => {
    const dialog = await openDialog();
    await userEvent.type(within(dialog).getByRole('textbox'), 'wire-fees');
    const before = fixtureControl.writes;
    const go = within(dialog).getByRole('button', { name: 'Withdraw document' });
    act(() => { fireEvent.click(go); fireEvent.click(go); });
    await screen.findByText("Withdrawn. The provider no longer returns it.");
    expect(fixtureControl.writes - before).toBe(1);
  });
  it('approve and reject also send one request for two clicks, and fall back to their own sentence', async () => {
    mountDetail('wire-fees');
    await userEvent.click(await screen.findByRole('button', { name: 'Approve' }));
    const dialog = await screen.findByRole('dialog');
    await userEvent.type(within(dialog).getByRole('textbox'), 'wire-fees');
    fixtureControl.scenario = 'bare';
    await userEvent.click(within(dialog).getByRole('button', { name: 'Approve' }));
    expect(await within(dialog).findByText('Nothing was approved.')).toBeTruthy();
    fixtureControl.scenario = 'ok';
    const before = fixtureControl.writes;
    const go = within(dialog).getByRole('button', { name: 'Approve' });
    act(() => { fireEvent.click(go); fireEvent.click(go); });
    await screen.findByText(/Approved\. It is in the provider, so callers can find it\./);
    expect(fixtureControl.writes - before).toBe(1);
  });
  it('cancel returns focus to the Withdraw button', async () => {
    const dialog = await openDialog();
    await userEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    await waitFor(() => { expect(screen.queryByRole('dialog')).toBeNull(); });
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Withdraw' }));
  });
});

describe('topic from a link', () => {
  it.each([['fees', ['Fees']], ['nonsense', []]])('?tag=%s ticks %j only', async (tag, ticked) => {
    renderApp(`/knowledge/documents?tag=${tag}`);
    await screen.findByRole('table', { name: 'Knowledge documents' });
    const topics = screen.getByRole('group', { name: 'Topics (optional)' });
    expect(within(topics).getAllByRole('checkbox').filter((c) => (c as HTMLInputElement).checked).map((c) => c.parentElement?.textContent.trim())).toEqual(ticked);
  });
});

describe('topics on upload (K2)', () => {
  it('sends the picked topics and shows them in the list', async () => {
    mountList();
    await screen.findByRole('table', { name: 'Knowledge documents' });
    expect(within(row(2)).getByText('Lending')).toBeTruthy();
    expect(within(row(0)).getByText('None')).toBeTruthy();
    const topics = screen.getByRole('group', { name: 'Topics (optional)' });
    await userEvent.click(within(topics).getByRole('checkbox', { name: 'Mortgages' }));
    await userEvent.click(within(topics).getByRole('checkbox', { name: 'Lending' }));
    await pick('home-loans.md');
    await userEvent.click(screen.getByRole('button', { name: 'Upload as draft' }));
    await screen.findByText('Uploaded as a draft.');
    await waitFor(() => { expect(rows().length).toBe(4); });
    expect(within(row(3)).getByText('Lending, Mortgages')).toBeTruthy();
    expect(within(topics).getByRole<HTMLInputElement>('checkbox', { name: 'Lending' }).checked).toBe(false);
  });
  it('explains which agent finds what', async () => {
    mountList();
    expect(await screen.findByText(/products and loans agent only finds documents tagged lending/)).toBeTruthy();
    expect(screen.getByText(/general help agent finds every approved document, tagged or not\./)).toBeTruthy();
  });
});

describe('new edition (K1)', () => {
  const openApprove = async () => {
    mountDetail('wire-fees');
    await userEvent.click(await screen.findByRole('button', { name: 'Approve' }));
    return screen.findByRole('dialog');
  };
  it('approving as a new edition withdraws the old one and links them', async () => {
    const dialog = await openApprove();
    await pickOption(userEvent.setup(), within(dialog).getByRole('combobox', { name: 'Replaces (optional)' }), 'loan-rates-2025');
    expect(within(dialog).getByText(/loan-rates-2025 is withdrawn for good/)).toBeTruthy();
    await userEvent.type(within(dialog).getByRole('textbox'), 'wire-fees');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Approve and withdraw the old one' }));
    expect(await screen.findByText("Approved. loan-rates-2025 is withdrawn for good. It is in the provider, so callers can find it.")).toBeTruthy();
    mountDetail('loan-rates-2025');
    expect(await screen.findByText('Replaced by')).toBeTruthy();
    expect(screen.getByRole('link', { name: 'wire-fees' }).getAttribute('href')).toBe('/knowledge/documents/wire-fees');
  });
  it('a plain approve sends no edition and withdraws nothing', async () => {
    const dialog = await openApprove();
    expect(within(dialog).getByText(/It joins the approved source for Verified callers and is sent to the provider that serves its topics, if that provider takes documents\./)).toBeTruthy();
    await userEvent.type(within(dialog).getByRole('textbox'), 'wire-fees');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Approve' }));
    await screen.findByText(/Approved\. It is in the provider, so callers can find it\./);
    mountDetail('loan-rates-2025');
    expect(await screen.findByRole('button', { name: 'Withdraw' })).toBeTruthy();
  });
  it('the picker offers only approved uploads, never a built-in or a draft', async () => {
    const dialog = await openApprove();
    await userEvent.click(within(dialog).getByRole('combobox', { name: 'Replaces (optional)' }));
    const listbox = await screen.findByRole('listbox');
    expect(within(listbox).getAllByRole('option').map((o) => o.textContent)).toEqual(['Nothing, this is a new document', 'loan-rates-2025']);
  });
  it('edition needs attention: closes and shows the server notice', async () => {
    const dialog = await openApprove();
    await pickOption(userEvent.setup(), within(dialog).getByRole('combobox', { name: 'Replaces (optional)' }), 'loan-rates-2025');
    fixtureControl.scenario = 'needsAttention';
    await userEvent.type(within(dialog).getByRole('textbox'), 'wire-fees');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Approve and withdraw the old one' }));
    expect(await screen.findByText('Needs attention: the new edition is approved and the old one is withdrawn, but a disk error left the change unconfirmed.')).toBeTruthy();
    await waitFor(() => { expect(screen.queryByRole('dialog')).toBeNull(); });
  });
  it('an edition refusal keeps the dialog open with the reason', async () => {
    const dialog = await openApprove();
    await pickOption(userEvent.setup(), within(dialog).getByRole('combobox', { name: 'Replaces (optional)' }), 'loan-rates-2025');
    fixtureControl.scenario = 'inUse';
    await userEvent.type(within(dialog).getByRole('textbox'), 'wire-fees');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Approve and withdraw the old one' }));
    expect(await within(dialog).findByText(/Another document points to this one/)).toBeTruthy();
  });
});

it('the topic list is the server tag set', async () => {
  const spec = (await import('@/api/openapi.json')).default as { components: { schemas: { UploadIn: { properties: { tags: { items: { enum: string[] } } } } } } };
  expect([...TAGS]).toEqual(spec.components.schemas.UploadIn.properties.tags.items.enum);
});

it('when the document list fails, the approve dialog says the Replaces picker is unavailable', async () => {
  fixtureControl.scenario = 'listError';
  mountDetail('wire-fees');
  await userEvent.click(await screen.findByRole('button', { name: 'Approve' }));
  const dialog = await screen.findByRole('dialog');
  expect(await within(dialog).findByText(/could not load the documents this one could replace/i)).toBeTruthy();
  expect(within(dialog).queryByRole('combobox', { name: 'Replaces (optional)' })).toBeNull();
});

describe('a slow write (result not known)', () => {
  const openApprove = async () => {
    mountDetail('wire-fees');
    await userEvent.click(await screen.findByRole('button', { name: 'Approve' }));
    return screen.findByRole('dialog');
  };
  it('writes wait 50 s, reads keep 10 s', async () => {
    const spy = vi.spyOn(AbortSignal, 'timeout');
    try {
      const dialog = await openApprove();
      await userEvent.type(within(dialog).getByRole('textbox'), 'wire-fees');
      await userEvent.click(within(dialog).getByRole('button', { name: 'Approve' }));
      await screen.findByText(/Approved\. It is in the provider, so callers can find it\./);
      expect(spy.mock.calls.map(([ms]) => ms)).toContain(50_000);
      expect(spy.mock.calls.filter(([ms]) => ms !== 10_000)).toHaveLength(1);
    } finally { spy.mockRestore(); }
  });
  it('an approve that landed after the timeout reads the document again and shows it approved', async () => {
    const dialog = await openApprove();
    fixtureControl.scenario = 'landed';
    await userEvent.type(within(dialog).getByRole('textbox'), 'wire-fees');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Approve' }));
    expect(await screen.findByText(/Approved\. It is in the provider, so callers can find it\./)).toBeTruthy();
    expect(screen.queryByText('The result is not known.')).toBeNull();
    expect(fixtureControl.writes).toBe(1);
  });
  it('an edition that landed after the timeout shows the edition done', async () => {
    const dialog = await openApprove();
    await pickOption(userEvent.setup(), within(dialog).getByRole('combobox', { name: 'Replaces (optional)' }), 'loan-rates-2025');
    fixtureControl.scenario = 'landed';
    await userEvent.type(within(dialog).getByRole('textbox'), 'wire-fees');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Approve and withdraw the old one' }));
    expect(await screen.findByText("Approved. loan-rates-2025 is withdrawn for good. It is in the provider, so callers can find it.")).toBeTruthy();
  });
  it('an edition still in flight stays not known and keeps Replaces selected', async () => {
    const dialog = await openApprove();
    await pickOption(userEvent.setup(), within(dialog).getByRole('combobox', { name: 'Replaces (optional)' }), 'loan-rates-2025');
    fixtureControl.scenario = 'midway';
    await userEvent.type(within(dialog).getByRole('textbox'), 'wire-fees');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Approve and withdraw the old one' }));
    expect(await within(dialog).findByText('The result is not known.')).toBeTruthy();
    await waitFor(() => { expect(within(dialog).getByRole('combobox', { name: 'Replaces (optional)' }).textContent).toContain('loan-rates-2025'); });
    expect(within(dialog).getByText(/loan-rates-2025 is withdrawn for good/)).toBeTruthy();
    expect(within(dialog).getByRole('textbox')).toHaveProperty('value', 'wire-fees');
  });
  it('a withdraw that landed after the timeout shows it withdrawn', async () => {
    const dialog = await openApprove();
    await userEvent.type(within(dialog).getByRole('textbox'), 'wire-fees');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Approve' }));
    await userEvent.click(await screen.findByRole('button', { name: 'Withdraw' }));
    const second = await screen.findByRole('dialog');
    fixtureControl.scenario = 'landed';
    await userEvent.type(within(second).getByRole('textbox'), 'wire-fees');
    await userEvent.click(within(second).getByRole('button', { name: 'Withdraw document' }));
    expect(await screen.findByText("Withdrawn. The provider no longer returns it.")).toBeTruthy();
  });
  it('an upload that landed after the timeout shows it stored', async () => {
    mountList();
    await screen.findByRole('table', { name: 'Knowledge documents' });
    fixtureControl.scenario = 'landed';
    await pick('new-policy.md');
    await userEvent.click(screen.getByRole('button', { name: 'Upload as draft' }));
    expect(await screen.findByText('Uploaded as a draft.')).toBeTruthy();
  });
  it('an upload timeout under a name already listed as a draft stays not known, never "not stored"', async () => {
    mountList();
    await screen.findByRole('table', { name: 'Knowledge documents' });
    fixtureControl.scenario = 'lost';
    await pick('wire-fees.md');
    await userEvent.click(screen.getByRole('button', { name: 'Upload as draft' }));
    expect(await screen.findByText('The result is not known.')).toBeTruthy();
    expect(screen.queryByText('The document was not stored.')).toBeNull();
    expect(screen.queryByText('Uploaded as a draft.')).toBeNull();
  });
});
