import { act, fireEvent, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { setFixtureUser } from '@/api/fixtures/control';
import { HOLD_MS } from '@/ui/HoldToConfirm';
import { renderApp } from '@/test/helpers';
import { fixtureControl, purgeCalls, resetDocumentsFixtures } from './fixtureApi';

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
    expect(within(d).getByText('Here: 1 files, 2 answers (2 text-scrubbed).')).toBeTruthy();
    expect(purgeCalls.every((c) => c.dry_run === true)).toBe(true);
  });

  it('names a manual step and disables continue when not ready', async () => {
    fixtureControl.scenario = 'purgeManual';
    const d = await openPurge();
    expect(await within(d).findByText('Remove this document at citetrail by hand')).toBeTruthy();
    fixtureControl.scenario = 'purgeNotReady';
    await userEvent.click(within(d).getByRole('combobox'));
    await userEvent.click(await screen.findByRole('option', { name: 'Legal order' }));
    expect(await within(d).findByText(/not ready/)).toBeTruthy();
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
    expect(screen.queryByRole('button', { name: 'Purge' })).toBeNull();
    expect((await screen.findAllByText('documents: erased')).length).toBeGreaterThan(0);
  });
});
