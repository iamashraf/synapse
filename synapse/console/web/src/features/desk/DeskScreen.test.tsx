import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { setTransport } from '@/api';
import { setFixtureUser } from '@/api/fixtures/control';
import { resetFixtureDesk, setFixtureDeskDelay } from '@/api/fixtures/desk';
import { fixtureTransport } from '@/api/fixtures/transport';
import type { Transport } from '@/api';
import { renderApp } from '@/test/helpers';
import { deskTestIds } from './testIds';

const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
const refuse = (status: number, code: string) => json(status, { error: { code, message: 'x', ref: 'e-1' } });

/** The fixture server, except where `override` answers first. */
function serve(override: (path: string) => Response | undefined): void {
  const transport: Transport = (request) => {
    const path = new URL(request.url, 'http://x.invalid').pathname;
    return Promise.resolve(override(path)).then((own) => own ?? fixtureTransport(request));
  };
  setTransport(transport);
}

beforeEach(() => {
  setFixtureUser('agent');
  setFixtureDeskDelay(0);
  resetFixtureDesk();
});
afterEach(() => {
  window.localStorage.clear();
  window.sessionStorage.clear();
});

async function goReady() {
  const user = userEvent.setup();
  renderApp('/desk');
  await screen.findByText('You are offline');
  await user.click(screen.getByRole('button', { name: 'Ready' }));
  return user;
}

describe('desk presence and offers', () => {
  it('starts offline with a plain empty state, then shows offers after Ready and announces one', async () => {
    await goReady();
    const offers = await screen.findAllByTestId(deskTestIds.offer);
    expect(offers).toHaveLength(2);
    expect(screen.getByRole('button', { name: 'Ready' }).getAttribute('aria-pressed')).toBe('true');
    expect(screen.getByTestId(deskTestIds.announce).textContent).toMatch(/^New (voice call|chat) offer/);
    expect(screen.getByTestId(deskTestIds.announce).getAttribute('aria-live')).toBe('polite');
  });

  it('shows the away state with the way back', async () => {
    const user = await goReady();
    await screen.findAllByTestId(deskTestIds.offer);
    await user.click(screen.getByRole('button', { name: 'Away' }));
    await user.selectOptions(screen.getByRole('combobox', { name: 'Reason' }), 'meal');
    await user.click(screen.getByRole('button', { name: 'Go away' }));
    await screen.findByText('You are away');
    expect(screen.getByTestId(deskTestIds.awayReason).textContent).toBe('Away: Meal');
  });

  it('sends the chosen reason with Away', async () => {
    let sent: unknown;
    const transport: Transport = (request) => {
      if (request.url.includes('/api/agent/presence')) sent = JSON.parse(String(request.body));
      return fixtureTransport(request);
    };
    setTransport(transport);
    const user = await goReady();
    await user.click(screen.getByRole('button', { name: 'Away' }));
    await user.selectOptions(screen.getByRole('combobox', { name: 'Reason' }), 'training');
    await user.click(screen.getByRole('button', { name: 'Go away' }));
    await screen.findByText('You are away');
    expect(sent).toEqual({ state: 'not_ready', reason: 'training' });
  });

  it.each([
    [422, 'move_not_allowed', 'That status change is not allowed right now.'],
    [403, 'forbidden', 'Your role cannot use the desk.'],
    [429, 'rate_limited', 'Too many changes. Wait a moment and try again.'],
    [503, 'dependency_down', 'The status service is not reachable. Try again in a moment.'],
  ])('maps a %i to its own message', async (status, code, text) => {
    serve((path) => (path === '/api/agent/presence' ? refuse(status, code) : undefined));
    const user = userEvent.setup();
    renderApp('/desk');
    await screen.findByText('You are offline');
    await user.click(screen.getByRole('button', { name: 'Ready' }));
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain(text);
    expect(alert.textContent).not.toContain('tell your supervisor');
  });

  it('says you cannot change status during a call (fixture refuses while a call is held)', async () => {
    const user = await goReady();
    const offers = await screen.findAllByTestId(deskTestIds.offer);
    const first = offers[0];
    if (!first) throw new Error('no offer');
    await user.click(within(first).getByRole('button', { name: 'Accept' }));
    await screen.findByTestId(deskTestIds.active);
    await user.click(screen.getByRole('button', { name: 'Offline' }));
    expect((await screen.findByRole('alert')).textContent).toContain('You cannot change your status during a call.');
  });

  it('tells an agent to tell a supervisor only after repeated failures', async () => {
    serve((path) => (path === '/api/agent/presence' ? refuse(503, 'dependency_down') : undefined));
    const user = userEvent.setup();
    renderApp('/desk');
    await screen.findByText('You are offline');
    await user.click(screen.getByRole('button', { name: 'Ready' }));
    expect((await screen.findByRole('alert')).textContent).not.toContain('tell your supervisor');
    await user.click(screen.getByRole('button', { name: 'Ready' }));
    await waitFor(() => { expect(screen.getByRole('alert').textContent).toContain('tell your supervisor'); });
  });

  it('declines an offer and it leaves the list', async () => {
    const user = await goReady();
    const first = (await screen.findAllByTestId(deskTestIds.offer))[0];
    if (!first) throw new Error('no offer');
    await user.click(within(first).getByRole('button', { name: 'Decline' }));
    await waitFor(() => { expect(screen.getAllByTestId(deskTestIds.offer)).toHaveLength(1); });
  });

  it('shows the empty state when nobody waits', async () => {
    serve((path) => (path === '/api/agent/escalations/offers' ? json(200, { offers: [] }) : undefined));
    await goReady();
    await screen.findByText('No one is waiting for you');
  });

  it('says plainly when presence cannot be changed', async () => {
    serve((path) => (path === '/api/agent/presence' ? refuse(503, 'dependency_down') : undefined));
    const user = userEvent.setup();
    renderApp('/desk');
    await screen.findByText('You are offline');
    await user.click(screen.getByRole('button', { name: 'Ready' }));
    expect((await screen.findByRole('alert')).textContent).toContain('The status service is not reachable.');
    expect(screen.getByRole('button', { name: 'Offline' }).getAttribute('aria-pressed')).toBe('true');
  });
});

