import { act, screen, waitFor, within } from '@testing-library/react';
import { useState } from 'react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { setTransport } from '@/api';
import type { Transport } from '@/api';
import { setFixtureUser } from '@/api/fixtures/control';
import { fixtureAccept, resetFixtureDesk, setFixtureDeskDelay, setFixtureTransferFailure } from '@/api/fixtures/desk';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderWithProviders } from '@/test/helpers';
import { TransferDialog } from './TransferDialog';

const EID = 'b2c3d4e5f6a1';
const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });

beforeEach(() => {
  setFixtureUser('agent');
  setFixtureDeskDelay(0);
  resetFixtureDesk();
  fixtureAccept(EID);
  setTransport(fixtureTransport);
});

function show(over: { onClose?: () => void; onTransferred?: (name: string | null) => void } = {}) {
  const onClose = over.onClose ?? vi.fn();
  const onTransferred = over.onTransferred ?? vi.fn();
  let set: (open: boolean) => void = () => undefined;
  function Host() {
    const [open, setOpen] = useState(true);
    set = (next) => { act(() => { setOpen(next); }); };
    return <TransferDialog open={open} eid={EID} onClose={onClose} onTransferred={onTransferred} />;
  }
  renderWithProviders(<Host />);
  return { onClose, onTransferred, set: (open: boolean) => { set(open); } };
}
const movedButLost: Transport = async (request) => {
  const answer = await fixtureTransport(request);
  return request.method === 'POST' && request.url.endsWith('/transfer')
    ? json(503, { error: { code: 'outcome_unknown', message: 'x', ref: 'e-1' } })
    : answer;
};
const held = () => {
  let release: () => void = () => undefined;
  const transport: Transport = (request) => (request.method === 'POST' && request.url.endsWith('/transfer')
    ? new Promise<Response>((resolve) => { release = () => { void fixtureTransport(request).then(resolve); }; }) : fixtureTransport(request));
  return { transport, release: () => { release(); } };
};
/** A banner that only flashed would pass a findBy: wait, then look again. */
const stays = async (role: 'alert', text: string) => {
  await new Promise((resolve) => setTimeout(resolve, 1000));
  await waitFor(() => { expect(screen.getByRole(role).textContent).toContain(text); });
};
const queue = (name: string) => screen.findByRole('radio', { name: new RegExp(`^${name}`) });

