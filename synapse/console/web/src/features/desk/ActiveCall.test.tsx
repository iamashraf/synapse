import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import type { AcceptHandoff } from '@/api';
import { setFixtureUser } from '@/api/fixtures/control';
import { fixtureAccept, resetFixtureDesk } from '@/api/fixtures/desk';
import { renderWithProviders } from '@/test/helpers';
import { ActiveCall } from './ActiveCall';
import { VoiceError, type JoinVoice } from './voice';

const voice: AcceptHandoff = { eid: 'a1b2c3d4e5f6', state: 'accepted', room: 'call-a210', identity: 'agent-human-ava', kind: 'voice', token: 'fixture-token', wsUrl: 'ws://call.localhost:9980' };
const chat: AcceptHandoff = { eid: 'b2c3d4e5f6a1', state: 'accepted', room: 'call-k1c7', identity: 'agent-human-ava', kind: 'chat', history: [{ seq: 1, role: 'caller', text: 'hello <b>x</b>', ts: '2026-11-14T10:00:00Z' }], historyDropped: 2 };

const show = (handoff: AcceptHandoff, callId: string, joinVoice: JoinVoice) => renderWithProviders(<ActiveCall callId={callId} handoff={handoff} joinVoice={joinVoice} onWrapUp={() => undefined} onHandedBack={() => undefined} />);

describe('ActiveCall voice', () => {
  it('joins with the server url and the token, then can leave', async () => {
    const leave = vi.fn(() => Promise.resolve());
    const join = vi.fn<JoinVoice>(() => Promise.resolve({ leave, setMuted: () => Promise.resolve() }));
    show(voice, 'a210', join);
    await userEvent.click(screen.getByRole('button', { name: 'Join audio' }));
    await screen.findByText('You are on the call.');
    expect(join).toHaveBeenCalledWith('ws://call.localhost:9980', 'fixture-token', expect.any(Function));
    await userEvent.click(screen.getByRole('button', { name: 'Leave audio' }));
    await waitFor(() => { expect(leave).toHaveBeenCalled(); });
    await screen.findByRole('button', { name: 'Join audio' });
  });
  it.each([
    ['denied', 'The microphone was blocked.'],
    ['failed', 'Audio did not connect.'],
  ] as const)('shows the %s refusal as an alert', async (reason, title) => {
    show(voice, 'a210', () => Promise.reject(new VoiceError(reason)));
    await userEvent.click(screen.getByRole('button', { name: 'Join audio' }));
    expect((await screen.findByRole('alert')).textContent).toContain(title);
  });
  it('mutes with a labelled toggle and announces it', async () => {
    const setMuted = vi.fn(() => Promise.resolve());
    show(voice, 'a210', () => Promise.resolve({ leave: () => Promise.resolve(), setMuted }));
    await userEvent.click(screen.getByRole('button', { name: 'Join audio' }));
    const mute = await screen.findByRole('button', { name: 'Mute microphone' });
    expect(mute.getAttribute('aria-pressed')).toBe('false');
    expect(screen.getByRole('status').textContent).toBe('You are on the call.');
    await userEvent.click(mute);
    await waitFor(() => { expect(mute.getAttribute('aria-pressed')).toBe('true'); });
    expect(setMuted).toHaveBeenCalledWith(true);
    expect(screen.getByRole('status').textContent).toBe('Your microphone is muted.');
  });
  it('keeps the state and says so when the mute fails', async () => {
    show(voice, 'a210', () => Promise.resolve({ leave: () => Promise.resolve(), setMuted: () => Promise.reject(new Error('x')) }));
    await userEvent.click(screen.getByRole('button', { name: 'Join audio' }));
    const mute = await screen.findByRole('button', { name: 'Mute microphone' });
    await userEvent.click(mute);
    expect((await screen.findByRole('alert')).textContent).toContain('The microphone did not change.');
    expect(mute.getAttribute('aria-pressed')).toBe('false');
  });
  it('leaves the room when the call screen goes away', async () => {
    const leave = vi.fn(() => Promise.resolve());
    const view = show(voice, 'a210', () => Promise.resolve({ leave, setMuted: () => Promise.resolve() }));
    await userEvent.click(screen.getByRole('button', { name: 'Join audio' }));
    await screen.findByText('You are on the call.');
    view.unmount();
    expect(leave).toHaveBeenCalledTimes(1);
  });
  it('leaves at once if the screen went away while the browser was asking for the microphone', async () => {
    const leave = vi.fn(() => Promise.resolve());
    let finish: (s: { leave: () => Promise<void>; setMuted: () => Promise<void> }) => void = () => undefined;
    const view = show(voice, 'a210', () => new Promise((resolve) => { finish = resolve; }));
    await userEvent.click(screen.getByRole('button', { name: 'Join audio' }));
    view.unmount();
    finish({ leave, setMuted: () => Promise.resolve() });
    await waitFor(() => { expect(leave).toHaveBeenCalledTimes(1); });
  });
  it('says the connection was lost when the room closes by itself', async () => {
    let lost: () => void = () => undefined;
    show(voice, 'a210', (_u, _t, onLost) => { lost = onLost; return Promise.resolve({ leave: () => Promise.resolve(), setMuted: () => Promise.resolve() }); });
    await userEvent.click(screen.getByRole('button', { name: 'Join audio' }));
    await screen.findByText('You are on the call.');
    act(() => { lost(); });
    expect((await screen.findByRole('alert')).textContent).toContain('The audio connection was lost.');
    await screen.findByRole('button', { name: 'Join audio' });
  });
  it('never shows the token', async () => {
    show(voice, 'a210', () => Promise.resolve({ leave: () => Promise.resolve(), setMuted: () => Promise.resolve() }));
    await userEvent.click(screen.getByRole('button', { name: 'Join audio' }));
    await screen.findByText('You are on the call.');
    expect(new XMLSerializer().serializeToString(document.body)).not.toContain('fixture-token'); // text and attributes
  });
  it('has no reply box on a voice call', () => {
    show(voice, 'a210', () => Promise.reject(new VoiceError('failed')));
    expect(screen.queryByRole('textbox')).toBeNull();
  });
});

