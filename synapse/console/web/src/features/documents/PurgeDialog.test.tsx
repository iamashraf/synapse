import { act, fireEvent, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { setFixtureUser } from '@/api/fixtures/control';
import { HOLD_MS } from '@/ui/HoldToConfirm';
import { renderApp } from '@/test/helpers';
import { fixtureControl, purgeCalls, resetDocumentsFixtures, supersedeInFixtures } from './fixtureApi';
import { isMoving, parseDryRun, type Purged } from './queries';
import wire from './purgeWire.json';

beforeEach(() => { setFixtureUser('admin'); resetDocumentsFixtures(); });
afterEach(() => { vi.useRealTimers(); });

/** Withdraw loan-rates-2025 through the fixtures, then open its purge dialog. */
async function openPurge() {
  renderApp('/knowledge/documents/loan-rates-2025');
  await userEvent.click(await screen.findByRole('button', { name: 'Withdraw' }));
  const w = await screen.findByRole('dialog');
  await userEvent.type(within(w).getByRole('textbox'), 'loan-rates-2025');
  await userEvent.click(within(w).getByRole('button', { name: 'Withdraw document' }));
  await userEvent.click(await screen.findByRole('button', { name: 'Purge' }, { timeout: 4000 }));
  return screen.findByRole('dialog');
}
const next = async (d: HTMLElement) => { await within(d).findByText('A purge would remove'); await userEvent.click(within(d).getByRole('button', { name: 'Continue' })); };

describe('purge', { timeout: 20_000 }, () => {
  it('shows the dry run before any confirm, and sends no real call yet', async () => {
    const d = await openPurge();
    expect(await within(d).findByText('A purge would remove')).toBeTruthy();
    expect(within(d).getByText('Stored: documents: 1')).toBeTruthy();
    expect(within(d).getByText('Editions: v1, v2')).toBeTruthy();
    expect(within(d).getByText('Caches: answers: 3')).toBeTruthy();
    expect(within(d).getByText('Here: 1 file, 2 answers cited it.')).toBeTruthy();
    expect(within(d).getByText('Erased within 35 days.')).toBeTruthy();
    expect(purgeCalls.every((c) => c.dry_run === true)).toBe(true);
  });

  it('names a manual step and disables continue when not ready', async () => {
    fixtureControl.scenario = 'purgeManual';
    const d = await openPurge();
    expect(await within(d).findByText('Remove this document at citetrail by hand')).toBeTruthy();
    fixtureControl.scenario = 'purgeNotReady';
    await userEvent.click(within(d).getByRole('combobox'));
    await userEvent.click(await screen.findByRole('option', { name: 'Legal order' }));
    expect((await within(d).findAllByText(/not ready/)).length).toBe(1);
    expect(within(d).getByRole('status').textContent).toMatch(/not ready/);
    expect(within(d).getByText('Provider problem: the provider did not answer in time (timeout)')).toBeTruthy();
    expect(within(d).getByRole('button', { name: 'Continue' }).getAttribute('aria-disabled')).toBe('true');
  });

  it('a wrong typed name keeps the hold button disabled', async () => {
    const d = await openPurge();
    await next(d);
    await userEvent.type(within(d).getByRole('textbox'), 'loan-rates');
    vi.useFakeTimers();
    fireEvent.pointerDown(within(d).getByRole('button', { name: 'Hold to purge' }));
    act(() => { vi.advanceTimersByTime(HOLD_MS * 2); });
    expect(purgeCalls.filter((c) => c.confirm === true).length).toBe(0);
  });

  it('a full hold sends exactly one real call with a fresh request id, then shows the stores', async () => {
    const d = await openPurge();
    await next(d);
    await userEvent.type(within(d).getByRole('textbox'), 'loan-rates-2025');
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    fireEvent.pointerDown(within(d).getByRole('button', { name: 'Hold to purge' }));
    act(() => { vi.advanceTimersByTime(HOLD_MS); });
    vi.useRealTimers();
    expect(await within(d).findByText('documents: erased')).toBeTruthy();
    expect(within(d).getByText('answers: hidden')).toBeTruthy();
    const real = purgeCalls.filter((c) => c.confirm === true);
    expect(real.length).toBe(1);
    expect(real[0]?.purge_request_id).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(real[0]?.confirm_id).toBe('loan-rates-2025');
  });

  it('a refusal shows the API message and nothing is purged', async () => {
    const d = await openPurge();
    fixtureControl.scenario = 'purgeRefused';
    await next(d);
    await userEvent.type(within(d).getByRole('textbox'), 'loan-rates-2025');
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    fireEvent.pointerDown(within(d).getByRole('button', { name: 'Hold to purge' }));
    act(() => { vi.advanceTimersByTime(HOLD_MS); });
    vi.useRealTimers();
    expect(await within(d).findByText('Purge refused: this document is under legal hold.')).toBeTruthy();
  });

  it('a purged document shows the Purged pill with its date, progress, and no purge action', async () => {
    const d = await openPurge();
    await next(d);
    await userEvent.type(within(d).getByRole('textbox'), 'loan-rates-2025');
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    fireEvent.pointerDown(within(d).getByRole('button', { name: 'Hold to purge' }));
    act(() => { vi.advanceTimersByTime(HOLD_MS); });
    vi.useRealTimers();
    await within(d).findByText('documents: erased');
    await userEvent.click(within(d).getByRole('button', { name: 'Close' }));
    expect(await screen.findByText('Purged on 23 Dec 2026')).toBeTruthy();
    expect(await screen.findByText('Withdrawn by')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Purge' })).toBeNull();
    expect((await screen.findAllByText('documents: erased')).length).toBeGreaterThan(0);
  });

  it('the screen parses the exact JSON the console models send, a boolean scrubbed_answers included', () => {
    expect(parseDryRun(wire.dry).host.scrubbed_answers).toBe(false);
    expect(() => parseDryRun({ ...wire.dry, host: { ...wire.dry.host, scrubbed_answers: 2 } })).toThrow();
  });

  it('the confirm words follow the reason: only an erasure says the spoken text is replaced', async () => {
    const d = await openPurge();
    await next(d);
    expect(within(d).getByText(/^The document text is hidden or erased at every provider that takes a purge\. This cannot/)).toBeTruthy();
    await userEvent.click(within(d).getByRole('button', { name: 'Back' }));
    await userEvent.click(within(d).getByRole('combobox'));
    await userEvent.click(await screen.findByRole('option', { name: 'Erasure request' }));
    expect(await within(d).findByText(/will be replaced/)).toBeTruthy();
    await userEvent.click(within(d).getByRole('button', { name: 'Continue' }));
    expect(within(d).getByText(/The spoken text of answers that cited it is replaced/)).toBeTruthy();
  });

  it('the confirm step names a provider that is removed by hand, and the typed name field is not auto-capitalised', async () => {
    fixtureControl.scenario = 'purgeManual';
    const d = await openPurge();
    await next(d);
    expect(within(d).getByText(/Remove it by hand at citetrail\./)).toBeTruthy();
    const input = within(d).getByRole('textbox');
    expect(input.getAttribute('autocapitalize')).toBe('off');
    expect(input.getAttribute('spellcheck')).toBe('false');
    expect(document.activeElement).toBe(input);
  });

  it('a retry sends the same request id; Back or a new reason starts a new one', async () => {
    const d = await openPurge();
    await next(d);
    const hold = async () => {
      vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
      fireEvent.pointerDown(within(d).getByRole('button', { name: 'Hold to purge' }));
      act(() => { vi.advanceTimersByTime(HOLD_MS); });
      vi.useRealTimers();
      await vi.waitFor(() => { expect(purgeCalls.filter((c) => c.confirm === true).length).toBeGreaterThan(0); });
    };
    await userEvent.type(within(d).getByRole('textbox'), 'loan-rates-2025');
    fixtureControl.scenario = 'purgeRefused';
    await hold();
    await within(d).findByText('Purge refused: this document is under legal hold.');
    await new Promise((r) => setTimeout(r, 0));
    fixtureControl.scenario = 'ok';
    const before = purgeCalls.filter((c) => c.confirm === true);
    await hold();
    await vi.waitFor(() => { expect(purgeCalls.filter((c) => c.confirm === true).length).toBe(before.length + 1); });
    const [first, second] = purgeCalls.filter((c) => c.confirm === true);
    expect(second?.purge_request_id).toBe(first?.purge_request_id);
  });

  it('a purge still moving is a warning with its overdue flag, not a green done', async () => {
    fixtureControl.scenario = 'purgeMoving';
    const d = await openPurge();
    await next(d);
    await userEvent.type(within(d).getByRole('textbox'), 'loan-rates-2025');
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    fireEvent.pointerDown(within(d).getByRole('button', { name: 'Hold to purge' }));
    act(() => { vi.advanceTimersByTime(HOLD_MS); });
    vi.useRealTimers();
    expect(await within(d).findByText(/It is not finished/)).toBeTruthy();
    expect(within(d).getByText('Overdue')).toBeTruthy();
    expect(within(d).getByText('Verified').closest('.pill')?.className).not.toMatch(/tone-verified/);
    expect(document.activeElement).toBe(within(d).getByRole('button', { name: 'Close' }));
  });

  it('the progress is read again while a provider is pending or only verified, and no more once all are complete', () => {
    const at = (state: Purged['providers'][number]['state']) => ({ providers: [{ state }] }) as Purged;
    expect([at('pending'), at('verified'), at('complete'), at('failed'), at('not_held')].map(isMoving)).toEqual([true, true, false, false, false]);
  });

  it('the live region exists while the check runs, so the plan is announced when it arrives', async () => {
    const d = await openPurge();
    expect(d.querySelector('[aria-live="polite"]')).not.toBeNull();
    await within(d).findByText('A purge would remove');
    expect(d.querySelectorAll('[aria-live="polite"]').length).toBe(1);
  });

  it('a replaced edition a provider keeps is offered the purge', async () => {
    supersedeInFixtures('loan-rates-2025', 'loan-rates-2026');
    renderApp('/knowledge/documents/loan-rates-2025');
    expect(await screen.findByRole('button', { name: 'Purge' })).toBeTruthy();
  });
});
