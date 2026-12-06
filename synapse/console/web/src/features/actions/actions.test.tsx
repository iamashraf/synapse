import { screen, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { setTransport } from '@/api';
import { setFixtureUser } from '@/api/fixtures/control';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderWithProviders } from '@/test/helpers';
import { CallActionsPanel } from './CallActionsPanel';
import { CallRefusalsPanel } from './CallRefusalsPanel';
import { callRefusalsEndpoint } from './queries';

const ID = 'a'.repeat(32);
const rows = [
  { at: '2026-11-22T10:01:21Z', action: 'freeze_card', outcome: 'done' },
  { at: '2026-11-22T10:02:40Z', action: 'order_card', outcome: 'refused' },
];
const answer = (body: unknown, status = 200) => { setTransport(() => Promise.resolve(new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } }))); };

beforeEach(() => { setTransport(fixtureTransport); setFixtureUser('supervisor'); });

describe('call actions panel', () => {
  it('lists each act with its label and outcome', async () => {
    answer({ call_id: ID, items: rows, truncated: false });
    renderWithProviders(<CallActionsPanel callId={ID} />);
    const table = await screen.findByRole('table', { name: 'Account actions' });
    expect(within(table).getByText('Card frozen')).toBeTruthy();
    expect(within(table).getByText('Replacement ordered')).toBeTruthy();
    const found = screen.getAllByTestId('call-actions-row');
    expect(found.map((r) => [r.dataset['action'], r.dataset['outcome']])).toEqual([['freeze_card', 'done'], ['order_card', 'refused']]);
    expect(within(table).getByText('Done')).toBeTruthy();
    expect(within(table).getByText('Refused')).toBeTruthy();
  });

  it('has loading, empty, error and forbidden states', async () => {
    answer({ call_id: ID, items: [], truncated: false });
    const first = renderWithProviders(<CallActionsPanel callId={ID} />);
    expect(screen.getByRole('status', { name: 'Loading actions' })).toBeTruthy();
    expect(await screen.findByTestId('call-actions-empty')).toBeTruthy();
    expect(screen.getByText('No account actions on this call')).toBeTruthy();
    first.unmount();
    answer({ error: { code: 'dependency_down', message: 'x' } }, 503);
    const second = renderWithProviders(<CallActionsPanel callId={'b'.repeat(32)} />);
    expect(await screen.findByTestId('call-actions-error', undefined, { timeout: 4000 })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Try again' })).toBeTruthy();
    second.unmount();
    answer({ error: { code: 'forbidden', message: 'x' } }, 403);
    renderWithProviders(<CallActionsPanel callId={'c'.repeat(32)} />);
    expect(await screen.findByText('Actions are visible to supervisors.')).toBeTruthy();
  });

  it('never renders a card or customer id', async () => {
    answer({ call_id: ID, items: [{ ...rows[0], card_id: 'CARD-0001-A', customer_id: 'C0001' }], truncated: false });
    renderWithProviders(<CallActionsPanel callId={ID} />);
    await screen.findByTestId('call-actions-row');
    expect(document.body.textContent).not.toMatch(/CARD-0001-A|C0001/);
  });
});

const LABELS = { chat_verify_start: 'Chat identity check', otp_verify: 'One-time code', dob_verify: 'Date of birth', verify: 'Keypad PIN', voice_verify: 'Voice match', handoff: 'Hand-off to a specialist', tool_refused: 'Tool refused by the AI worker', guard_lock: 'Flagged message, call locked' };

describe('call refusals panel', () => {
  it('lists a row per attempt with its label, never the raw key as the label', async () => {
    const items = Object.keys(LABELS).map((action, i) => ({ at: `2026-11-22T10:0${String(i)}:00Z`, action, outcome: 'refused' }));
    answer({ call_id: ID, items });
    renderWithProviders(<CallRefusalsPanel callId={ID} />);
    const table = await screen.findByRole('table', { name: 'Refused attempts' });
    for (const label of Object.values(LABELS)) expect(within(table).getByText(label)).toBeTruthy();
    expect(screen.getAllByTestId('call-refusals-row').map((r) => r.dataset['action'])).toEqual(Object.keys(LABELS));
    for (const h of ['Time', 'Attempt', 'Outcome']) expect(within(table).getByRole('columnheader', { name: h })).toBeTruthy();
    expect(within(table).getAllByText('Refused')).toHaveLength(8);
    expect(screen.getByText('Recorded by call-state. What the caller typed is never kept.')).toBeTruthy();
  });

  it('has loading, empty, error and forbidden states', async () => {
    answer({ call_id: ID, items: [] });
    const first = renderWithProviders(<CallRefusalsPanel callId={ID} />);
    expect(screen.getByRole('status', { name: 'Loading refused attempts' })).toBeTruthy();
    expect(await screen.findByTestId('call-refusals-empty')).toBeTruthy();
    expect(screen.getByText('No refused attempts on this call')).toBeTruthy();
    first.unmount();
    answer({ error: { code: 'dependency_down', message: 'x' } }, 503);
    const second = renderWithProviders(<CallRefusalsPanel callId={'b'.repeat(32)} />);
    expect(await screen.findByTestId('call-refusals-error', undefined, { timeout: 4000 })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Try again' })).toBeTruthy();
    second.unmount();
    answer({ error: { code: 'forbidden', message: 'x' } }, 403);
    renderWithProviders(<CallRefusalsPanel callId={'c'.repeat(32)} />);
    expect(await screen.findByText('Refused attempts are visible to supervisors.')).toBeTruthy();
  });

  it('polls a live call every 30 s and never an ended one', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let n = 0;
    setTransport(() => { n += 1; return Promise.resolve(new Response(JSON.stringify({ call_id: ID, items: [] }), { status: 200, headers: { 'content-type': 'application/json' } })); });
    try {
      const ended = renderWithProviders(<CallRefusalsPanel callId={ID} live={false} />);
      await screen.findByTestId('call-refusals-empty');
      await vi.advanceTimersByTimeAsync(95000);
      expect(n).toBe(1);
      ended.unmount();
      n = 0;
      renderWithProviders(<CallRefusalsPanel callId={'b'.repeat(32)} live />);
      await screen.findByTestId('call-refusals-empty');
      await vi.advanceTimersByTimeAsync(95000);
      expect(n).toBeGreaterThanOrEqual(3);
    } finally { vi.useRealTimers(); }
  });

  it('keeps two identical rows and shows Unknown for a missing time, with no duplicate keys', async () => {
    const warn = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    const same = { at: null, action: 'otp_verify', outcome: 'refused' };
    answer({ call_id: ID, items: [same, same, { at: '2026-11-22T10:00:00Z', action: 'verify', outcome: 'refused' }, { at: '2026-11-22T10:00:00Z', action: 'verify', outcome: 'refused' }] });
    renderWithProviders(<CallRefusalsPanel callId={ID} />);
    expect(await screen.findAllByTestId('call-refusals-row')).toHaveLength(4);
    expect(screen.getAllByText('Unknown')).toHaveLength(2);
    expect(warn.mock.calls.some((c) => String(c[0]).includes('same key'))).toBe(false);
    warn.mockRestore();
  });

  it('rejects an unknown action instead of rendering it', () => {
    expect(() => callRefusalsEndpoint.parse({ call_id: ID, items: [{ at: null, action: 'drop_table', outcome: 'refused' }] })).toThrow();
  });
});