describe('ActiveCall chat', () => {
  it('falls back to the accept history while the live transcript is unavailable and says how many lines are missing', async () => {
    show(chat, 'no-such-call', () => Promise.reject(new VoiceError('failed')));
    await screen.findByText('2 earlier lines are not shown.');
    await screen.findByText('hello <b>x</b>');
    expect(screen.queryByText('x', { selector: 'b' })).toBeNull();
  });
});

describe('ActiveCall end call', () => {
  const showLive = (onWrapUp: () => void = () => undefined, held = true) => {
    setFixtureUser('agent'); resetFixtureDesk();
    if (held) fixtureAccept('a1b2c3d4e5f6');
    return renderWithProviders(<ActiveCall callId="a210" handoff={{ ...voice, state: 'live' }} joinVoice={() => Promise.reject(new VoiceError('failed'))} onWrapUp={onWrapUp} onHandedBack={() => undefined} />);
  };
  it('sits next to Hand back to AI and asks first; End call is never the focused default', async () => {
    const user = userEvent.setup();
    showLive();
    const open = screen.getByTestId('desk-end-call');
    expect(open.textContent).toBe('End call');
    expect(screen.getByRole('button', { name: 'Hand back to AI' }).classList.contains('danger')).toBe(false); // the call stays open: not destructive
    expect(open.classList.contains('danger')).toBe(true);
    await user.click(open);
    const dialog = await screen.findByRole('dialog');
    expect(dialog.textContent).toContain('The caller is disconnected');
    const confirm = within(dialog).getByRole('button', { name: 'End call' });
    expect(document.activeElement).not.toBe(confirm);
    await user.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    await waitFor(() => { expect(screen.queryByRole('dialog')).toBeNull(); });
  });
  it('ends the call on confirm and goes to wrap-up', async () => {
    const user = userEvent.setup();
    const onWrapUp = vi.fn();
    showLive(onWrapUp);
    await user.click(screen.getByTestId('desk-end-call'));
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'End call' }));
    await waitFor(() => { expect(onWrapUp).toHaveBeenCalledTimes(1); });
  });
  it('keeps the dialog open with the refusal when the call is not this person\'s', async () => {
    const user = userEvent.setup();
    const onWrapUp = vi.fn();
    showLive(onWrapUp, false);
    await user.click(screen.getByTestId('desk-end-call'));
    const dialog = await screen.findByRole('dialog');
    await user.click(within(dialog).getByRole('button', { name: 'End call' }));
    expect((await within(dialog).findByRole('alert')).textContent).toContain('The call was not ended.');
    expect(onWrapUp).not.toHaveBeenCalled();
  });
  it('on a voice call not yet joined is blocked, with its reason', () => {
    setFixtureUser('agent'); resetFixtureDesk(); fixtureAccept('a1b2c3d4e5f6');
    renderWithProviders(<ActiveCall callId="a210" handoff={{ ...voice, state: 'connecting' }} joinVoice={() => Promise.reject(new VoiceError('failed'))} onWrapUp={() => undefined} onHandedBack={() => undefined} />);
    expect(screen.getByTestId('desk-end-call').getAttribute('aria-disabled')).toBe('true');
  });
});

