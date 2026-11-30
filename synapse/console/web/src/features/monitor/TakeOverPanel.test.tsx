import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { ApiError, request } from '@/api';
import type * as Api from '@/api';
import { renderWithProviders } from '@/test/helpers';
import { messages } from './messages';
import { TakeOverPanel } from './TakeOverPanel';

vi.mock('@/api', async (orig) => ({ ...(await orig<typeof Api>()), request: vi.fn() }));
const req = vi.mocked(request);
const m = messages.takeOver;
const confirmButton = () => within(screen.getByRole('dialog')).getByRole('button', { name: new RegExp(`^${m.confirm}`) });
const refused = (status: number, code: string) => new ApiError('http', 'server words', status, code, 'r1');

async function openDialog(ended = false) {
  renderWithProviders(<TakeOverPanel callId="c1" ended={ended} />);
  await userEvent.click(screen.getByRole('button', { name: new RegExp(`^${m.button}`) }));
  return screen.findByRole('dialog');
}

describe('TakeOverPanel', () => {
  it('asks first, in plain words, and sends nothing until confirmed', async () => {
    req.mockReset();
    await openDialog();
    expect(screen.getByText(m.consequence)).toBeTruthy();
    expect(req).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    await waitFor(() => { expect(screen.queryByRole('dialog')).toBeNull(); });
    expect(req).not.toHaveBeenCalled();
  });
  it('takes the call and opens the desk call screen', async () => {
    req.mockReset(); req.mockResolvedValue({ kind: 'voice' });
    window.history.replaceState(null, '', '/wall/c1');
    await openDialog();
    await userEvent.click(confirmButton());
    await waitFor(() => { expect(window.location.pathname).toBe('/desk/call/c1'); });
    expect(req).toHaveBeenCalledWith(expect.objectContaining({ method: 'POST', path: '/api/calls/{id}/take-over' }), expect.objectContaining({ params: { id: 'c1' } }));
  });
  it.each([
    ['take_over_refused', 409], ['take_over_claimed', 409], ['take_over_busy', 409], ['take_over_rate_limited', 429], ['dependency_down', 503],
  ] as const)('a %s refusal shows its own fixed line and keeps the dialog open', async (code, status) => {
    req.mockReset(); req.mockRejectedValue(refused(status, code));
    window.history.replaceState(null, '', '/wall/c1');
    await openDialog();
    await userEvent.click(confirmButton());
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain(m.errors[code].title);
    expect(alert.textContent).not.toContain('server words');
    expect(screen.getByRole('dialog')).toBeTruthy();
    expect(window.location.pathname).toBe('/wall/c1');
  });
  it('an unknown failure says the generic line', async () => {
    req.mockReset(); req.mockRejectedValue(new Error('boom'));
    await openDialog();
    await userEvent.click(confirmButton());
    expect((await screen.findByRole('alert')).textContent).toContain(m.errors.generic.title);
  });
  it('an ended call cannot be taken over and says why', async () => {
    req.mockReset();
    renderWithProviders(<TakeOverPanel callId="c1" ended />);
    await userEvent.click(screen.getByRole('button', { name: new RegExp(`^${m.button}`) }));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(screen.getByText(m.ended)).toBeTruthy();
    expect(req).not.toHaveBeenCalled();
  });
});
