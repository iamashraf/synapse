import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { setTransport } from '@/api';
import { getCsrfToken } from '@/api/client';
import { setFixtureUser } from '@/api/fixtures/control';
import { resetFixtureDesk, setFixtureDeskDelay } from '@/api/fixtures/desk';
import { fixtureTransport } from '@/api/fixtures/transport';
import type { Transport, TransportRequest } from '@/api';
import { renderApp } from '@/test/helpers';
import { deskTestIds } from './testIds';
import { pickOption } from '@/test/pick';

const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
const MINE = '/api/agent/escalations/mine';
const refuse = (status: number, code: string) => json(status, { error: { code, message: 'x', ref: 'e-1' } });

function serve(override: (path: string) => Response | Promise<Response> | undefined): void {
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
    await pickOption(user, screen.getByRole('combobox', { name: 'Reason' }), 'meal');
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
    await pickOption(user, screen.getByRole('combobox', { name: 'Reason' }), 'training');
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
    expect(screen.queryByTestId(deskTestIds.awayReason)).toBeNull();
  });

  it('shows the reason another tab chose, not the picker default', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let on = false;
    serve((path) => (path === '/api/agent/heartbeat' ? (on ? beat('not_ready', 'meal') : beat('ready')) : undefined));
    await goReady();
    on = true;
    await vi.advanceTimersByTimeAsync(15_000);
    await waitFor(() => { expect(screen.getByTestId(deskTestIds.awayReason).textContent).toBe('Away: Meal'); });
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

  it('says too many tabs while a beat is rate limited, and clears it once a beat gets through', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let limited = false;
    serve((path) => (path === '/api/agent/heartbeat' ? (limited ? refuse(429, 'rate_limited') : beat('ready')) : undefined));
    await goReady();
    limited = true;
    await vi.advanceTimersByTimeAsync(15_000);
    const banner = (await screen.findByText('Too many console tabs are open for this sign-in.')).closest('.alert');
    expect(banner?.getAttribute('role')).toBe('status');
    expect(banner?.textContent).toContain('Close the tabs you do not need to keep your status up to date.');
    expect(screen.getByRole('button', { name: 'Ready' }).getAttribute('aria-pressed')).toBe('true');
    limited = false;
    await vi.advanceTimersByTimeAsync(15_000);
    await waitFor(() => { expect(screen.queryByText('Too many console tabs are open for this sign-in.')).toBeNull(); });
  });

  it('ignores a reply with an unknown state', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    serve((path) => (path === MINE ? json(200, { open: null, presence: 'not_ready', reason: 'meal' }) : path === '/api/agent/heartbeat' ? beat('weird', 'missed_offer') : undefined));
    renderApp('/desk');
    await screen.findByText('You are away');
    await vi.advanceTimersByTimeAsync(15_000);
    expect(screen.getByText('You are away')).toBeTruthy();
    expect(screen.queryByText('You are Not ready')).toBeNull();
  });

  it('shows Offline for a restored state it does not know', async () => {
    serve((path) => (path === MINE ? json(200, { open: null, presence: 'weird', reason: null }) : undefined));
    renderApp('/desk');
    await screen.findByText('You are offline');
  });

  it('shows an error with a retry when the restore fails, and applies the server state after it', async () => {
    let fail = true;
    serve((path) => (path === MINE ? (fail ? refuse(503, 'dependency_down') : json(200, { open: null, presence: 'not_ready', reason: 'training' })) : undefined));
    renderApp('/desk');
    await screen.findByText('Your status and any open call could not be checked.');
    expect(screen.queryByRole('button', { name: 'Ready' })).toBeNull();
    fail = false;
    await userEvent.click(screen.getByRole('button', { name: /try again|retry/i }));
    await waitFor(() => { expect(screen.getByTestId(deskTestIds.awayReason).textContent).toBe('Away: Training'); });
  });

  it('restores the away reason from the server', async () => {
    serve((path) => (path === MINE ? json(200, { open: null, presence: 'not_ready', reason: 'training' }) : undefined));
    renderApp('/desk');
    await waitFor(() => { expect(screen.getByTestId(deskTestIds.awayReason).textContent).toBe('Away: Training'); });
  });

  describe('latches', () => {
    let n = 0;
    let presenceGate: Promise<void> = Promise.resolve();
    const beats = new Map<number, Promise<Response> | Response>();
    const gates = () => {
      let open: () => void = () => undefined;
      presenceGate = new Promise<void>((done) => { open = done; });
      return open;
    };
    function run(mine: Response | Promise<Response> = json(200, { open: null, presence: 'offline', reason: null })) {
      n = 0;
      beats.clear();
      presenceGate = Promise.resolve();
      serve((path) => {
        if (path === MINE) return mine;
        if (path === '/api/agent/heartbeat') { n += 1; return beats.get(n) ?? beat('offline'); }
        if (path === '/api/agent/presence') return presenceGate.then(() => json(200, { state: 'ready' }));
        return undefined;
      });
    }
    const held = () => { let release: (r: Response) => void = () => undefined; const p = new Promise<Response>((done) => { release = done; }); return { p, release }; };
    const pressed = () => screen.getByRole('button', { name: 'Ready' }).getAttribute('aria-pressed');

    it('a late reply to a beat sent before the click cannot undo Ready', async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      const two = held();
      run();
      beats.set(2, two.p);
      const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
      renderApp('/desk');
      await screen.findByText('You are offline');
      await vi.advanceTimersByTimeAsync(15_000);
      await user.click(screen.getByRole('button', { name: 'Ready' }));
      await waitFor(() => { expect(pressed()).toBe('true'); });
      two.release(beat('offline'));
      await vi.advanceTimersByTimeAsync(100);
      expect(pressed()).toBe('true');
    });

    it('a reply that arrives while the status change is in flight is not applied, and not later either', async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      run();
      beats.set(2, beat('not_ready', 'missed_offer'));
      const open = gates();
      const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
      renderApp('/desk');
      await screen.findByText('You are offline');
      await user.click(screen.getByRole('button', { name: 'Ready' }));
      await vi.advanceTimersByTimeAsync(15_000);
      expect(screen.queryByText('You are Not ready')).toBeNull();
      open();
      await waitFor(() => { expect(pressed()).toBe('true'); });
      await vi.advanceTimersByTimeAsync(100);
      expect(screen.queryByText('You are Not ready')).toBeNull();
      expect(pressed()).toBe('true');
    });

    it('a reply to a beat sent during the change, arriving after the ack, cannot undo it', async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      const two = held();
      run();
      beats.set(2, two.p);
      const open = gates();
      const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
      renderApp('/desk');
      await screen.findByText('You are offline');
      await user.click(screen.getByRole('button', { name: 'Ready' }));
      await vi.advanceTimersByTimeAsync(15_000);
      open();
      await waitFor(() => { expect(pressed()).toBe('true'); });
      two.release(beat('offline'));
      await vi.advanceTimersByTimeAsync(100);
      expect(pressed()).toBe('true');
    });

    it('a beat that answers before the restore is not heard', async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      const restore = held();
      run(restore.p);
      beats.set(1, beat('not_ready', 'missed_offer'));
      renderApp('/desk');
      await vi.advanceTimersByTimeAsync(200);
      expect(screen.queryByText('You are Not ready')).toBeNull();
      restore.release(json(200, { open: null, presence: 'ready', reason: null }));
      await waitFor(() => { expect(pressed()).toBe('true'); });
      expect(screen.queryByText('You are Not ready')).toBeNull();
    });
  });
});