describe('ActiveCall transfer button', () => {
  const showChat = (props: { canTransfer?: boolean; onTransferred?: (name: string | null) => void } = {}) => {
    setFixtureUser('agent'); resetFixtureDesk(); fixtureAccept('b2c3d4e5f6a1');
    return renderWithProviders(<ActiveCall callId="k1c7" handoff={chat} joinVoice={() => Promise.reject(new VoiceError('failed'))} onWrapUp={() => undefined} onHandedBack={() => undefined} {...props} />);
  };
  it('is not there without the permission', () => {
    showChat({ canTransfer: false });
    expect(screen.queryByRole('button', { name: 'Transfer' })).toBeNull();
  });
  it('is blocked, with its reason, until the call is known to be live', () => {
    showChat({ canTransfer: true });
    const button = screen.getByRole('button', { name: 'Transfer' });
    expect(button.getAttribute('aria-disabled')).toBe('true');
    expect(screen.getByText('Checking that the call is live.')).toBeTruthy();
  });
  it('opens the dialog once the call is live, and puts focus back on the button when it closes', async () => {
    const user = userEvent.setup();
    showChat({ canTransfer: true });
    await waitFor(() => { expect(screen.getByRole('button', { name: 'Transfer' }).getAttribute('aria-disabled')).toBeNull(); });
    const button = screen.getByRole('button', { name: 'Transfer' });
    await user.click(button);
    expect(await screen.findByRole('radio', { name: /^Cards/ })).toBeTruthy();
    await user.keyboard('{Escape}');
    await waitFor(() => { expect(document.activeElement).toBe(button); });
  });
  it('hands the new queue name up after a transfer', async () => {
    const user = userEvent.setup();
    const onTransferred = vi.fn();
    showChat({ canTransfer: true, onTransferred });
    await waitFor(() => { expect(screen.getByRole('button', { name: 'Transfer' }).getAttribute('aria-disabled')).toBeNull(); });
    await user.click(screen.getByRole('button', { name: 'Transfer' }));
    await user.click(await screen.findByRole('radio', { name: /^Cards/ }));
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Transfer' }));
    await waitFor(() => { expect(onTransferred).toHaveBeenCalledWith('Cards'); });
  });
  it('on a voice call stays blocked, with its reason, until the audio is joined', async () => {
    setFixtureUser('agent'); resetFixtureDesk(); fixtureAccept('a1b2c3d4e5f6');
    const user = userEvent.setup();
    renderWithProviders(<ActiveCall callId="a210" handoff={{ ...voice, state: 'connecting' }} joinVoice={() => Promise.resolve({ leave: () => Promise.resolve(), setMuted: () => Promise.resolve() })} onWrapUp={() => undefined} onHandedBack={() => undefined} canTransfer />);
    await waitFor(() => { expect(screen.getByText('Join the audio first.')).toBeTruthy(); });
    expect(screen.getByRole('button', { name: 'Transfer' }).getAttribute('aria-disabled')).toBe('true');
    await user.click(screen.getByRole('button', { name: 'Join audio' }));
    await screen.findByText('You are on the call.');
    await waitFor(() => { expect(screen.getByRole('button', { name: 'Transfer' }).getAttribute('aria-disabled')).toBeNull(); });
    await user.click(screen.getByRole('button', { name: 'Leave audio' }));
    await waitFor(() => { expect(screen.getByText('Join the audio first.')).toBeTruthy(); });
  });
  it('on a restored voice call the server already calls live, needs no join', async () => {
    setFixtureUser('agent'); resetFixtureDesk(); fixtureAccept('a1b2c3d4e5f6');
    renderWithProviders(<ActiveCall callId="a210" handoff={{ ...voice, state: 'live' }} joinVoice={() => Promise.reject(new VoiceError('failed'))} onWrapUp={() => undefined} onHandedBack={() => undefined} canTransfer />);
    await waitFor(() => { expect(screen.getByRole('button', { name: 'Transfer' }).getAttribute('aria-disabled')).toBeNull(); });
  });
});