describe('TransferDialog', () => {
  it('says what happens and lists the queues with a plain reason on the ones that cannot take the call', async () => {
    show();
    expect(screen.getByRole('dialog', { name: 'Transfer to another queue', hidden: true })).toBeTruthy();
    expect(screen.getByText(/The customer waits in the new queue. You move to wrap-up./)).toBeTruthy();
    expect(screen.getByText(/goes to the back of that queue/)).toBeTruthy();
    expect(screen.getByText(/will not be offered the call again/)).toBeTruthy();
    expect(await screen.findByRole('group', { name: 'Queue' })).toBeTruthy();
    expect((await queue('Cards')).getAttribute('aria-disabled')).toBeNull();
    const closed = await queue('Billing');
    expect(closed.getAttribute('aria-disabled')).toBe('true');
    expect(screen.getByText('Closed now')).toBeTruthy();
    expect(closed.getAttribute('aria-describedby')).toBe(screen.getByText('Closed now').id);
    expect((await queue('Fraud')).getAttribute('aria-disabled')).toBe('true');
    expect(screen.getByText('Nobody ready')).toBeTruthy();
  });

  it('keeps a queue that cannot take the call focusable, so its reason is reachable, and not selectable', async () => {
    const user = userEvent.setup();
    show();
    const closed = (await queue('Billing')) as HTMLInputElement;
    expect(closed.disabled).toBe(false);
    act(() => { closed.focus(); });
    expect(document.activeElement).toBe(closed);
    await user.click(closed);
    expect(closed.checked).toBe(false);
  });

  it('puts focus on the first queue when it opens', async () => {
    show();
    await queue('General');
    await waitFor(() => { expect(document.activeElement).toBe(screen.getByRole('radio', { name: /^General/ })); });
  });

  it('keeps Transfer blocked with its reason until a queue is picked, and does not pick an unavailable one', async () => {
    const user = userEvent.setup();
    show();
    await queue('Cards');
    const confirm = screen.getByRole('button', { name: 'Transfer' });
    expect(confirm.getAttribute('aria-disabled')).toBe('true');
    expect(screen.getByText('Pick a queue first.')).toBeTruthy();
    await user.click(await queue('Billing'));
    expect((await queue('Billing') as HTMLInputElement).checked).toBe(false);
    expect(screen.getByRole('button', { name: 'Transfer' }).getAttribute('aria-disabled')).toBe('true');
  });

  it('posts the picked qid, once, and hands the name to the desk', async () => {
    let posts = 0; let sent: unknown;
    const transport: Transport = (request) => {
      if (request.method === 'POST' && request.url.endsWith('/transfer')) { posts += 1; sent = JSON.parse(String(request.body)); }
      return fixtureTransport(request);
    };
    setTransport(transport);
    const user = userEvent.setup();
    const { onTransferred } = show();
    await user.click(await queue('Cards'));
    const confirm = screen.getByRole('button', { name: 'Transfer' });
    await user.dblClick(confirm);
    await waitFor(() => { expect(onTransferred).toHaveBeenCalledWith('Cards'); });
    expect(posts).toBe(1);
    expect(sent).toEqual({ qid: 'cards' });
  });

  it('shows Transferring while the request runs', async () => {
    let release: () => void = () => undefined;
    const transport: Transport = (request) => (request.method === 'POST' && request.url.endsWith('/transfer')
      ? new Promise<Response>((resolve) => { release = () => { void fixtureTransport(request).then(resolve); }; }) : fixtureTransport(request));
    setTransport(transport);
    const user = userEvent.setup();
    const { onTransferred } = show();
    await user.click(await queue('Cards'));
    await user.click(screen.getByRole('button', { name: 'Transfer' }));
    expect((await screen.findByRole('button', { name: 'Transferring' })).getAttribute('aria-busy')).toBe('true');
    release();
    await waitFor(() => { expect(onTransferred).toHaveBeenCalledWith('Cards'); });
  });

  it('closes on Escape and on Keep the call', async () => {
    const user = userEvent.setup();
    const { onClose } = show();
    await queue('Cards');
    await user.keyboard('{Escape}');
    expect(onClose).toHaveBeenCalledTimes(1);
    await user.click(screen.getByRole('button', { name: 'Keep the call' }));
    expect(onClose).toHaveBeenCalledTimes(2);
  });

  it.each([
    ['conflict', 'This call cannot be transferred right now.'],
    ['bad_target', 'That queue cannot take a transfer.'],
    ['target_unavailable', 'That queue cannot take the call right now.'],
    ['transfer_limit', 'This call cannot be transferred again.'],
    ['down', 'You still have the customer.'],
  ] as const)('a %s refusal keeps the call and says so', async (failure, body) => {
    setFixtureTransferFailure(failure);
    const user = userEvent.setup();
    const { onTransferred } = show();
    await user.click(await queue('Cards'));
    await user.click(screen.getByRole('button', { name: 'Transfer' }));
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('The call was not transferred.');
    expect(alert.textContent).toContain(body);
    expect(onTransferred).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: 'Transfer' }).getAttribute('aria-busy')).not.toBe('true');
    await stays('alert', body);
    expect(screen.getByRole('alert').textContent).toContain('The call was not transferred.');
  });

  it('a refusal banner goes when the dialog is closed and opened again, not before', async () => {
    setFixtureTransferFailure('conflict');
    const user = userEvent.setup();
    const { set } = show();
    await user.click(await queue('Cards'));
    await user.click(screen.getByRole('button', { name: 'Transfer' }));
    await screen.findByRole('alert');
    set(false);
    set(true);
    await queue('Cards');
    await waitFor(() => { expect(screen.queryByRole('alert')).toBeNull(); });
  });

  it('blocks Transfer for a minute with its reason after a rate limit', async () => {
    setFixtureTransferFailure('rate_limited');
    const user = userEvent.setup();
    show();
    await user.click(await queue('Cards'));
    await user.click(screen.getByRole('button', { name: 'Transfer' }));
    expect((await screen.findByRole('alert')).textContent).toContain('Too many transfers.');
    await stays('alert', 'Too many transfers.');
    const confirm = screen.getByRole('button', { name: 'Transfer' });
    expect(confirm.getAttribute('aria-disabled')).toBe('true');
    expect(screen.getByText('Wait a minute, then try again.')).toBeTruthy();
  });

  it('offers Try again when the result is not known, and a retry can finish the transfer', async () => {
    setFixtureTransferFailure('unknown');
    const user = userEvent.setup();
    const { onTransferred } = show();
    await user.click(await queue('Cards'));
    await user.click(screen.getByRole('button', { name: 'Transfer' }));
    expect((await screen.findByRole('alert')).textContent).toContain('The result is not known.');
    await stays('alert', 'The result is not known.');
    setFixtureTransferFailure(undefined);
    await user.click(screen.getByRole('button', { name: 'Try again' }));
    await waitFor(() => { expect(onTransferred).toHaveBeenCalledWith('Cards'); });
  });

  it('says there is no other queue when the list is empty', async () => {
    setTransport((request) => (request.url.endsWith('/transfer-targets') ? Promise.resolve(json(200, { queues: [] })) : fixtureTransport(request)));
    show();
    expect(await screen.findByText('There is no other queue to transfer to.')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Transfer' }).getAttribute('aria-disabled')).toBe('true');
  });

  it('shows a retry when the queues cannot be loaded', async () => {
    let fail = true;
    setTransport((request) => (fail && request.url.endsWith('/transfer-targets') ? Promise.resolve(json(503, { error: { code: 'dependency_down', message: 'x', ref: 'e-1' } })) : fixtureTransport(request)));
    const user = userEvent.setup();
    show();
    expect(await screen.findByText('The queues could not be loaded.')).toBeTruthy();
    fail = false;
    await user.click(screen.getByRole('button', { name: 'Try again' }));
    await queue('Cards');
    expect(within(screen.getByRole('group', { name: 'Queue' })).getAllByRole('radio').length).toBeGreaterThan(1);
  });

  it('cannot be closed while the request runs, says so, and still finishes the transfer', async () => {
    const slow = held();
    setTransport(slow.transport);
    const user = userEvent.setup();
    const { onClose, onTransferred } = show();
    await user.click(await queue('Cards'));
    await user.click(screen.getByRole('button', { name: 'Transfer' }));
    await screen.findByRole('button', { name: 'Transferring' });
    expect(screen.getByRole('status').textContent).toContain('Transferring');
    await user.keyboard('{Escape}');
    await user.click(screen.getByRole('button', { name: 'Keep the call' }));
    expect(onClose).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: 'Keep the call' }).getAttribute('aria-disabled')).toBe('true');
    slow.release();
    await waitFor(() => { expect(onTransferred).toHaveBeenCalledWith('Cards'); });
  });

  it('tells the desk the call moved even if the dialog was taken away while the request ran', async () => {
    const slow = held();
    setTransport(slow.transport);
    const user = userEvent.setup();
    const { onTransferred, set } = show();
    await user.click(await queue('Cards'));
    await user.click(screen.getByRole('button', { name: 'Transfer' }));
    await screen.findByRole('button', { name: 'Transferring' });
    set(false);
    slow.release();
    await waitFor(() => { expect(onTransferred).toHaveBeenCalledWith('Cards'); });
  });

  it('locks the queue once the result is not known, and Try again sends the same one', async () => {
    const posts: unknown[] = [];
    let lose = true;
    setTransport(async (request) => {
      if (request.method === 'POST' && request.url.endsWith('/transfer')) posts.push(JSON.parse(String(request.body)));
      return lose ? movedButLost(request) : fixtureTransport(request);
    });
    const user = userEvent.setup();
    const { onTransferred } = show();
    await user.click(await queue('Cards'));
    await user.click(screen.getByRole('button', { name: 'Transfer' }));
    await screen.findByRole('button', { name: 'Try again' });
    expect(screen.getByRole('radio', { name: /^General/ }).getAttribute('aria-disabled')).toBe('true');
    await user.click(screen.getByRole('radio', { name: /^General/ }));
    expect(screen.getByRole<HTMLInputElement>('radio', { name: /^Cards/ }).checked).toBe(true);
    lose = false;
    await user.click(screen.getByRole('button', { name: 'Try again' }));
    await waitFor(() => { expect(onTransferred).toHaveBeenCalledWith('Cards'); });
    expect(posts).toEqual([{ qid: 'cards' }, { qid: 'cards' }]);
  });

  it('after an unknown result, Keep the call asks the server where the call is and hands the move to the desk', async () => {
    setTransport(movedButLost);
    const user = userEvent.setup();
    const { onClose, onTransferred } = show();
    await user.click(await queue('Cards'));
    await user.click(screen.getByRole('button', { name: 'Transfer' }));
    await screen.findByRole('button', { name: 'Try again' });
    await user.click(screen.getByRole('button', { name: 'Keep the call' }));
    expect(onClose).toHaveBeenCalled();
    await waitFor(() => { expect(onTransferred).toHaveBeenCalledWith('Cards'); });
  });

  it('after an unknown result where the call did not move, the desk stays on the call and the choice is free again', async () => {
    setFixtureTransferFailure('unknown');
    const user = userEvent.setup();
    const { onTransferred, set } = show();
    await user.click(await queue('Cards'));
    await user.click(screen.getByRole('button', { name: 'Transfer' }));
    await screen.findByRole('button', { name: 'Try again' });
    await user.click(screen.getByRole('button', { name: 'Keep the call' }));
    await waitFor(() => { expect(screen.getByRole('radio', { name: /^General/ }).getAttribute('aria-disabled')).toBeNull(); });
    set(false); set(true);
    await queue('General');
    expect(onTransferred).not.toHaveBeenCalled();
  });

  it('keeps the minute-long block when the dialog is closed and opened again', async () => {
    setFixtureTransferFailure('rate_limited');
    const user = userEvent.setup();
    const { set } = show();
    await user.click(await queue('Cards'));
    await user.click(screen.getByRole('button', { name: 'Transfer' }));
    await screen.findByText('Too many transfers.');
    set(false); set(true);
    await queue('Cards');
    expect(screen.getByText('Wait a minute, then try again.')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Transfer' }).getAttribute('aria-disabled')).toBe('true');
  });

  it('says the call is not connected yet when the queues are refused with a conflict', async () => {
    setTransport((request) => (request.url.endsWith('/transfer-targets') ? Promise.resolve(json(409, { error: { code: 'conflict', message: 'x', ref: 'e-1' } })) : fixtureTransport(request)));
    show();
    expect(await screen.findByText('This call is not connected yet.')).toBeTruthy();
    expect(screen.queryByText('The queues could not be loaded.')).toBeNull();
  });

  it('marks an unavailable queue in neutral tone, never the lock or verified colours', async () => {
    show();
    const why = (await screen.findByText('Closed now')).closest('.pill');
    expect(why?.className).toContain('unverified');
    expect(document.querySelector('.tq-opt .pill.locked, .tq-opt .pill.verified')).toBeNull();
  });

  it('says the call has ended, not that it is not connected, when the call is over', async () => {
    setTransport((request) => (request.url.endsWith('/transfer-targets') ? Promise.resolve(json(409, { error: { code: 'conflict', message: 'x', ref: 'e-1' } })) : fixtureTransport(request)));
    renderWithProviders(<TransferDialog open ended eid={EID} onClose={() => undefined} onTransferred={() => undefined} />);
    expect(await screen.findByText('The call has ended.')).toBeTruthy();
    expect(screen.queryByText('This call is not connected yet.')).toBeNull();
  });
});