describe('desk heartbeat after sign-in', () => {
  it('sends the CSRF token on the very first beat (the session sets it before any screen effect runs)', async () => {
    const beats: TransportRequest[] = [];
    setTransport((request) => {
      if (request.url === '/api/agent/heartbeat') beats.push(request);
      return fixtureTransport(request);
    });
    renderApp('/desk');
    await waitFor(() => { expect(beats.length).toBeGreaterThan(0); });
    expect(beats[0]?.headers['X-CSRF-Token']).toBeTruthy();
    expect(beats[0]?.headers['X-CSRF-Token']).toBe(getCsrfToken());
  });
});

describe('desk closing the page', () => {
  function watchLeaving() {
    const sent: TransportRequest[] = [];
    const transport: Transport = (request) => {
      if (request.url === '/api/agent/leaving') sent.push(request);
      return fixtureTransport(request);
    };
    setTransport(transport);
    return sent;
  }

  it('tells the server once on pagehide, with keepalive and the CSRF header', async () => {
    const sent = watchLeaving();
    await goReady();
    await screen.findAllByTestId(deskTestIds.offer);
    window.dispatchEvent(new Event('pagehide'));
    await waitFor(() => { expect(sent).toHaveLength(1); });
    expect(sent[0]?.method).toBe('POST');
    expect(sent[0]?.keepalive).toBe(true);
    expect(sent[0]?.headers['X-CSRF-Token']).toBe(getCsrfToken());
    expect(getCsrfToken()).toBeTruthy();
  });

  it('tells the server from a console page other than the desk, once a beat says the agent is on', async () => {
    const sent: TransportRequest[] = [];
    let beats = 0;
    setTransport((request) => {
      if (request.url === '/api/agent/leaving') sent.push(request);
      if (request.url === '/api/agent/heartbeat') { beats += 1; return Promise.resolve(json(200, { ok: true, presence: 'on_call', reason: null })); }
      return fixtureTransport(request);
    });
    renderApp('/nowhere');
    await waitFor(() => { expect(beats).toBeGreaterThan(0); });
    await new Promise((done) => setTimeout(done, 20));
    window.dispatchEvent(new Event('pagehide'));
    await waitFor(() => { expect(sent).toHaveLength(1); });
    expect(screen.queryByText('You are offline')).toBeNull();
  });

  it('sends nothing while offline', async () => {
    const sent = watchLeaving();
    renderApp('/desk');
    await screen.findByText('You are offline');
    window.dispatchEvent(new Event('pagehide'));
    await new Promise((done) => setTimeout(done, 50));
    expect(sent).toHaveLength(0);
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
    setFixtureUser('admin');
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

  it('says Sent only once the caller\'s transcript shows the reply, and warns at wrap-up when it never does', async () => {
    serve((path) => (path.endsWith('/say') ? json(200, { ok: true }) : undefined));
    const user = await acceptChat();
    const box = screen.getByRole('textbox', { name: 'Your reply to the caller' });
    await user.type(box, 'One moment please.');
    await user.click(screen.getByRole('button', { name: 'Send' }));
    await waitFor(() => { expect((box as HTMLTextAreaElement).value).toBe(''); });
    expect(await screen.findByText('On its way to the caller.')).toBeTruthy();
    expect(screen.queryByText('Sent.')).toBeNull();
    await user.click(screen.getByRole('button', { name: 'Hand back to AI' }));
    await screen.findByRole('button', { name: 'Save wrap-up' });
    const banner = (await screen.findByText('Your last reply did not reach the caller.')).closest('.alert');
    expect(banner?.getAttribute('role')).toBe('alert');
    expect(banner?.textContent).toContain('One moment please.');
    await user.click(screen.getByRole('button', { name: 'Save wrap-up' }));
    await screen.findByText('Offers');
    expect(screen.queryByText('Your last reply did not reach the caller.')).toBeNull();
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
    await pickOption(user, screen.getByRole('combobox', { name: 'How did it end' }), 'callback_needed');
    await user.click(screen.getByRole('button', { name: 'Save wrap-up' }));
    await screen.findByText('Offers');
    expect(screen.getByRole('button', { name: 'Ready' }).getAttribute('aria-pressed')).toBe('true');
  });

  it('a save after the wrap-up ran out shows the presence the server answers, not Ready', async () => {
    serve((path) => (path === '/api/agent/wrapup' ? json(200, { state: 'not_ready', disposition: 'resolved' }) : undefined));
    const user = await acceptChat();
    await user.click(screen.getByRole('button', { name: 'Go to wrap-up' }));
    await user.click(screen.getByRole('button', { name: 'Save wrap-up' }));
    await screen.findByText('You are away');
    expect(screen.getByRole('button', { name: 'Ready' }).getAttribute('aria-pressed')).toBe('false');
  });

  it('keeps the wrap-up form open when the header toggle leaves wrap-up, and saves it', async () => {
    const user = await acceptChat();
    serve((path) => (path === '/api/agent/wrapup' ? json(200, { state: 'offline', disposition: 'callback_needed' })
      : path === '/api/agent/presence' ? json(200, { state: 'offline' }) : undefined));
    await user.click(screen.getByRole('button', { name: 'Go to wrap-up' }));
    await user.click(screen.getByRole('button', { name: 'Offline' }));
    await waitFor(() => { expect(screen.getByRole('button', { name: 'Offline' }).getAttribute('aria-pressed')).toBe('true'); });
    await pickOption(user, screen.getByRole('combobox', { name: 'How did it end' }), 'callback_needed');
    await user.click(screen.getByRole('button', { name: 'Save wrap-up' }));
    await screen.findByText('You are offline');
  });

  it('hands the call back to the AI from the desk, lands in wrap-up, and saves', async () => {
    const user = await acceptChat();
    await user.click(screen.getByRole('button', { name: 'Hand back to AI' }));
    await screen.findByRole('button', { name: 'Save wrap-up' });
    await user.click(screen.getByRole('button', { name: 'Save wrap-up' }));
    await screen.findByText('Offers');
  });

  it('stays on the call and says so when the hand-back is refused', async () => {
    serve((path) => (path.endsWith('/end') ? refuse(409, 'conflict') : undefined));
    const user = await acceptChat();
    await user.click(screen.getByRole('button', { name: 'Hand back to AI' }));
    expect((await screen.findByRole('alert')).textContent).toContain('The call was not handed back.');
    expect(screen.getByTestId(deskTestIds.active)).toBeTruthy();
  });

  async function handBack(user: ReturnType<typeof userEvent.setup>) {
    await user.click(screen.getByRole('button', { name: 'Hand back with summary' }));
    const dialog = await screen.findByRole('dialog');
    await user.click(within(within(dialog).getByRole('radiogroup', { name: 'How did your part end' })).getByRole('radio', { name: 'Callback needed' }));
    await user.click(within(within(dialog).getByRole('radiogroup', { name: 'Identity checked' })).getByRole('radio', { name: 'Yes' }));
    await user.click(within(within(dialog).getByRole('group', { name: 'Done on this call' })).getByRole('checkbox', { name: 'Lost or stolen card' }));
    await user.click(within(dialog).getByRole('button', { name: 'Hand back with summary' }));
    return dialog;
  }

  it('hands the call back to the AI with the summary and goes straight back to the offers, with no wrap-up', async () => {
    const sent: TransportRequest[] = [];
    setTransport((r) => { sent.push(r); return fixtureTransport(r); });
    const user = await acceptChat();
    await handBack(user);
    await screen.findByText('Offers');
    expect(screen.queryByRole('button', { name: 'Save wrap-up' })).toBeNull();
    expect(screen.getByRole('button', { name: 'Ready' }).getAttribute('aria-pressed')).toBe('true');
    const banner = screen.getByTestId(deskTestIds.handedBack);
    expect(banner.textContent).toContain('Handed back to the AI.');
    expect(document.activeElement).toBe(banner);
    const end = sent.find((r) => r.url.endsWith('/end'));
    expect(JSON.parse(end?.body ?? '{}')).toEqual({ disposition: 'callback_needed', done: ['card_lost'], todo: [], mood: 'calm', identity_checked: true });
  });

  it('warns in the hand-back dialog when the last reply never reached the caller', async () => {
    serve((path) => (path.endsWith('/say') ? json(200, { ok: true }) : undefined));
    const user = await acceptChat();
    await user.type(screen.getByRole('textbox', { name: 'Your reply to the caller' }), 'One moment please.');
    await user.click(screen.getByRole('button', { name: 'Send' }));
    await screen.findByText('On its way to the caller.');
    await user.click(screen.getByRole('button', { name: 'Hand back with summary' }));
    const alert = await within(await screen.findByRole('dialog')).findByRole('alert');
    expect(alert.textContent).toContain('Your last reply did not reach the caller.');
    expect(alert.textContent).toContain('One moment please.');
  });

  it('goes where the server says after a hand-back: offline is not shown as Ready', async () => {
    serve((path) => (path.endsWith('/end') ? json(200, { eid: 'b2c3d4e5f6a1', state: 'returned', presence: 'offline', disposition: 'callback_needed' }) : undefined));
    const user = await acceptChat();
    await handBack(user);
    await screen.findByText('You are offline');
  });

  it('stays on the call and says so in the dialog when the hand-back is refused', async () => {
    serve((path) => (path.endsWith('/end') ? refuse(409, 'conflict') : undefined));
    const user = await acceptChat();
    const dialog = await handBack(user);
    expect((await within(dialog).findByRole('alert')).textContent).toContain('The call was not handed back.');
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
