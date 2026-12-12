import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { setTransport } from '@/api';
import { fixtureApprovalRows, resetFixtureApprovals, setFixtureApprovals, type FixtureApproval } from '@/api/fixtures/approvals';
import { setFixtureUser } from '@/api/fixtures/control';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderApp } from '@/test/helpers';
import { messages as m } from './messages';

const { replacement, freezeHeld, dispute, forget } = fixtureApprovalRows;
const user = () => userEvent.setup({ advanceTimers: (ms) => vi.advanceTimersByTime(ms) });

let spy = vi.fn(fixtureTransport);
beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  setFixtureUser('agent');
  resetFixtureApprovals();
  spy = vi.fn(fixtureTransport);
  setTransport(spy);
});
afterEach(() => {
  vi.useRealTimers();
  resetFixtureApprovals();
});

const open = async (rows: readonly FixtureApproval[]) => {
  setFixtureApprovals(rows);
  renderApp('/approvals');
  return screen.findByRole('list', { name: m.listLabel });
};
const card = (name: RegExp) => screen.getByRole('listitem', { name });
const posts = (suffix: string) => spy.mock.calls.map(([r]) => r).filter((r) => r.method === 'POST' && r.url.endsWith(suffix)).map((r) => JSON.parse(r.body ?? '{}') as Record<string, unknown>);
const tick = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });

describe('approvals screen', () => {
  it('says there is nothing to approve, in one line', async () => {
    setFixtureApprovals([]);
    renderApp('/approvals');
    expect(await screen.findByText(m.empty.title)).toBeTruthy();
    expect(screen.getByText(m.empty.body)).toBeTruthy();
  });

  it('shows an unclaimed action with its plain name, the card without digits, the deadline and a Claim button', async () => {
    await open([replacement]);
    const c = card(/Order a replacement card, Call ref 7Q2K/);
    expect(within(c).getByText('Order a replacement card')).toBeTruthy();
    expect(within(c).getByText(/Debit card · frozen/)).toBeTruthy();
    expect(within(c).getByText('Not claimed')).toBeTruthy();
    expect(within(c).getByText('01:50')).toBeTruthy();
    expect(c.textContent.replace('7Q2K', '')).not.toMatch(/\d{4}/);
    expect(within(c).queryByRole('button', { name: m.approve })).toBeNull();
    await tick(3000);
    expect(within(c).getByText('01:47')).toBeTruthy();
  });

  it('names a dispute and a forget and shows the exact request each will run with, never a blank action', async () => {
    await open([dispute, forget]);
    const d = card(/Open a dispute on a payment, Call ref 9W3H/);
    const lines = within(d).getByTestId('approval-payload');
    for (const text of ['Payment', 'txn-2', 'Amount', '-189.99', 'Merchant', 'Northwind Electronics', 'Posted', '2026-11-11', 'In the caller’s words', 'I never bought this']) {
      expect(within(lines).getByText(text)).toBeTruthy();
    }
    expect(within(d).queryByText(m.noCard)).toBeNull();
    const f = card(/Delete the caller's saved data, Call ref 2P6X/);
    expect(within(f).getByText('What is deleted')).toBeTruthy();
    expect(within(f).getByText('Saved data and voice profile')).toBeTruthy();
    expect(screen.queryByText(/dropped/i)).toBeNull();  // both rows parse: none is set aside as malformed
  });

  it('claims, then approves, confirms in the live region and drops the card on the next poll', async () => {
    await open([replacement]);
    await user().click(within(card(/Order a replacement/)).getByRole('button', { name: m.claim }));
    const c = await waitFor(() => { const found = card(/Order a replacement/); within(found).getByText(m.holder.you); return found; });
    expect(posts('/claim')).toEqual([{ version: 1 }]);
    expect(within(c).getByText(/Your hold ends in/)).toBeTruthy();
    await user().click(within(c).getByRole('button', { name: m.approve }));
    const notice = screen.getByTestId('approvals-notice');
    await waitFor(() => { expect(notice.textContent).toContain(m.done.approve); });
    expect(notice.getAttribute('aria-live')).toBe('polite');
    expect(posts('/decide')).toEqual([{ outcome: 'approve', version: 2 }]);
    await waitFor(() => { expect(screen.getByText(m.empty.title)).toBeTruthy(); });
    expect(notice.textContent).toContain(m.done.approve);
  });

  it('rejects only once a reason is picked, and sends the reason and the trimmed note', async () => {
    await open([{ ...replacement, claimed_by: 'ava agent', lease_in: 28, version: 4 }]);
    const c = card(/Order a replacement/);
    await user().click(within(c).getByRole('button', { name: m.reject }));
    expect(posts('/decide')).toEqual([]);
    const confirm = within(c).getByRole('button', { name: m.rejectWith });
    expect(confirm.getAttribute('aria-disabled')).toBe('true');
    expect(within(c).getByRole('radiogroup', { name: m.reasonLegend })).toBeTruthy();
    expect(within(c).getAllByRole('radio')).toHaveLength(3);
    await user().click(within(c).getByRole('radio', { name: m.reasons.not_eligible }));
    const note = within(c).getByRole('textbox', { name: m.noteLabel });
    expect(note.getAttribute('maxlength')).toBe('200');
    expect(within(c).getByText(m.noteHint)).toBeTruthy();
    await user().type(note, '  card already replaced  ');
    await user().click(confirm);
    await waitFor(() => { expect(screen.getByTestId('approvals-notice').textContent).toContain(m.done.reject); });
    expect(posts('/decide')).toEqual([{ outcome: 'reject', version: 4, reason: 'not_eligible', note: 'card already replaced' }]);
  });

  it('leaves the note out when it is blank, and Back returns to the three actions without sending', async () => {
    await open([{ ...replacement, claimed_by: 'ava agent', lease_in: 28, version: 4 }]);
    const c = card(/Order a replacement/);
    await user().click(within(c).getByRole('button', { name: m.reject }));
    await user().click(within(c).getByRole('button', { name: m.back }));
    expect(within(c).getByRole('button', { name: m.approve })).toBeTruthy();
    await user().click(within(c).getByRole('button', { name: m.reject }));
    await user().click(within(c).getByRole('radio', { name: m.reasons.team_will_call }));
    await user().type(within(c).getByRole('textbox', { name: m.noteLabel }), '   ');
    await user().click(within(c).getByRole('button', { name: m.rejectWith }));
    await waitFor(() => { expect(posts('/decide')).toEqual([{ outcome: 'reject', version: 4, reason: 'team_will_call' }]); });
  });

  it('approves with another card picked from the options only', async () => {
    await open([{ ...replacement, claimed_by: 'ava agent', lease_in: 28, version: 2 }]);
    const c = card(/Order a replacement/);
    await user().click(within(c).getByRole('button', { name: m.changeCard }));
    const confirm = within(c).getByRole('button', { name: m.approveWith });
    expect(confirm.getAttribute('aria-disabled')).toBe('true');
    expect(within(c).getAllByRole('radio')).toHaveLength(1);
    await user().click(within(c).getByRole('radio', { name: /Credit card · active/ }));
    await user().click(confirm);
    await waitFor(() => { expect(screen.getByTestId('approvals-notice').textContent).toContain(m.done.edit); });
    expect(posts('/decide')).toEqual([{ outcome: 'edit', version: 2, card: 'card-2' }]);
  });

  it('offers no card change when the action does not allow one', async () => {
    await open([{ ...freezeHeld, claimed_by: 'ava agent' }]);
    expect(within(card(/Freeze a card/)).queryByRole('button', { name: m.changeCard })).toBeNull();
  });

  it('shows a review someone else holds read-only, with the reason', async () => {
    await open([freezeHeld]);
    const c = card(/Freeze a card, Call ref 4M8T/);
    expect(within(c).getByText('Claimed by sam')).toBeTruthy();
    const claim = within(c).getByRole('button', { name: m.claim });
    expect(claim.getAttribute('aria-disabled')).toBe('true');
    expect(within(c).getByText(m.heldBy('sam'))).toBeTruthy();
    await user().click(claim);
    expect(posts('/claim')).toEqual([]);
  });

  it('on a 409 says someone else has it and refreshes the list', async () => {
    await open([replacement]);
    // Someone else claims it between the poll and the click.
    setFixtureApprovals([{ ...replacement, claimed_by: 'sam', lease_in: 25, version: 2 }]);
    await user().click(within(card(/Order a replacement/)).getByRole('button', { name: m.claim }));
    await waitFor(() => { expect(screen.getByTestId('approvals-notice').textContent).toContain(m.conflict); });
    await waitFor(() => { expect(within(card(/Order a replacement/)).getByText('Claimed by sam')).toBeTruthy(); });
  });

  it('renews its own claim once the lease runs low, with the latest version', async () => {
    await open([{ ...replacement, claimed_by: 'ava agent', lease_in: 12, version: 3 }]);
    expect(posts('/claim')).toEqual([]);
    await tick(3000);
    await waitFor(() => { expect(posts('/claim')).toEqual([{ version: 3 }]); });
    await tick(4000);
    expect(posts('/claim')).toHaveLength(1);
    await user().click(within(card(/Order a replacement/)).getByRole('button', { name: m.approve }));
    await waitFor(() => { expect(posts('/decide')).toEqual([{ outcome: 'approve', version: 4 }]); });
  });

  it('waits for a renewal in flight before it decides, so the decision carries the claimed version', async () => {
    let release: () => void = () => undefined;
    const gate = new Promise<void>((done) => { release = done; });
    spy.mockImplementation((r) => (r.method === 'POST' && r.url.endsWith('/claim') ? gate.then(() => fixtureTransport(r)) : fixtureTransport(r)));
    await open([{ ...replacement, claimed_by: 'ava agent', lease_in: 5, version: 3 }]);
    await waitFor(() => { expect(posts('/claim')).toHaveLength(1); });
    await user().click(within(card(/Order a replacement/)).getByRole('button', { name: m.approve }));
    expect(posts('/decide')).toEqual([]);
    release();
    await waitFor(() => { expect(posts('/decide')).toEqual([{ outcome: 'approve', version: 4 }]); });
  });

  it('tries a renewal once per fetched list, so a list that stops loading cannot loop claims', async () => {
    await open([{ ...replacement, claimed_by: 'ava agent', lease_in: 5, version: 3 }]);
    await waitFor(() => { expect(posts('/claim')).toHaveLength(1); });
    // From now on the list read fails; the claim itself would still succeed.
    spy.mockImplementation((r) => (r.method === 'GET' && r.url.startsWith('/api/approvals')
      ? Promise.resolve(new Response(JSON.stringify({ error: { code: 'dependency_down', message: 'x', ref: 'e-1' } }), { status: 503 }))
      : fixtureTransport(r)));
    await tick(8000);
    expect(posts('/claim')).toHaveLength(1);
  });

  it('shows the deadline in the danger tone under 15 seconds', async () => {
    await open([{ ...replacement, deadline_in: 14 }]);
    expect(within(card(/Order a replacement/)).getByText('00:14').closest('.pill')?.className).toContain('tone-danger');
  });

  it('keeps a person without the permission out', async () => {
    setFixtureUser('admin');
    renderApp('/approvals');
    expect(await screen.findByText('Not available')).toBeTruthy();
    expect(spy.mock.calls.map(([r]) => r.url)).not.toContain('/api/approvals');
  });
});
