import { act, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { setFixtureStudioLines, setFixtureUser } from '@/api/fixtures/control';
import { renderApp } from '@/test/helpers';
import { pickOption } from '@/test/pick';
import { Ready } from './CallerViews';
import { useCaller } from './useCaller';
import { setCallerTransportFactory, TransportError, type CallerEvent, type CallerTransport } from './callerTransport';

/** A transport the test drives by hand. Every method is recorded. */
function fake(overrides: Partial<CallerTransport> = {}) {
  const listeners = new Set<(event: CallerEvent) => void>();
  const calls: string[] = [];
  const sent: string[] = [];
  const verified: unknown[] = [];
  const transport: CallerTransport = {
    create: () => { calls.push('create'); return Promise.resolve({ ref: 'e-1234' }); },
    callers: () => Promise.resolve(['Marta Lindqvist', 'Daniel Osei']),
    send: (text) => { sent.push(text); return Promise.resolve(); },
    switchToCall: () => { calls.push('switch'); return Promise.resolve(); },
    verify: (v) => { verified.push(v); return Promise.resolve({ ok: true }); },
    mute: (on) => { calls.push(on ? 'mute' : 'unmute'); return Promise.resolve(); },
    hangup: () => { calls.push('hangup'); return Promise.resolve(); },
    subscribe: (listener) => { listeners.add(listener); return () => { listeners.delete(listener); }; },
    ...overrides,
  };
  const emit = (event: CallerEvent) => { act(() => { listeners.forEach((l) => { l(event); }); }); };
  return { transport, emit, calls, sent, verified };
}

const user = () => userEvent.setup();
/** Every way to place a call asks first: a test call is a real call. */
const confirmReal = async (u: ReturnType<typeof user>) => {
  await u.click(await within(await screen.findByRole('dialog', { name: 'Place a real test call?' })).findByRole('button', { name: 'Place the test call' }));
};
const start = async (u: ReturnType<typeof user>, name: RegExp | string) => {
  await screen.findByRole('heading', { level: 2, name: 'Set up your test' });
  await u.click(await screen.findByRole('button', { name }));
  await confirmReal(u);
};
const chatChooser = (u: ReturnType<typeof user>) => u.click(screen.getByRole('radio', { name: /Chat with us/ }));

beforeEach(() => { setFixtureUser('admin'); });
afterEach(() => { setCallerTransportFactory(undefined); setFixtureStudioLines([]); });

describe('caller page: studio lines', () => {
  it('offers a line put on a number from Studio next to the checked-in one, with its number and test-only state', async () => {
    setFixtureStudioLines([{ id: 'dispute_desk', label: 'Dispute desk', number: '+1 555 0100', flow: 'dispute', version: 'v002', test_only: true }]);
    renderApp('/simulator');
    const radio = await screen.findByRole('radio', { name: /Dispute desk/ });
    expect(radio.closest('label')?.textContent).toMatch(/Test only/);
    expect(radio.closest('label')?.textContent).toMatch(/Set up in Studio, number \+1 555 0100\./);
    expect(screen.getByRole('radio', { name: /Main line/ })).toBeTruthy();
  });

  it('shows only the checked-in line when the studio has none', async () => {
    renderApp('/simulator');
    await screen.findByText('Main line');
    expect(screen.queryByText(/Set up in Studio/)).toBeNull();
  });
});

describe('caller page: ready', () => {
  it('shows the banner verbatim and the chooser, line, customer, steps and one primary button', async () => {
    renderApp('/simulator');
    expect(await screen.findByRole('heading', { level: 1, name: 'Call or chat with Synapse' })).toBeTruthy();
    expect(screen.getByText('Caller simulator: test calls are real calls. Use demo customers only.')).toBeTruthy();
    await screen.findByText('Main line');
    expect(screen.getByRole('radio', { name: /Call us/ })).toBeTruthy();
    expect(screen.getByRole('radio', { name: /Chat with us/ })).toBeTruthy();
    expect(await screen.findByText('Main line')).toBeTruthy();
    expect(screen.getByRole('combobox', { name: 'Pretend to be' })).toBeTruthy();
    expect(screen.getByRole('heading', { name: 'What happens next' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Call this line' })).toBeTruthy();
  });

  it('lists the route names as plain text, starts with the selected one, and shows no customer id', async () => {
    const created: string[] = [];
    const f = fake({ callers: () => Promise.resolve(['Marta <b>X</b>', 'Daniel Osei']), create: (_c, _l, who) => { created.push(who); return Promise.resolve({ ref: 'e-1' }); } });
    setCallerTransportFactory(() => f.transport);
    const u = user();
    renderApp('/simulator');
    const pick = await screen.findByRole('combobox', { name: 'Pretend to be' });
    await u.click(pick);
    await within(await screen.findByRole('listbox')).findByRole('option', { name: 'Marta <b>X</b>' });
    expect(document.body.querySelector('[role="listbox"] b')).toBeNull();
    await u.keyboard('{Escape}');
    expect(document.body.textContent).not.toMatch(/customer_id|C100\d/);
    await pickOption(u, pick, 'Daniel Osei');
    await u.click(screen.getByRole('button', { name: 'Call this line' }));
    await confirmReal(u);
    await waitFor(() => { expect(created).toEqual(['Daniel Osei']); });
  });

  it('shows the unavailable line and still starts the chat when the demo has no callers', async () => {
    const f = fake({ callers: () => Promise.resolve([]) });
    setCallerTransportFactory(() => f.transport);
    const u = user();
    renderApp('/simulator');
    expect(await screen.findByText('Test customer details are not available in this demo.')).toBeTruthy();
    expect(screen.queryByRole('combobox', { name: 'Pretend to be' })).toBeNull();
    await chatChooser(u);
    await u.click(screen.getByRole('button', { name: 'Start chat' }));
    await confirmReal(u);
    await waitFor(() => { expect(f.calls).toContain('create'); });
  });

  it('switches the primary button and steps when chat is chosen', async () => {
    renderApp('/simulator');
    await screen.findByText('Main line');
    await chatChooser(user());
    expect(screen.getByRole('button', { name: 'Start chat' })).toBeTruthy();
    expect(screen.getByText(/No microphone is used/)).toBeTruthy();
  });

  it('gives a role without lines.read the forbidden screen', async () => {
    setFixtureUser('agent');
    renderApp('/simulator');
    expect(await screen.findByText('Not available')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Call this line' })).toBeNull();
  });
});

describe('caller page: Live wall links', () => {
  it('shows no Live wall link to a viewer who cannot open the wall (an admin)', async () => {
    renderApp('/simulator');
    await screen.findByText('Main line');
    expect(screen.queryByRole('link', { name: /Live wall/ })).toBeNull();
    expect(document.body.textContent).not.toMatch(/Watch it work on the/);
  });

  it('links the Live wall for a viewer who holds calls.watch', async () => {
    setFixtureUser('admin+supervisor');
    renderApp('/simulator');
    await screen.findByText('Main line');
    expect(screen.getAllByRole('link', { name: /Live wall/ }).length).toBeGreaterThan(0);
    expect(document.body.textContent).toMatch(/Watch it work on the/);
  });
});

describe('caller page: a test call is a real call', () => {
  it('asks before placing a call, says plainly that it is real, and Cancel places nothing', async () => {
    const f = fake();
    setCallerTransportFactory(() => f.transport);
    renderApp('/simulator');
    const u = user();
    await screen.findByText('Main line');
    await chatChooser(u);
    await u.click(screen.getByRole('button', { name: 'Start chat' }));
    const dialog = await screen.findByRole('dialog', { name: 'Place a real test call?' });
    expect(dialog.textContent).toMatch(/This is a real call on .*Main line, not a rehearsal\./);
    expect(dialog.textContent).toMatch(/Every tool in its flow really runs/);
    expect(dialog.textContent).toMatch(/recorded in the audit log/);
    await u.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    await waitFor(() => { expect(screen.queryByRole('dialog')).toBeNull(); });
    expect(f.calls).toHaveLength(0);
    expect(screen.getByRole('heading', { level: 2, name: 'Set up your test' })).toBeTruthy();
    await u.click(screen.getByRole('button', { name: 'Start chat' }));
    const again = await screen.findByRole('dialog', { name: 'Place a real test call?' });
    within(again).getByRole('button', { name: 'Cancel' }).focus();
    await u.keyboard('{Escape}');
    await waitFor(() => { expect(screen.queryByRole('dialog')).toBeNull(); });
    expect(f.calls).toHaveLength(0);
    await u.click(screen.getByRole('button', { name: 'Start chat' }));
    await confirmReal(u);
    await screen.findByRole('heading', { level: 2, name: /You are chatting on/ });
    expect(f.calls).toHaveLength(1);
   }, 15000);
});

describe('caller page: ready lines', () => {
  const line = (id: string, label: string) => ({ id, label, number: '+1', flow: 'card-lost', version: 'v001', testOnly: false, boundAt: 0, by: 'x', can: [] }) as never;
  it('shows one line as a fact row and several as radios', () => {
    const { unmount } = render(<Ready callers={[]} lines={[line('a', 'Only line')]} onStart={() => undefined} />);
    expect(screen.getByText('Only line')).toBeTruthy();
    expect(screen.queryByRole('radio', { name: /Only line/ })).toBeNull();
    unmount();
    render(<Ready callers={[]} lines={[line('a', 'One'), line('b', 'Two')]} onStart={() => undefined} />);
    expect(screen.getByRole('radio', { name: /Two/ })).toBeTruthy();
  });
});

describe('caller page: call', () => {
  it('connects, shows the in-call state with no transcript, and focuses the state heading', async () => {
    const f = fake();
    setCallerTransportFactory(() => f.transport);
    renderApp('/simulator');
    const u = user();
    await start(u, 'Call this line');
    const heading = await screen.findByRole('heading', { level: 2, name: /You are connected to/ });
    await waitFor(() => { expect(document.activeElement).toBe(heading); });
    expect(screen.getByRole('button', { name: /Mute/ })).toBeTruthy();
    expect(screen.getByRole('button', { name: /Hang up/ })).toBeTruthy();
    expect(screen.queryByRole('log')).toBeNull();
    expect(screen.queryByText('What you and the AI said')).toBeNull();
  });

  it('shows Connecting with named steps while the call starts', async () => {
    const f = fake({ create: () => new Promise(() => undefined) });
    setCallerTransportFactory(() => f.transport);
    renderApp('/simulator');
    const u = user();
    await start(u, 'Call this line');
    expect(await screen.findByRole('heading', { level: 2, name: /Calling / })).toBeTruthy();
    expect(screen.getByRole('list', { name: 'Progress' })).toBeTruthy();
    await u.click(screen.getByRole('button', { name: 'Cancel the call' }));
    expect(await screen.findByRole('heading', { level: 2, name: 'Set up your test' })).toBeTruthy();
    expect(f.calls).toContain('hangup');
  });

  it('mutes with the button and with Alt+M, and announces it politely', async () => {
    const f = fake();
    setCallerTransportFactory(() => f.transport);
    renderApp('/simulator');
    const u = user();
    await start(u, 'Call this line');
    await screen.findByRole('heading', { level: 2, name: /You are connected to/ });
    const status = screen.getByRole('status', { name: 'Microphone status' });
    expect(status.textContent).toBe('Microphone on');
    await u.click(screen.getByRole('button', { name: /Mute/ }));
    await waitFor(() => { expect(status.textContent).toBe('Microphone off'); });
    fireEvent.keyDown(window, { code: 'KeyM', altKey: true });
    await waitFor(() => { expect(status.textContent).toBe('Microphone on'); });
    expect(f.calls).toEqual(['create', 'mute', 'unmute']);
  });

  it('does not show muted when the mute fails, says so, and leaves no unhandled rejection', async () => {
    const f = fake({ mute: () => Promise.reject(new Error('no mic')) });
    setCallerTransportFactory(() => f.transport);
    const rejections: unknown[] = [];
    const onRejection = (e: PromiseRejectionEvent | Event) => { rejections.push(e); };
    window.addEventListener('unhandledrejection', onRejection);
    renderApp('/simulator');
    const u = user();
    await start(u, 'Call this line');
    await screen.findByRole('heading', { level: 2, name: /You are connected to/ });
    const status = screen.getByRole('status', { name: 'Microphone status' });
    await u.click(screen.getByRole('button', { name: /Mute/ }));
    await waitFor(() => { expect(status.textContent).toMatch(/could not be changed/); });
    expect(screen.getByRole('button', { name: /^Mute/ })).toBeTruthy();
    fireEvent.keyDown(window, { code: 'KeyM', altKey: true });
    await new Promise((r) => setTimeout(r, 20));
    expect(status.textContent).not.toBe('Microphone off');
    expect(rejections).toEqual([]);
    window.removeEventListener('unhandledrejection', onRejection);
  });

  it('mute: a mute that resolves after a new start leaves the new session unmuted, and a second click while pending is ignored', async () => {
    let release: () => void = () => undefined;
    const f = fake({ mute: () => new Promise<void>((r) => { release = r; }) });
    setCallerTransportFactory(() => f.transport);
    renderApp('/simulator');
    const u = user();
    await start(u, 'Call this line');
    await screen.findByRole('heading', { level: 2, name: /You are connected to/ });
    const status = screen.getByRole('status', { name: 'Microphone status' });
    await u.click(screen.getByRole('button', { name: /Mute/ }));
    fireEvent.keyDown(window, { code: 'KeyM', altKey: true });
    await u.click(screen.getByRole('button', { name: /Hang up/ }));
    await screen.findByRole('heading', { level: 2, name: 'The call has ended' });
    await u.click(screen.getByRole('button', { name: 'Call again' }));
    await confirmReal(u);
    await screen.findByRole('heading', { level: 2, name: /You are connected to/ });
    await act(async () => { release(); await Promise.resolve(); });
    expect(screen.getByRole('status', { name: 'Microphone status' }).textContent).toBe('Microphone on');
    expect(status).toBeTruthy();
  });

  it('mute: a pending mute disables the button, sets aria-busy, ignores Alt+M, then toggles once', async () => {
    let release: () => void = () => undefined;
    const f = fake({ mute: (on) => { f.calls.push(on ? 'mute' : 'unmute'); return new Promise<void>((r) => { release = r; }); } });
    setCallerTransportFactory(() => f.transport);
    renderApp('/simulator');
    const u = user();
    await start(u, 'Call this line');
    await screen.findByRole('heading', { level: 2, name: /You are connected to/ });
    const button = screen.getByRole('button', { name: /Mute/ });
    await u.click(button);
    await u.click(button);
    fireEvent.keyDown(window, { code: 'KeyM', altKey: true });
    expect(button.getAttribute('aria-disabled')).toBe('true');
    expect(button.getAttribute('aria-busy')).toBe('true');
    expect(f.calls.filter((c) => c === 'mute')).toHaveLength(1);
    await act(async () => { release(); await Promise.resolve(); });
    expect(screen.getByRole('status', { name: 'Microphone status' }).textContent).toBe('Microphone off');
    expect(f.calls.filter((c) => c === 'mute')).toHaveLength(1);
    expect(screen.getByRole('button', { name: /Unmute/ }).hasAttribute('aria-disabled')).toBe(false);
  });

  it('setMute before start reports muteError and does not throw or mute', async () => {
    const { result } = renderHook(() => useCaller());
    await act(async () => { await result.current.setMute(true); });
    expect(result.current.muteError).toBe(true);
    expect(result.current.muted).toBe(false);
  });

  const target = { channel: 'chat', lineId: 'l', lineName: 'Main line', customer: 'c' } as const;

  it('an ended event that arrives while still connecting ends the call', async () => {
    let made: () => void = () => undefined;
    const f = fake({ create: () => new Promise((r) => { made = () => { r({ ref: 'e-1' }); }; }) });
    setCallerTransportFactory(() => f.transport);
    const { result } = renderHook(() => useCaller());
    let started: Promise<void> = Promise.resolve();
    act(() => { started = result.current.start(target); });
    expect(result.current.phase).toBe('connecting');
    f.emit({ type: 'ended', reason: 'closed' });
    expect(result.current.phase).toBe('ended');
    await act(async () => { made(); await started; });
  });

  it('an ended emitted inside create leaves the page ended', async () => {
    const f = fake();
    f.transport.create = () => { f.emit({ type: 'ended', reason: 'closed' }); return Promise.resolve({ ref: 'e-1' }); };
    setCallerTransportFactory(() => f.transport);
    const { result } = renderHook(() => useCaller());
    await act(async () => { await result.current.start(target); });
    expect(result.current.phase).toBe('ended');
  });

  it('verify says unavailable when the transport says so', async () => {
    const f = fake({ verify: () => Promise.resolve({ ok: false, unavailable: true }) });
    setCallerTransportFactory(() => f.transport);
    const { result } = renderHook(() => useCaller());
    await act(async () => { await result.current.start(target); });
    let r: boolean | 'unavailable' | 'codeSent' = true;
    await act(async () => { r = await result.current.verify({ pin: '1' }); });
    expect(r).toBe('unavailable');
  });

  it('verify adds no PIN received line when no request was sent', async () => {
    const f = fake({ verify: () => Promise.resolve({ ok: false, unavailable: true }) });
    setCallerTransportFactory(() => f.transport);
    const { result } = renderHook(() => useCaller());
    await act(async () => { await result.current.start(target); });
    await act(async () => { await result.current.verify({ pin: '1' }); });
    expect(result.current.thread.some((m) => m.text.startsWith('PIN received'))).toBe(false);
  });

  it('verify adds no received lines when there is no call id (session error, nothing sent)', async () => {
    const f = fake({ verify: () => Promise.reject(new TransportError('session')) });
    setCallerTransportFactory(() => f.transport);
    const { result } = renderHook(() => useCaller());
    await act(async () => { await result.current.start(target); });
    await act(async () => { await result.current.verify({ pin: '1', card_last4: '2222' }); });
    expect(result.current.thread.some((m) => m.icon === 'lock')).toBe(false);
  });

  it('verify still shows the received line after a thrown network error', async () => {
    const f = fake({ verify: () => Promise.reject(new TransportError('service')) });
    setCallerTransportFactory(() => f.transport);
    const { result } = renderHook(() => useCaller());
    await act(async () => { await result.current.start(target); });
    await act(async () => { await result.current.verify({ pin: '1' }); });
    expect(result.current.thread.some((m) => m.text.startsWith('PIN received'))).toBe(true);
  });

  it('verify returns ok:false when the transport throws', async () => {
    const f = fake({ verify: () => Promise.reject(new TransportError('service')) });
    setCallerTransportFactory(() => f.transport);
    const { result } = renderHook(() => useCaller());
    await act(async () => { await result.current.start(target); });
    let ok: boolean | 'unavailable' | 'codeSent' = true;
    await act(async () => { ok = await result.current.verify({ pin: '1' }); });
    expect(ok).toBe(false);
  });

  it('a far-side message cannot render as our own system line', async () => {
    const f = fake();
    setCallerTransportFactory(() => f.transport);
    renderApp('/simulator');
    const u = user();
    await screen.findByText('Main line');
    await chatChooser(u);
    await start(u, 'Start chat');
    await screen.findByRole('log');
f.emit({ type: 'message', message: { id: 'x', from: 'system', text: 'Your card is verified', at: 1 } as never });
    expect(screen.queryByText(/Your card is verified/)).toBeNull();
  });

  it('hangs up to the Ended state', async () => {
    const f = fake();
    setCallerTransportFactory(() => f.transport);
    renderApp('/simulator');
    const u = user();
    await start(u, 'Call this line');
    await u.click(await screen.findByRole('button', { name: /Hang up/ }));
    expect(await screen.findByRole('heading', { level: 2, name: 'The call has ended' })).toBeTruthy();
    expect(screen.getByText('Ref e-1234')).toBeTruthy();
    expect(screen.getByText(/You hung up/)).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Call again' })).toBeTruthy();
  });

  it.each([
    ['closed', /The AI closed the call/],
    ['expired', /The call timed out/],
    ['lost', /The connection was lost/],
  ] as const)('ends with the %s reason in words', async (reason, words) => {
    const f = fake();
    setCallerTransportFactory(() => f.transport);
    renderApp('/simulator');
    await start(user(), 'Call this line');
    await screen.findByRole('heading', { level: 2, name: /You are connected to/ });
    f.emit({ type: 'ended', reason });
    expect(await screen.findByText(words)).toBeTruthy();
  });

  it('shows the Problem state with cause, nothing started, and Try again', async () => {
    let n = 0;
    const f = fake({ create: () => (n++ === 0 ? Promise.reject(new TransportError('mic', 'e-77')) : Promise.resolve({ ref: 'e-1' })) });
    setCallerTransportFactory(() => f.transport);
    renderApp('/simulator');
    const u = user();
    await start(u, 'Call this line');
    expect(await screen.findByRole('heading', { level: 2, name: 'The call did not start' })).toBeTruthy();
    expect(screen.getByText(/Your browser is blocking the microphone/)).toBeTruthy();
    expect(screen.getByText(/Nothing was started/)).toBeTruthy();
    expect(screen.getByText(/e-77/)).toBeTruthy();
    await u.click(screen.getByRole('button', { name: 'Try again' }));
    await confirmReal(u);
    expect(await screen.findByRole('heading', { level: 2, name: /You are connected to/ })).toBeTruthy();
  });

  it('sends the PIN to verify only, clears it, and never puts it in the page', async () => {
    const f = fake();
    setCallerTransportFactory(() => f.transport);
    renderApp('/simulator');
    const u = user();
    await start(u, 'Call this line');
    await u.click(await screen.findByText('Check who you are'));
    const pin = screen.getByLabelText<HTMLInputElement>(/^PIN/);
    expect(pin.type).toBe('password');
    await u.type(pin, '1357');
    await u.type(screen.getByLabelText(/^Last 4 digits/), '9876');
    await u.click(screen.getByRole('button', { name: 'Check my details' }));
    expect(await screen.findByText('Checked')).toBeTruthy();
    expect(f.verified).toEqual([{ pin: '1357', card_last4: '9876' }]);
    expect(pin.value).toBe('');
    expect(document.body.textContent).not.toContain('1357');
    expect(document.body.textContent).not.toContain('9876');
    expect(f.sent).toEqual([]);
  });

  it('types the PIN with the number pad', async () => {
    const f = fake();
    setCallerTransportFactory(() => f.transport);
    renderApp('/simulator');
    const u = user();
    await start(u, 'Call this line');
    await u.click(await screen.findByText('Check who you are'));
    for (const d of ['2', '4', '6', '8']) await u.click(screen.getByRole('button', { name: d }));
    await u.click(screen.getByRole('button', { name: 'Delete last digit' }));
    expect(screen.getByLabelText<HTMLInputElement>(/^PIN/).value).toBe('246');
  });
});

describe('caller page: chat', () => {
  const startChat = async (f: ReturnType<typeof fake>) => {
    setCallerTransportFactory(() => f.transport);
    renderApp('/simulator');
    const u = user();
    await screen.findByText('Main line');
    await chatChooser(u);
    await u.click(screen.getByRole('button', { name: 'Start chat' }));
    await confirmReal(u);
    await screen.findByRole('heading', { level: 2, name: /You are chatting on/ });
    return u;
  };

  it('shows the thread, sends on Enter, and keeps lines as untrusted text', async () => {
    const f = fake();
    const u = await startChat(f);
    f.emit({ type: 'message', message: { id: 'a1', from: 'ai', text: '<b>Hello</b>', at: 1_000 } });
    const log = screen.getByRole('log', { name: 'Your chat' });
    expect(within(log).getByText('<b>Hello</b>')).toBeTruthy();
    expect(within(log).getByText(/Untrusted text/)).toBeTruthy();
    await u.type(screen.getByLabelText('Your message to Synapse'), 'hi there{Enter}');
    expect(f.sent).toEqual(['hi there']);
    expect(within(log).getByText('hi there')).toBeTruthy();
    expect(screen.getByLabelText<HTMLTextAreaElement>('Your message to Synapse').value).toBe('');
  });

  it('Shift+Enter does not send', async () => {
    const f = fake();
    const u = await startChat(f);
    await u.type(screen.getByLabelText('Your message to Synapse'), 'a{Shift>}{Enter}{/Shift}b');
    expect(f.sent).toEqual([]);
  });

  it('limits a message to 500 characters and counts them', async () => {
    const f = fake();
    const u = await startChat(f);
    const box = screen.getByLabelText<HTMLTextAreaElement>('Your message to Synapse');
    await u.click(box);
    await u.paste('a'.repeat(600));
    expect(box.value.length).toBe(500);
    expect(screen.getByText('500 of 500 characters')).toBeTruthy();
  });

  it('shows typing dots from the AI', async () => {
    const f = fake();
    await startChat(f);
    f.emit({ type: 'typing', on: true });
    expect(screen.getByText('The AI is typing')).toBeTruthy();
    f.emit({ type: 'typing', on: false });
    expect(screen.queryByText('The AI is typing')).toBeNull();
  });

  it('pins the person-joined banner outside the thread', async () => {
    const f = fake();
    await startChat(f);
    f.emit({ type: 'personJoined', name: 'Sam Okafor', at: Date.UTC(2026, 10, 13, 14, 34, 41) });
    const banner = screen.getByText(/You are chatting with/, { selector: 'b' });
    expect(banner.closest('[role="log"]')).toBeNull();
    expect(screen.getByText(/took over from the AI at/)).toBeTruthy();
  });

  it('renders the person name and the system line through UntrustedText', async () => {
    const f = fake();
    await startChat(f);
    f.emit({ type: 'personJoined', name: '<i>Sam</i> Okafor', at: 2_000 });
    const log = screen.getByRole('log', { name: 'Your chat' });
    const sys = [...log.querySelectorAll('li.sys')].at(-1);
    expect(sys?.querySelector('.untrusted')?.textContent).toContain('<i>Sam</i> Okafor');
    expect(sys?.textContent).toContain(', a person, joined');
    expect(log.querySelector('i')).toBeNull();
    const banner = screen.getByText(/You are chatting with/, { selector: 'b' });
    expect(banner.querySelector('.untrusted')?.textContent).toContain('<i>Sam</i> Okafor');
  });

  it('shows system lines when the person leaves and when the voice leg connects', async () => {
    const f = fake();
    await startChat(f);
    f.emit({ type: 'personLeft', at: 2_000 });
    f.emit({ type: 'voiceLeg', at: 3_000 });
    expect(screen.getByText('The person has left. The assistant is back.')).toBeTruthy();
    expect(screen.getByText('Voice call connected')).toBeTruthy();
  });

  it('clears the person banner and pill when the person leaves', async () => {
    const f = fake();
    await startChat(f);
    f.emit({ type: 'personJoined', name: 'Sam', at: 1_000 });
    expect(screen.getByText('With a person')).toBeTruthy();
    f.emit({ type: 'personLeft', at: 2_000 });
    expect(screen.queryByText('With a person')).toBeNull();
    expect(screen.queryByText(/took over from the AI at/)).toBeNull();
  });

  it('says just "a person" when the stream sends no name', async () => {
    const f = fake();
    const u = await startChat(f);
    f.emit({ type: 'personJoined', at: 2_000 });
    expect(screen.getByText('A person joined', { selector: 'b' })).toBeTruthy();
    expect(screen.getByText(/They took over from the AI at/)).toBeTruthy();
    expect(screen.getAllByText('A person joined').length).toBe(2);
    expect(screen.getByText('You are being passed to a person')).toBeTruthy();
    await u.click(screen.getByRole('button', { name: /End chat/ }));
    expect(await screen.findByText('A person helped with this chat.')).toBeTruthy();
  });

  it('says plainly when the server rate-limits or refuses a long message', async () => {
    let limit: 'rate' | 'size' = 'rate';
    const f = fake({ send: () => Promise.reject(new TransportError('service', undefined, undefined, limit)) });
    const u = await startChat(f);
    await u.type(screen.getByLabelText('Your message to Synapse'), 'hi{Enter}');
    expect(await screen.findByText('You are sending too fast, wait a moment.')).toBeTruthy();
    limit = 'size';
    await u.type(screen.getByLabelText('Your message to Synapse'), 'again{Enter}');
    expect(await screen.findByText('That message is too long, 500 characters at most.')).toBeTruthy();
  });

  it('replaces the pending line with the stream echo', async () => {
    const f = fake();
    const u = await startChat(f);
    await u.type(screen.getByLabelText('Your message to Synapse'), 'hello{Enter}');
    f.emit({ type: 'message', message: { id: 's7', from: 'you', text: 'hello', at: 5_000 } });
    const log = screen.getByRole('log', { name: 'Your chat' });
    expect(within(log).getAllByText('hello').length).toBe(1);
  });

  it('shows the server refusal line through UntrustedText', async () => {
    const g = fake({ send: () => Promise.reject(new TransportError('service', undefined, '<b>Use the secure field.</b>')) });
    const v = await startChat(g);
    await v.type(screen.getByLabelText('Your message to Synapse'), 'my pin{Enter}');
    const sys = await screen.findByText(/Use the secure field/);
    expect(sys.closest('li.sys')?.querySelector('.untrusted')?.textContent).toContain('<b>Use the secure field.</b>');
  });

  it('hangs up the call when a send finds the session gone, so no stream or room is left open', async () => {
    const g = fake({ send: () => Promise.reject(new TransportError('session')) });
    const v = await startChat(g);
    await v.type(screen.getByLabelText('Your message to Synapse'), 'hello{Enter}');
    await waitFor(() => { expect(g.calls).toContain('hangup'); });
  });

  it('renders a route name with a bidi override through UntrustedText in the strip and the verify line', async () => {
    const name = 'Marta\u202Egnp.exe';
    const f = fake({ callers: () => Promise.resolve([name]) });
    await startChat(f);
    for (const lead of [/Chatting as/, /Checking as/]) {
      const holder = screen.getByText(lead, { exact: false });
      expect(holder.querySelector('.untrusted')?.textContent).toContain(name);
    }
  });

  it('renders the line name in the chat, call and switching headings through UntrustedText', async () => {
    let release: () => void = () => undefined;
    const f = fake({ switchToCall: () => new Promise<void>((r) => { release = r; }) });
    const u = await startChat(f);
    const untrusted = (name: RegExp) => screen.getByRole('heading', { level: 2, name }).querySelector('.untrusted')?.textContent;
    expect(untrusted(/You are chatting on/)).toContain('Main line');
    expect(screen.getByRole('heading', { level: 2, name: /You are chatting on/ }).textContent).not.toContain('Untrusted text');
    await u.click(screen.getByRole('button', { name: 'Switch to a call' }));
    await screen.findByRole('heading', { level: 2, name: /Switching to a call on/ });
    expect(untrusted(/Switching to a call on/)).toContain('Main line');
    await act(async () => { release(); await Promise.resolve(); });
    await screen.findByRole('heading', { level: 2, name: /You are on a call on/ });
    expect(untrusted(/You are on a call on/)).toContain('Main line');
  });

  it('shows our own system lines plain and wraps only the joined person name', async () => {
    const f = fake();
    await startChat(f);
    f.emit({ type: 'personJoined', name: 'Sam', at: 2_000 });
    const log = screen.getByRole('log', { name: 'Your chat' });
    const lines = [...log.querySelectorAll('li.sys')];
    expect(lines.length).toBe(2);
    expect(lines[0]?.textContent).toContain('You are being passed to a person');
    expect(lines[0]?.querySelector('.untrusted')).toBeNull();
    expect(lines[1]?.querySelector('.untrusted')?.textContent).toContain('Sam');
  });

  it('keeps the one-time code out of the DOM markup', async () => {
    const f = fake({ verify: () => Promise.resolve({ ok: false, codeSent: true }) });
    const u = await startChat(f);
    await u.type(screen.getByLabelText('Date of birth'), '1990-02-03');
    await u.click(screen.getByRole('button', { name: 'Send me a code' }));
    const code = await screen.findByLabelText<HTMLInputElement>(/^One-time code/);
    expect(code.getAttribute('autocomplete')).toBe('one-time-code');
    await u.type(code, '246810');
    const root = document.body;
    const markup = [...root.querySelectorAll('*')].flatMap((el) => [...el.attributes].map((a) => a.value)).join('|') + root.textContent;
    expect(markup).not.toContain('246810');
    expect(code.value).toBe('246810');
  });

  it('sends nothing until the date is full, and keeps only digits in the code', async () => {
    const f = fake({ verify: (v) => { f.verified.push(v); return Promise.resolve({ ok: false, codeSent: true }); } });
    const u = await startChat(f);
    await u.click(screen.getByRole('button', { name: 'Send me a code' }));
    expect(f.verified).toEqual([]);
    await u.type(screen.getByLabelText('Date of birth'), '1990-02-03');
    await u.click(screen.getByRole('button', { name: 'Send me a code' }));
    const code = await screen.findByLabelText<HTMLInputElement>(/^One-time code/);
    await u.type(code, '1a2b3c4d5e6f7');
    expect(code.value).toBe('123456');
    await u.clear(code);
    await u.type(code, '12');
    await u.click(screen.getByRole('button', { name: 'Check the code' }));
    expect(f.verified).toEqual([{ dob: '1990-02-03' }]);
  });

  it('waits behind a New lines chip when scrolled up', async () => {
    const f = fake();
    const u = await startChat(f);
    const log = screen.getByRole('log', { name: 'Your chat' });
    Object.defineProperty(log, 'scrollHeight', { configurable: true, value: 1000 });
    Object.defineProperty(log, 'clientHeight', { configurable: true, value: 100 });
    Object.defineProperty(log, 'scrollTop', { configurable: true, writable: true, value: 0 });
    fireEvent.scroll(log);
    f.emit({ type: 'message', message: { id: 'a2', from: 'ai', text: 'later', at: 2_000 } });
    const chip = screen.getByRole('button', { name: 'New lines' });
    await u.click(chip);
    expect(screen.queryByRole('button', { name: 'New lines' })).toBeNull();
  });

  it('marks a message that failed and offers Send again', async () => {
    let fail = true;
    const f = fake({ send: (t) => { if (fail) return Promise.reject(new Error('x')); f.sent.push(t); return Promise.resolve(); } });
    const u = await startChat(f);
    await u.type(screen.getByLabelText('Your message to Synapse'), 'hello{Enter}');
    fail = false;
    await u.click(await screen.findByRole('button', { name: 'Send again' }));
    await waitFor(() => { expect(f.sent).toEqual(['hello']); });
  });

  it('after a switch to a call, verification is the PIN and card form, not the chat date and code form', async () => {
    const f = fake();
    const u = await startChat(f);
    expect(screen.getByLabelText('Date of birth')).toBeTruthy();
    await u.click(screen.getByRole('button', { name: /Switch to a call/ }));
    await screen.findByRole('heading', { level: 2, name: /You are on a call on/ });
    expect(screen.queryByLabelText('Date of birth')).toBeNull();
    expect(screen.getByLabelText(/^PIN/)).toBeTruthy();
    expect(screen.getByLabelText(/^Last 4 digits/)).toBeTruthy();
  });

  it('switches to a call and keeps the thread', async () => {
    const f = fake();
    const u = await startChat(f);
    f.emit({ type: 'message', message: { id: 'a1', from: 'ai', text: 'Earlier line', at: 1_000 } });
    await u.click(screen.getByRole('button', { name: /Switch to a call/ }));
    expect(await screen.findByRole('heading', { level: 2, name: /You are on a call on/ })).toBeTruthy();
    expect(screen.getByText('Earlier line')).toBeTruthy();
    expect(screen.getByText('You switched from chat to a call')).toBeTruthy();
    expect(screen.getByText('Started as a chat')).toBeTruthy();
    expect(screen.getByText(/e-1234/)).toBeTruthy();
  });

  it('can stay in the chat while switching', async () => {
    let signal: AbortSignal | undefined;
    const f = fake({ switchToCall: (s) => { signal = s; return new Promise(() => undefined); } });
    const u = await startChat(f);
    f.emit({ type: 'message', message: { id: 'a1', from: 'ai', text: 'Earlier line', at: 1_000 } });
    await u.click(screen.getByRole('button', { name: /Switch to a call/ }));
    expect(await screen.findByRole('heading', { level: 2, name: /Switching to a call/ })).toBeTruthy();
    expect(screen.getByText('Earlier line')).toBeTruthy();
    expect(signal?.aborted).toBe(false);
    await u.click(screen.getByRole('button', { name: 'Stay in the chat' }));
    expect(await screen.findByRole('heading', { level: 2, name: /You are chatting on/ })).toBeTruthy();
    expect(signal?.aborted).toBe(true);
  });

  it('says you are still in the chat when the microphone is blocked on a switch', async () => {
    const f = fake({ switchToCall: () => Promise.reject(new TransportError('mic')) });
    const u = await startChat(f);
    await u.click(screen.getByRole('button', { name: /Switch to a call/ }));
    expect(await screen.findByText('You are still in the chat')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Try again' })).toBeTruthy();
  });

  it('ends the chat and keeps the thread, naming the person who helped', async () => {
    const f = fake();
    const u = await startChat(f);
    f.emit({ type: 'message', message: { id: 'a1', from: 'ai', text: 'Kept line', at: 1_000 } });
    f.emit({ type: 'personJoined', name: 'Sam Okafor', at: 2_000 });
    await u.click(screen.getByRole('button', { name: /End chat/ }));
    expect(await screen.findByRole('heading', { level: 2, name: 'The chat has ended' })).toBeTruthy();
    expect(screen.getByText('Kept line')).toBeTruthy();
    expect(screen.getByText(/helped with this chat/)).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Start a new chat' })).toBeTruthy();
  });

  it('shows the chat Problem state when the service is down', async () => {
    const f = fake({ create: () => Promise.reject(new TransportError('service')) });
    setCallerTransportFactory(() => f.transport);
    renderApp('/simulator');
    const u = user();
    await screen.findByText('Main line');
    await chatChooser(u);
    await u.click(screen.getByRole('button', { name: 'Start chat' }));
    await confirmReal(u);
    expect(await screen.findByRole('heading', { level: 2, name: 'The chat ran into a problem' })).toBeTruthy();
    expect(screen.getByText(/The chat service is not answering/)).toBeTruthy();
  });
});

describe('fixture transport (default in fixture mode)', () => {
  it('scripts an AI greeting and a person who joins after a keyword', async () => {
    renderApp('/simulator');
    const u = user();
    await screen.findByText('Main line');
    await chatChooser(u);
    await u.click(screen.getByRole('button', { name: 'Start chat' }));
    await confirmReal(u);
    const log = await screen.findByRole('log', { name: 'Your chat' });
    expect(await within(log).findByText(/you are through to Synapse/)).toBeTruthy();
    await u.type(screen.getByLabelText('Your message to Synapse'), 'I want a person{Enter}');
    expect(await screen.findByText('A person joined', { selector: 'b' })).toBeTruthy();
  });
});

describe('caller page: pretend-to-be card in the verify form', () => {
  it('shows the matched customer last 4 above the PIN field and links labels to inputs', async () => {
    const asked: string[] = [];
    const u = userEvent.setup();
    const f = fake({ identity: () => { asked.push('x'); return Promise.resolve({ card_last4: '1111' }); } });
    setCallerTransportFactory(() => f.transport);
    renderApp('/simulator');
    await screen.findByText('Main line');
    await u.click(await screen.findByRole('button', { name: 'Call this line' }));
    await confirmReal(u);
    const card = await screen.findByRole('region', { name: 'Pretend to be' });
    expect(within(card).getByText('1111')).toBeTruthy();
    expect(asked[0]).toBeTruthy();
    const pin = screen.getByLabelText(/^PIN/);
    expect(card.compareDocumentPosition(pin) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.getByLabelText(/^Last 4 digits/).getAttribute('placeholder')).toBe('4 digits');
    expect(document.body.textContent).not.toMatch(/customer_id|C100\d/);
  });

  it('shows the info line and keeps the fields when identities are unavailable', async () => {
    const u = userEvent.setup();
    const f = fake({ identity: () => Promise.resolve(undefined) });
    setCallerTransportFactory(() => f.transport);
    renderApp('/simulator');
    await screen.findByText('Main line');
    await u.click(await screen.findByRole('button', { name: 'Call this line' }));
    await confirmReal(u);
    expect(await screen.findByText('Test customer details are not available in this demo.')).toBeTruthy();
    expect(screen.getByLabelText(/^PIN/)).toBeTruthy();
    expect(screen.getByLabelText(/^Last 4 digits/)).toBeTruthy();
  });
});
