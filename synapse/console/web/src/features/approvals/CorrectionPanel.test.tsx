import { QueryClientProvider } from '@tanstack/react-query';
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { setTransport, type TransportRequest } from '@/api';
import { fixtureCorrectionRows, resetFixtureApprovals, setFixtureCorrections } from '@/api/fixtures/approvals';
import { setFixtureUser } from '@/api/fixtures/control';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderWithProviders, testQueryClient } from '@/test/helpers';
import { correctionMessages as m } from './correctionMessages';
import { CorrectionPanel } from './CorrectionPanel';
import { approvalsTestIds } from './testIds';

const { replacement } = fixtureCorrectionRows;
const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
const refuse = (status: number, code: string) => json(status, { error: { code, message: 'server words', ref: 'e-1' } });

let sent: TransportRequest[] = [];
/** The fixture server, except where `override` answers a POST first. */
function serve(override?: (r: TransportRequest) => Response | undefined) {
  sent = [];
  setTransport((r) => { sent.push(r); return Promise.resolve(r.method === 'POST' ? override?.(r) : undefined).then((own) => own ?? fixtureTransport(r)); });
}
const posts = () => sent.filter((r) => r.method === 'POST').map((r) => JSON.parse(r.body ?? '{}') as Record<string, unknown>);

beforeEach(() => {
  setFixtureUser('supervisor');
  resetFixtureApprovals();
  setFixtureCorrections({ a210: replacement });
  serve();
});
afterEach(() => { resetFixtureApprovals(); });

const panel = () => screen.getByTestId(approvalsTestIds.correction);
const choices = () => within(panel()).getByRole('group', { name: m.pick });
const change = () => within(panel()).getByRole('button', { name: new RegExp(`^${m.change}`) });
const dialog = () => screen.getByRole('dialog');
async function openConfirm(user: ReturnType<typeof userEvent.setup>, card = /Credit card/) {
  renderWithProviders(<CorrectionPanel callId="a210" />);
  await user.click(await within(await screen.findByRole('group', { name: m.pick })).findByRole('radio', { name: card }));
  await user.click(change());
  return screen.findByRole('dialog');
}

