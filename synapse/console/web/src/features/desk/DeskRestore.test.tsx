import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { setTransport } from '@/api';
import type { Transport } from '@/api';
import { setFixtureUser } from '@/api/fixtures/control';
import { resetFixtureDesk, setFixtureDeskDelay } from '@/api/fixtures/desk';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderApp } from '@/test/helpers';
import { deskTestIds } from './testIds';

const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
const MINE = '/api/agent/escalations/mine';

function serve(override: (path: string) => Response | undefined): void {
  const transport: Transport = (request) => {
    const path = new URL(request.url, 'http://x.invalid').pathname;
    return Promise.resolve(override(path)).then((own) => own ?? fixtureTransport(request));
  };
  setTransport(transport);
}

const open = (over: Record<string, unknown>) => ({
  eid: 'a1b2c3d4e5f6', call_id: 'k1c7', state: 'live', kind: 'chat', room: 'call-k1c7', identity: 'agent-human-ava', token: null, ws_url: null,
  history: [{ seq: 1, role: 'caller', text: 'My card was taken.', ts: '2026-11-13T14:00:02Z' }], history_dropped: 0, ...over,
});

beforeEach(() => {
  setFixtureUser('agent');
  setFixtureDeskDelay(0);
  resetFixtureDesk();
});
afterEach(() => { window.localStorage.clear(); window.sessionStorage.clear(); });

describe('desk restore after a reload', () => {
  it('brings back the accepted chat, still Ready, without the queue', async () => {
    const user = userEvent.setup();
    const first = renderApp('/desk');
    await screen.findByText('You are offline');
    await user.click(screen.getByRole('button', { name: 'Ready' }));
    const chat = (await screen.findAllByTestId(deskTestIds.offer)).find((o) => within(o).queryByText('Chat'));
    if (!chat) throw new Error('no chat offer');
    await user.click(within(chat).getByRole('button', { name: 'Accept' }));
    await screen.findByTestId(deskTestIds.active);
    first.unmount();
    window.history.replaceState(null, '', '/desk');
    renderApp('/desk');
    await screen.findByTestId(deskTestIds.active);
    expect(screen.getByRole('button', { name: 'Ready' }).getAttribute('aria-pressed')).toBe('true');
    expect(screen.getByRole('textbox', { name: 'Your reply to the caller' })).toBeTruthy();
    expect(screen.queryByText('Offers')).toBeNull();
  });

  it('shows the queue as before when nothing is open', async () => {
    renderApp('/desk');
    await screen.findByText('You are offline');
    expect(screen.queryByTestId(deskTestIds.active)).toBeNull();
  });

  it('restores a call in wrap-up on the wrap-up form', async () => {
    serve((path) => (path === MINE ? json(200, { open: open({ state: 'wrap_up' }), presence: 'wrap_up' }) : undefined));
    renderApp('/desk');
    await screen.findByRole('button', { name: 'Save wrap-up' });
    expect(screen.queryByTestId(deskTestIds.active)).toBeNull();
  });

  it('restores a transferred call on the wrap-up with the fixed line, never as an active call', async () => {
    serve((path) => (path === MINE ? json(200, { open: open({ state: 'wrap_up', transferred: true, transferred_to: 'Cards' }), presence: 'wrap_up' }) : undefined));
    renderApp('/desk');
    await screen.findByText('Transferred to Cards.');
    expect(screen.queryByTestId(deskTestIds.active)).toBeNull();
    expect(screen.queryByRole('combobox', { name: 'How did it end' })).toBeNull();
  });

  it('shows the wrap-up even if mine still calls a transferred call live, and names no queue when none is known', async () => {
    serve((path) => (path === MINE ? json(200, { open: open({ state: 'live', transferred: true, transferred_to: null }), presence: 'wrap_up' }) : undefined));
    renderApp('/desk');
    await screen.findByText('Transferred to another queue.');
    expect(screen.queryByTestId(deskTestIds.active)).toBeNull();
  });

  it('restores a voice call with its fresh token to join, and does not show the token', async () => {
    serve((path) => (path === MINE
      ? json(200, { open: open({ kind: 'voice', token: 'jwt-restored-secret', ws_url: 'ws://call.localhost:9980', history: [] }), presence: 'on_call' })
      : undefined));
    renderApp('/desk');
    await screen.findByRole('button', { name: 'Join audio' });
    const dom = new XMLSerializer().serializeToString(document);
    const stored = JSON.stringify(Object.entries(window.localStorage)) + JSON.stringify(Object.entries(window.sessionStorage));
    expect(dom).not.toContain('jwt-restored-secret');
    expect(stored).not.toContain('jwt-restored-secret');
  });

  it('with a different call in the address shows the open one and says so, never the other', async () => {
    serve((path) => (path === MINE ? json(200, { open: open({}), presence: 'on_call' }) : undefined));
    renderApp('/desk/call/zzzz');
    await screen.findByTestId(deskTestIds.active);
    expect((await screen.findByRole('alert')).textContent).toContain('You have a different call open.');
  });

  it('with the matching call in the address shows no notice', async () => {
    serve((path) => (path === MINE ? json(200, { open: open({}), presence: 'on_call' }) : undefined));
    renderApp('/desk/call/k1c7');
    await screen.findByTestId(deskTestIds.active);
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('with no open call and a call in the address shows the plain desk', async () => {
    renderApp('/desk/call/k1c7');
    await screen.findByText('You are offline');
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('says so, with a retry, when the restore call fails, instead of showing a plain offline desk', async () => {
    serve((path) => (path === MINE ? json(500, { error: { code: 'internal', message: 'x', ref: 'e-1' } }) : undefined));
    renderApp('/desk');
    expect(await screen.findByText('Your status and any open call could not be checked.')).toBeTruthy();
    expect(screen.queryByText('You are offline')).toBeNull();
  });

  it('restores Away from the server', async () => {
    serve((path) => (path === MINE ? json(200, { open: null, presence: 'not_ready' }) : undefined));
    renderApp('/desk');
    await screen.findByText('You are away');
  });
});
