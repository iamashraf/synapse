import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { ApiError, request } from '@/api';
import type * as Api from '@/api';
import { renderWithProviders } from '@/test/helpers';
import { EndCallControl, EndCallPanel } from './EndCallControl';
import { messages } from './messages';

vi.mock('@/api', async (orig) => ({ ...(await orig<typeof Api>()), request: vi.fn() }));
const req = vi.mocked(request);
const m = messages.endCall;
const confirmButton = () => within(screen.getByRole('dialog')).getByRole('button', { name: new RegExp(`^${m.button}`) });
const refused = (status: number, code: string) => new ApiError('http', 'server words', status, code, 'r1');

async function openDialog() {
  renderWithProviders(<EndCallControl callId="c1" ended={false} />);
  await userEvent.click(screen.getByRole('button', { name: /^End call/ }));
  return screen.findByRole('dialog');
}

describe('EndCallControl', () => {
  it('asks first, says it cannot be undone, and sends nothing until confirmed', async () => {
    req.mockReset();
    await openDialog();
    expect(screen.getByText(m.consequence)).toBeTruthy();
    expect(m.consequence).toMatch(/cannot be undone/);
    expect(req).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    await waitFor(() => { expect(screen.queryByRole('dialog')).toBeNull(); });
    expect(req).not.toHaveBeenCalled();
  });
  it('ends the call after the confirmation and closes the dialog', async () => {
    req.mockReset(); req.mockResolvedValue({ call_id: 'c1', state: 'ended' });
    await openDialog();
    await userEvent.click(confirmButton());
    await waitFor(() => { expect(screen.queryByRole('dialog')).toBeNull(); });
    expect(req).toHaveBeenCalledWith(expect.objectContaining({ method: 'POST', path: '/api/calls/{id}/end' }), expect.objectContaining({ params: { id: 'c1' } }));
  });
  it.each([['end_refused', 409], ['end_forbidden', 403], ['dependency_down', 503]] as const)('a %s refusal shows its own fixed line and keeps the dialog open', async (code, status) => {
    req.mockReset(); req.mockRejectedValue(refused(status, code));
    await openDialog();
    await userEvent.click(confirmButton());
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain(m.errors[code].title);
    expect(alert.textContent).not.toContain('server words');
    expect(screen.getByRole('dialog')).toBeTruthy();
  });
  it('an unknown failure says the generic line', async () => {
    req.mockReset(); req.mockRejectedValue(new Error('boom'));
    await openDialog();
    await userEvent.click(confirmButton());
    expect((await screen.findByRole('alert')).textContent).toContain(m.errors.generic.title);
  });
  it('offers nothing for a call that has ended, and the panel says why', () => {
    req.mockReset();
    renderWithProviders(<EndCallPanel callId="c1" ended />);
    expect(screen.queryByRole('button', { name: /^End call/ })).toBeNull();
    expect(screen.getByText(m.ended)).toBeTruthy();
    expect(req).not.toHaveBeenCalled();
  });
});