describe('desk follows the server presence', () => {
  afterEach(() => { vi.useRealTimers(); });
  const beat = (presence: unknown, reason: unknown = null) => json(200, { ok: true, presence, reason });

  it('shows Not ready and the notice when a heartbeat reply says the offer was missed', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let said: unknown = { presence: 'ready', reason: null };
    serve((path) => (path === '/api/agent/heartbeat' ? beat((said as { presence: string }).presence, (said as { reason: string | null }).reason) : undefined));
    await goReady();
    expect(screen.getByRole('button', { name: 'Ready' }).getAttribute('aria-pressed')).toBe('true');
    said = { presence: 'not_ready', reason: 'missed_offer' };
    await vi.advanceTimersByTimeAsync(15_000);
    expect(await screen.findByText('You are Not ready')).toBeTruthy();
    expect(screen.getByText('You missed an offer. Set Ready to take calls again.')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Ready' }).getAttribute('aria-pressed')).toBe('false');
  });

  it('says the connection dropped for connection_lost', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let on = false;
    serve((path) => (path === '/api/agent/heartbeat' ? (on ? beat('not_ready', 'connection_lost') : beat('ready')) : undefined));
    await goReady();
    on = true;
    await vi.advanceTimersByTimeAsync(15_000);
    expect(await screen.findByText('Your connection dropped. Set Ready to take calls again.')).toBeTruthy();
  });

  it('ignores a reply with an unknown state', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let on = false;
    serve((path) => (path === '/api/agent/heartbeat' ? (on ? beat('weird', 'missed_offer') : beat('ready')) : undefined));
    await goReady();
    on = true;
    await vi.advanceTimersByTimeAsync(15_000);
    expect(screen.getByRole('button', { name: 'Ready' }).getAttribute('aria-pressed')).toBe('true');
    expect(screen.queryByText('You are Not ready')).toBeNull();
  });

  it('does not let a reply to a beat sent before the click on Ready undo the click', async () => {
    let release: (r: Response) => void = () => undefined;
    let first = true;
    serve((path) => {
      if (path !== '/api/agent/heartbeat') return undefined;
      if (!first) return beat('ready');
      first = false;
      return new Promise<Response>((done) => { release = done; }) as unknown as Response;
    });
    await goReady();
    await screen.findAllByTestId(deskTestIds.offer);
    release(beat('not_ready', 'missed_offer'));
    await new Promise((done) => setTimeout(done, 50));
    expect(screen.getByRole('button', { name: 'Ready' }).getAttribute('aria-pressed')).toBe('true');
    expect(screen.queryByText('You are Not ready')).toBeNull();
  });
});

describe('desk load states', () => {
  it('shows an error with retry when offers fail', async () => {
    serve((path) => (path === '/api/agent/escalations/offers' ? refuse(500, 'internal') : undefined));
    await goReady();
    await screen.findByText('Offers could not be loaded.');
    expect(screen.getByRole('button', { name: /try again|retry/i })).toBeTruthy();
  });
  it('shows forbidden when the server refuses the desk', async () => {
    serve((path) => (path === '/api/agent/escalations/offers' ? refuse(403, 'forbidden') : undefined));
    await goReady();
    await screen.findByText(/needs the desk permission/);
  });
  it('shows not available when the desk is not wired on the server', async () => {
    serve((path) => (path === '/api/agent/escalations/offers' ? refuse(503, 'not_configured') : undefined));
    await goReady();
    await screen.findByText('The agent desk is not available');
  });
  it('keeps the desk closed to a role without desk.handle', async () => {
    setFixtureUser('supervisor');
    renderApp('/desk');
    await waitFor(() => { expect(screen.queryByRole('button', { name: 'Ready' })).toBeNull(); });
    expect(screen.queryByText(/status did not change/)).toBeNull();
    await waitFor(() => { expect(document.body.textContent).toMatch(/not available|not part of your role/i); });
  });
});

