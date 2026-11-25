import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it } from 'vitest';
import { setTransport } from '@/api';
import type { Transport } from '@/api';
import { setFixtureUser } from '@/api/fixtures/control';
import { resetFixtureDesk, setFixtureDeskDelay, setFixtureTransferFailure } from '@/api/fixtures/desk';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderApp } from '@/test/helpers';
import { deskTestIds } from './testIds';

beforeEach(() => {
  setFixtureUser('agent');
  setFixtureDeskDelay(0);
  resetFixtureDesk();
  setTransport(fixtureTransport);
});

async function takeChat() {
  const user = userEvent.setup();
  const view = renderApp('/desk');
  await screen.findByText('You are offline');
  await user.click(screen.getByRole('button', { name: 'Ready' }));
  const chat = (await screen.findAllByTestId(deskTestIds.offer)).find((o) => within(o).queryByText('Chat'));
  if (!chat) throw new Error('no chat offer');
  await user.click(within(chat).getByRole('button', { name: 'Accept' }));
  await screen.findByTestId(deskTestIds.active);
  await waitFor(() => { expect(screen.getByRole('button', { name: 'Transfer' }).getAttribute('aria-disabled')).toBeNull(); });
  return { user, view };
}
async function transferTo(user: ReturnType<typeof userEvent.setup>, name: string) {
  await user.click(screen.getByRole('button', { name: 'Transfer' }));
  await user.click(await screen.findByRole('radio', { name: new RegExp(`^${name}`) }));
  await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Transfer' }));
}

describe('transfer on the desk', () => {
  it('moves to wrap-up with the fixed line, and Save sends transferred', async () => {
    const sent: unknown[] = [];
    const transport: Transport = (request) => {
      if (request.url.endsWith('/api/agent/wrapup')) sent.push(JSON.parse(String(request.body)));
      return fixtureTransport(request);
    };
    setTransport(transport);
    const { user } = await takeChat();
    await transferTo(user, 'Cards');
    await screen.findByText('Transferred to Cards.');
    expect(screen.queryByTestId(deskTestIds.active)).toBeNull();
    expect(screen.queryByRole('combobox', { name: 'How did it end' })).toBeNull();
    await user.click(screen.getByRole('button', { name: 'Save wrap-up' }));
    await waitFor(() => { expect(sent).toEqual([{ disposition: 'transferred' }]); });
  });

  it('keeps the call screen and shows the banner when the transfer fails', async () => {
    setFixtureTransferFailure('target_unavailable');
    const { user } = await takeChat();
    await transferTo(user, 'Cards');
    expect((await within(screen.getByRole('dialog')).findByRole('alert')).textContent).toContain('The call was not transferred.');
    expect(screen.getByTestId(deskTestIds.active)).toBeTruthy();
    expect(screen.queryByText('Transferred to Cards.')).toBeNull();
  });

  it('after a reload shows the transferred call as wrap-up, never as active', async () => {
    const { user, view } = await takeChat();
    await transferTo(user, 'Cards');
    await screen.findByText('Transferred to Cards.');
    view.unmount();
    renderApp('/desk');
    await screen.findByText('Transferred to Cards.');
    expect(screen.queryByTestId(deskTestIds.active)).toBeNull();
  });

  it('the normal wrap-up offers three outcomes and no Transferred', async () => {
    const { user } = await takeChat();
    await user.click(screen.getByRole('button', { name: 'End call' }));
    const select = await screen.findByRole('combobox', { name: 'How did it end' });
    expect(within(select).getAllByRole('option').map((o) => o.textContent)).toEqual(['Resolved', 'Callback needed', 'No answer']);
  });
});
