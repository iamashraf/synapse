import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError, request } from '@/api';
import type * as Api from '@/api';
import { renderWithProviders } from '@/test/helpers';
import { HandBackDialog } from './HandBackDialog';
import { messages } from './messages';

vi.mock('@/api', async (orig) => ({ ...(await orig<typeof Api>()), request: vi.fn() }));
const req = vi.mocked(request);
const m = messages.handBack;
const refused = (status: number, code: string) => new ApiError('http', 'server words', status, code, 'r1');

function show() {
  const onHandedBack = vi.fn();
  const onClose = vi.fn();
  renderWithProviders(<HandBackDialog open eid="e1" onClose={onClose} onHandedBack={onHandedBack} />);
  const dialog = screen.getByRole('dialog');
  const group = (name: string) => within(dialog).getByRole('radiogroup', { name });
  const list = (name: string) => within(dialog).getByRole('group', { name });
  const send = () => within(dialog).getByRole('button', { name: new RegExp(`^${m.confirm}`) });
  return { dialog, group, list, send, onHandedBack, onClose };
}

async function fill(user: ReturnType<typeof userEvent.setup>, v: ReturnType<typeof show>) {
  await user.click(within(v.group(m.disposition)).getByRole('radio', { name: 'Resolved' }));
  await user.click(within(v.group(m.identity)).getByRole('radio', { name: 'No' }));
}

beforeEach(() => { req.mockReset(); });

describe('HandBackDialog', () => {
  it('says the choices are fixed and go to the assistant as they are, with no text box', () => {
    const v = show();
    expect(within(v.dialog).getByText(m.lead)).toBeTruthy();
    expect(within(v.dialog).queryByRole('textbox')).toBeNull();
  });

  it('labels every group and holds the send until the outcome and the identity check are given', async () => {
    const user = userEvent.setup();
    const v = show();
    for (const name of [m.disposition, m.mood, m.identity]) expect(v.group(name)).toBeTruthy();
    expect(within(v.list(m.done)).getAllByRole('checkbox')).toHaveLength(7);
    expect(within(v.list(m.todo)).getAllByRole('checkbox')).toHaveLength(7);
    expect(within(v.group(m.mood)).getByRole('radio', { name: 'Calm' }).getAttribute('aria-checked')).toBe('true'); // calm by default
    expect(v.send().getAttribute('aria-disabled')).toBe('true');
    expect(within(v.dialog).getByText(m.pickDisposition)).toBeTruthy();
    await user.click(v.send());
    expect(req).not.toHaveBeenCalled();
    await user.click(within(v.group(m.disposition)).getByRole('radio', { name: 'Resolved' }));
    expect(within(v.dialog).getByText(m.pickIdentity)).toBeTruthy();
    await user.click(within(v.group(m.identity)).getByRole('radio', { name: 'Yes' }));
    expect(v.send().getAttribute('aria-disabled')).toBeNull();
  });

  it('keeps a topic in one list only: ticking it in the other list moves it', async () => {
    const user = userEvent.setup();
    const v = show();
    const inDone = within(v.list(m.done)).getByRole('checkbox', { name: 'Balance' });
    const inTodo = within(v.list(m.todo)).getByRole('checkbox', { name: 'Balance' });
    await user.click(inDone);
    expect((inDone as HTMLInputElement).checked).toBe(true);
    await user.click(inTodo);
    expect((inTodo as HTMLInputElement).checked).toBe(true);
    expect((inDone as HTMLInputElement).checked).toBe(false);
  });

  it('sends the closed summary and hands the presence on', async () => {
    req.mockResolvedValue({ eid: 'e1', state: 'returned', presence: 'offline', disposition: 'resolved' });
    const user = userEvent.setup();
    const v = show();
    await fill(user, v);
    await user.click(within(v.list(m.done)).getByRole('checkbox', { name: 'Freeze a card' }));
    await user.click(within(v.list(m.todo)).getByRole('checkbox', { name: 'Replacement card' }));
    await user.click(within(v.group(m.mood)).getByRole('radio', { name: 'Upset' }));
    await user.click(v.send());
    await waitFor(() => { expect(v.onHandedBack).toHaveBeenCalledWith('offline'); });
    expect(req).toHaveBeenCalledWith(expect.objectContaining({ method: 'POST', path: '/api/agent/escalations/{eid}/end' }), {
      params: { eid: 'e1' }, body: { disposition: 'resolved', done: ['card_freeze'], todo: ['card_replacement'], mood: 'upset', identity_checked: false },
    });
  });

  it('can be filled from the keyboard alone', async () => {
    req.mockResolvedValue({ eid: 'e1', state: 'returned', presence: 'ready', disposition: 'no_answer' });
    const user = userEvent.setup();
    const v = show();
    within(v.group(m.disposition)).getByRole('radio', { name: 'Resolved' }).focus();
    await user.keyboard('{ArrowRight}{ArrowRight}'); // arrows move and check within the group
    expect(within(v.group(m.disposition)).getByRole('radio', { name: 'No answer' }).getAttribute('aria-checked')).toBe('true');
    within(v.list(m.done)).getByRole('checkbox', { name: 'Complaint' }).focus();
    await user.keyboard(' ');
    within(v.group(m.identity)).getByRole('radio', { name: 'Yes' }).focus();
    await user.keyboard(' ');
    v.send().focus();
    await user.keyboard('{Enter}');
    await waitFor(() => { expect(v.onHandedBack).toHaveBeenCalledWith('ready'); });
    expect(req.mock.calls[0]?.[1]).toMatchObject({ body: { disposition: 'no_answer', done: ['complaint'], identity_checked: true } });
  });

  it.each([
    [409, 'conflict', messages.call.endFailed.title],
    [422, 'invalid_request', m.invalid.title],
    [503, 'dependency_down', m.failed.title],
  ] as const)('a %s refusal shows its own fixed line and keeps the dialog open', async (status, code, title) => {
    req.mockRejectedValue(refused(status, code));
    const user = userEvent.setup();
    const v = show();
    await fill(user, v);
    await user.click(v.send());
    const alert = await within(v.dialog).findByRole('alert');
    expect(alert.textContent).toContain(title);
    expect(alert.textContent).not.toContain('server words');
    expect(v.onHandedBack).not.toHaveBeenCalled();
  });

  it('leaves the call when a refused retry follows a hand-back that did go through', async () => {
    req.mockImplementation((endpoint) => (endpoint.path.endsWith('/end') ? Promise.reject(refused(409, 'conflict')) : Promise.resolve({ open: null, presence: 'ready', reason: null })));
    const user = userEvent.setup();
    const v = show();
    await fill(user, v);
    await user.click(v.send());
    await waitFor(() => { expect(v.onHandedBack).toHaveBeenCalledWith('ready'); });
  });

  it('Keep the call closes without sending', async () => {
    const user = userEvent.setup();
    const v = show();
    await user.click(within(v.dialog).getByRole('button', { name: m.keep }));
    expect(v.onClose).toHaveBeenCalled();
    expect(req).not.toHaveBeenCalled();
  });
});