describe('desk accept, reply and wrap-up', () => {
  async function acceptChat() {
    const user = await goReady();
    const offers = await screen.findAllByTestId(deskTestIds.offer);
    const chat = offers.find((o) => within(o).queryByText('Chat'));
    if (!chat) throw new Error('no chat offer');
    await user.click(within(chat).getByRole('button', { name: 'Accept' }));
    await screen.findByTestId(deskTestIds.active);
    return user;
  }

  it('opens the call with the transcript and sends a reply, clearing the box', async () => {
    const user = await acceptChat();
    expect(screen.getByRole('log')).toBeTruthy();
    const box = screen.getByRole('textbox', { name: 'Your reply to the caller' });
    await user.type(box, 'I can help with that.');
    await user.click(screen.getByRole('button', { name: 'Send' }));
    await screen.findByText('Sent.');
    expect((box as HTMLTextAreaElement).value).toBe('');
  });

  it('keeps the text in the box and says so when the reply fails', async () => {
    serve((path) => (path.endsWith('/say') ? refuse(409, 'conflict') : undefined));
    const user = await acceptChat();
    const box = screen.getByRole('textbox', { name: 'Your reply to the caller' });
    await user.type(box, 'hello');
    await user.click(screen.getByRole('button', { name: 'Send' }));
    expect((await screen.findByRole('alert')).textContent).toContain('This chat is no longer yours.');
    expect((box as HTMLTextAreaElement).value).toBe('hello');
  });

  it('never writes the transcript or the reply into browser storage', async () => {
    const user = await acceptChat();
    await user.type(screen.getByRole('textbox', { name: 'Your reply to the caller' }), 'secret words here');
    await user.click(screen.getByRole('button', { name: 'Send' }));
    await screen.findByText('Sent.');
    const stored = JSON.stringify(Object.entries(window.localStorage)) + JSON.stringify(Object.entries(window.sessionStorage));
    expect(stored).not.toContain('secret words');
    expect(stored).not.toContain('recognise');
  });

  it('saves the wrap-up and returns to Ready with the offers', async () => {
    const user = await acceptChat();
    await user.click(screen.getByRole('button', { name: 'Go to wrap-up' }));
    await user.selectOptions(screen.getByRole('combobox', { name: 'How did it end' }), 'callback_needed');
    await user.click(screen.getByRole('button', { name: 'Save wrap-up' }));
    await screen.findByText('Offers');
    expect(screen.getByRole('button', { name: 'Ready' }).getAttribute('aria-pressed')).toBe('true');
  });

  it('ends the call from the desk, lands in wrap-up, and saves', async () => {
    const user = await acceptChat();
    await user.click(screen.getByRole('button', { name: 'End call' }));
    await screen.findByRole('button', { name: 'Save wrap-up' });
    await user.click(screen.getByRole('button', { name: 'Save wrap-up' }));
    await screen.findByText('Offers');
  });

  it('stays on the call and says so when ending is refused', async () => {
    serve((path) => (path.endsWith('/end') ? refuse(409, 'conflict') : undefined));
    const user = await acceptChat();
    await user.click(screen.getByRole('button', { name: 'End call' }));
    expect((await screen.findByRole('alert')).textContent).toContain('The call was not ended.');
    expect(screen.getByTestId(deskTestIds.active)).toBeTruthy();
  });

  it('treats a 409 wrap-up as "not yet", not a failure, and can go back', async () => {
    serve((path) => (path === '/api/agent/wrapup' ? refuse(409, 'not_in_wrap_up') : undefined));
    const user = await acceptChat();
    await user.click(screen.getByRole('button', { name: 'Go to wrap-up' }));
    await user.click(screen.getByRole('button', { name: 'Save wrap-up' }));
    expect((await screen.findByRole('alert')).textContent).toContain('The call has not ended yet.');
    await user.click(screen.getByRole('button', { name: 'Back to the call' }));
    await screen.findByTestId(deskTestIds.active);
  });

  it('tells the agent who lost the race', async () => {
    serve((path) => (path.endsWith('/accept') ? refuse(403, 'not_offered_to_you') : undefined));
    const user = await goReady();
    const first = (await screen.findAllByTestId(deskTestIds.offer))[0];
    if (!first) throw new Error('no offer');
    await user.click(within(first).getByRole('button', { name: 'Accept' }));
    expect((await screen.findByRole('alert')).textContent).toContain('Someone else took it.');
  });
});