describe('CorrectionPanel', () => {
  it('says there is nothing to correct when the call has no captured card', async () => {
    setFixtureCorrections({});
    renderWithProviders(<CorrectionPanel callId="a210" />);
    expect((await screen.findByTestId(approvalsTestIds.correctionNone)).textContent).toBe(m.none);
  });

  it('a call that ended (404) has nothing left to correct, not an error', async () => {
    setTransport(() => Promise.resolve(refuse(404, 'not_found')));
    renderWithProviders(<CorrectionPanel callId="a210" />);
    expect(await screen.findByTestId(approvalsTestIds.correctionNone)).toBeTruthy();
  });

  it('shows the action in plain words, the captured card by kind, status and handle, and the other cards as a labelled choice', async () => {
    renderWithProviders(<CorrectionPanel callId="a210" />);
    expect(await within(await screen.findByTestId(approvalsTestIds.correction)).findByText(m.actions.order_replacement_card)).toBeTruthy();
    expect(panel().textContent).toMatch(new RegExp(`${m.captured}:\\s+Debit card · active\\s+card-1`));
    expect(within(choices()).getAllByRole('radio').map((r) => r.closest('label')?.textContent.trim())).toEqual(['Credit card · active card-2', 'Debit card · frozen card-3']);
    expect(panel().textContent).not.toMatch(/\d{4}/); // handles only, never card digits
    expect(change().getAttribute('aria-disabled')).toBe('true');
    expect(within(panel()).getByText(m.pickFirst)).toBeTruthy();
  });

  it('asks first, says the caller hears the new card and must say yes again, then sends the card the person saw', async () => {
    const user = userEvent.setup();
    await openConfirm(user);
    expect(within(dialog()).getByText(m.consequence('debit card (card-1)', 'credit card (card-2)'))).toBeTruthy();
    expect(posts()).toEqual([]);
    await user.click(within(dialog()).getByRole('button', { name: new RegExp(`^${m.confirm}`) }));
    expect((await within(panel()).findByRole('status')).textContent).toContain(m.done);
    expect(posts()).toEqual([{ field: 'card', value: 'card-2', current: 'card-1' }]);
    await waitFor(() => { expect(panel().textContent).toMatch(new RegExp(`${m.captured}:\\s+Credit card · active\\s+card-2`)); }); // refetched
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('a failed poll keeps the card on screen and says it may be out of date', async () => {
    const client = testQueryClient();
    render(<QueryClientProvider client={client}><CorrectionPanel callId="a210" /></QueryClientProvider>);
    await screen.findByRole('group', { name: m.pick });
    setTransport(() => Promise.resolve(refuse(503, 'dependency_down')));
    await act(() => client.refetchQueries());
    expect(await within(panel()).findByText(m.stale.title)).toBeTruthy();
    expect(within(panel()).getByRole('group', { name: m.pick })).toBeTruthy();
  });

  it('Cancel sends nothing', async () => {
    const user = userEvent.setup();
    await openConfirm(user);
    await user.click(within(dialog()).getByRole('button', { name: 'Cancel' }));
    await waitFor(() => { expect(screen.queryByRole('dialog')).toBeNull(); });
    expect(posts()).toEqual([]);
  });

  it('confirms what was shown: a card that changed meanwhile is refused (409), said in plain words, and the view refreshed', async () => {
    const user = userEvent.setup();
    await openConfirm(user);
    setFixtureCorrections({ a210: { ...replacement, current: { card: 'card-2', kind: 'credit', status: 'active' }, options: [{ card: 'card-1', kind: 'debit', status: 'active' }] } });
    await user.click(within(dialog()).getByRole('button', { name: new RegExp(`^${m.confirm}`) }));
    expect((await within(panel()).findByRole('status')).textContent).toContain(m.changed);
    expect(posts()).toEqual([{ field: 'card', value: 'card-2', current: 'card-1' }]); // the card the person saw, not the newer poll
    await waitFor(() => { expect(panel().textContent).toMatch(new RegExp(`${m.captured}:\\s+Credit card · active\\s+card-2`)); });
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(panel().textContent).not.toContain('server words');
  });

  it('a card that is not allowed (400) gets the same friendly line', async () => {
    serve(() => refuse(400, 'bad_request'));
    const user = userEvent.setup();
    await openConfirm(user);
    await user.click(within(dialog()).getByRole('button', { name: new RegExp(`^${m.confirm}`) }));
    expect((await within(panel()).findByRole('status')).textContent).toContain(m.changed);
  });

  it('any other failure keeps the dialog open with its own fixed line', async () => {
    serve(() => refuse(503, 'dependency_down'));
    const user = userEvent.setup();
    await openConfirm(user);
    await user.click(within(dialog()).getByRole('button', { name: new RegExp(`^${m.confirm}`) }));
    const alert = await within(dialog()).findByRole('alert');
    expect(alert.textContent).toContain(m.failed.title);
    expect(alert.textContent).not.toContain('server words');
  });

  it('is reachable from the keyboard: arrows pick a card, Enter opens the confirm', async () => {
    const user = userEvent.setup();
    renderWithProviders(<CorrectionPanel callId="a210" />);
    const first = await within(await screen.findByRole('group', { name: m.pick })).findByRole('radio', { name: /Credit card/ });
    first.focus();
    await user.keyboard(' ');
    await user.keyboard('{ArrowDown}');
    expect(within(choices()).getByRole<HTMLInputElement>('radio', { name: /frozen/ }).checked).toBe(true);
    change().focus();
    await user.keyboard('{Enter}');
    expect(within(await screen.findByRole('dialog')).getByText(m.consequence('debit card (card-1)', 'debit card (card-3)'))).toBeTruthy();
  });
});
