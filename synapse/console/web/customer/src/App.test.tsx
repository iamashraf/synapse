import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { App } from './App';
import { DL_WINDOW_MIN } from './messages';
import { dump, first, stored } from './test/dom';
import { fakeTransport } from './test/fakeTransport';
import { TransportError } from './transport/types';
import { createFixtureTransport } from './transport/fixtureTransport';
import { recordClip } from './transport/micClip';

vi.mock('./transport/micClip', () => ({ recordClip: vi.fn() }));

const setup = () => {
  const fake = fakeTransport();
  const user = userEvent.setup();
  render(<App transport={fake.transport} />);
  return { ...fake, user };
};
const quiet = () => (['log', 'info', 'warn', 'error', 'debug'] as const).map((m) => vi.spyOn(console, m));

describe('first visit and the call', () => {
  it('lists the lines, needs none chosen beyond the default, and starts one call with the chosen line', async () => {
    const { transport, user, emit } = setup();
    expect(await screen.findAllByRole('radio', { name: /service|line|card|person|chat|product/i })).toHaveLength(5);
    expect(screen.getByRole('status', { name: 'Verification status' })).toHaveTextContent('Not yet verified');
    await user.click(screen.getByRole('radio', { name: /Lost or stolen card/ }));
    await user.click(screen.getByRole('button', { name: 'Call us' }));
    expect(transport.start).toHaveBeenCalledExactlyOnceWith('call', 'lost_card');
    expect(screen.getByText('Waiting for your answer in the browser')).toBeInTheDocument();
    emit({ type: 'started', ref: 'ab12cd34', channel: 'call' }, { type: 'call', state: 'connecting' });
    expect(screen.getByText('Connecting you')).toBeInTheDocument();
    emit({ type: 'call', state: 'live' });
    expect(screen.getByText('On a call')).toBeInTheDocument();
  });
  it('announces state changes in a polite live region', () => {
    const { emit, open } = setup();
    open('call');
    emit({ type: 'call', state: 'connecting' });
    const live = screen.getAllByRole('status').find((el) => el.getAttribute('aria-live') === 'polite' && el.classList.contains('sr'));
    expect(live).toHaveTextContent('Connecting your call');
    emit({ type: 'call', state: 'live' });
    expect(live).toHaveTextContent('Call connected');
  });
  it('mic denied shows the blocked help and Try again asks again', async () => {
    const { transport, emit, open, user } = setup();
    open('call');
    emit({ type: 'mic', status: 'denied' });
    expect(screen.getByRole('alert')).toHaveTextContent('Your microphone is blocked');
    await user.click(screen.getByRole('button', { name: 'Try again' }));
    expect(transport.switchChannel).toHaveBeenCalledWith('call');
    expect(transport.start).not.toHaveBeenCalled();
  });
  it('mute and hang up work from the keyboard-reachable controls, and there is no phone-menu pad', async () => {
    const { transport, emit, open, user } = setup();
    open('call');
    emit({ type: 'call', state: 'live' });
    await user.click(screen.getByRole('button', { name: 'Mute' }));
    expect(transport.mute).toHaveBeenCalledWith(true);
    expect(await screen.findByRole('button', { name: 'Unmute' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.queryByRole('button', { name: 'Keypad' })).toBeNull();
    await user.click(screen.getByRole('button', { name: 'End call' }));
    expect(transport.hangup).toHaveBeenCalledOnce();
  });
  it('hold shows the queue position, then the agent joins, then reconnecting shows the lost-connection notice', () => {
    const { emit, open } = setup();
    open('call');
    emit({ type: 'call', state: 'live' }, { type: 'queue', position: 2, etaMinutes: 1 });
    expect(screen.getByText('You are number 2 in the queue.')).toBeInTheDocument();
    emit({ type: 'agent', state: 'joined', name: 'Sam' });
    expect(screen.getByText('Sam has joined the call', { selector: '.pill' })).toBeInTheDocument();
    emit({ type: 'call', state: 'reconnecting' });
    expect(screen.getByRole('alert')).toHaveTextContent('Connection lost');
  });
  it('after the call ends the feedback form posts a rating and a comment, then says thanks', async () => {
    const { transport, emit, open, user } = setup();
    open('call');
    emit({ type: 'call', state: 'live' }, { type: 'ended' });
    expect(screen.getByText('Call ended', { selector: '.pill' })).toBeInTheDocument();
    await user.click(screen.getByRole('radio', { name: /4.*Very good/ }));
    await user.type(screen.getByLabelText(/Anything we should know/), 'Quick and clear');
    await user.click(screen.getByRole('button', { name: 'Send feedback' }));
    expect(transport.feedback).toHaveBeenCalledExactlyOnceWith(4, 'Quick and clear');
    expect(await screen.findByText('Thank you. Your feedback is sent.')).toBeInTheDocument();
  });
  it('says a person ended the call when the person helping ended it (staff_end)', () => {
    const { emit, open } = setup();
    open('call');
    emit({ type: 'call', state: 'live' }, { type: 'ended' }, { type: 'ended', reason: 'staff_end' });
    expect(screen.getByText('Call ended', { selector: '.pill' })).toBeInTheDocument();
    expect(screen.getByText('The person helping you ended the call.')).toBeInTheDocument();
  });
  it('an end with no reason keeps the plain wording', () => {
    const { emit, open } = setup();
    open('call');
    emit({ type: 'call', state: 'live' }, { type: 'ended' });
    expect(screen.queryByText('The person helping you ended the call.')).toBeNull();
  });
  it('feedback needs a rating before it sends', async () => {
    const { transport, emit, open, user } = setup();
    open('call');
    emit({ type: 'ended' });
    await user.click(screen.getByRole('button', { name: 'Send feedback' }));
    expect(transport.feedback).not.toHaveBeenCalled();
  });
});

describe('dial a number', () => {
  const field = () => screen.getByLabelText('Dial a number (optional)');
  it('is an optional labelled field next to the lines and a blank field keeps the line start', async () => {
    const { transport, user } = setup();
    await screen.findAllByRole('radio');
    expect(field()).toHaveAttribute('placeholder', '+15550100123');
    await user.click(screen.getByRole('button', { name: 'Call us' }));
    expect(transport.start).toHaveBeenCalledExactlyOnceWith('call', 'main');
  });
  it('sends the number instead of the line key and keeps it out of storage', async () => {
    const { transport, user } = setup();
    await screen.findAllByRole('radio');
    await user.type(field(), '+15550100123{Enter}');
    await user.click(screen.getByRole('button', { name: 'Call us' }));
    expect(transport.start).toHaveBeenCalledExactlyOnceWith('call', 'main', '+15550100123');
    expect(stored(localStorage) + stored(sessionStorage)).not.toContain('5550100123');
  });
  it.each(['15550100123', '+0550100123', '+1555', '+1555010012345678', '+1555abc0123', '0800 555 0100'])('refuses %s in the field without calling', async (bad) => {
    const { transport, user } = setup();
    await screen.findAllByRole('radio');
    await user.type(field(), bad);
    await user.click(screen.getByRole('button', { name: 'Call us' }));
    expect(transport.start).not.toHaveBeenCalled();
    expect(field()).toHaveAttribute('aria-invalid', 'true');
    expect(document.getElementById(field().getAttribute('aria-describedby') ?? '')).toHaveTextContent(/international format/);
    await user.clear(field());
    await user.type(field(), '+15550100123');
    expect(field()).toHaveAttribute('aria-invalid', 'false');
  });
  it('a chat started after dialing goes to the dialed number, not the line, and keeps it out of storage', async () => {
    const { transport, user } = setup();
    await screen.findAllByRole('radio');
    await user.type(field(), '+15550100123');
    await user.click(screen.getByRole('tab', { name: /Chat/ }));
    await user.type(screen.getByRole('textbox', { name: /message/i }), 'hello');
    await user.click(first(screen.getAllByRole('button', { name: 'Send' })));
    expect(transport.start).toHaveBeenCalledExactlyOnceWith('chat', 'main', '+15550100123');
    expect(stored(localStorage) + stored(sessionStorage)).not.toContain('5550100123');
  });
  it('a dialed call shows the number it dialed, not the line chosen above', async () => {
    const { user, emit } = setup();
    await screen.findAllByRole('radio');
    await user.type(field(), '+15550100123');
    await user.click(screen.getByRole('button', { name: 'Call us' }));
    emit({ type: 'started', ref: 'ab12cd34', channel: 'call' }, { type: 'call', state: 'connecting' });
    expect(screen.getByText('+15550100123', { selector: '.n' })).toBeInTheDocument();
    expect(screen.queryByText('Customer service', { selector: '.n' })).not.toBeInTheDocument();
  });
  it("the chat tab's Call button calls the number dialed, not the line", async () => {
    const { transport, user } = setup();
    await screen.findAllByRole('radio');
    await user.type(field(), '+15550100123');
    await user.click(screen.getByRole('tab', { name: /Chat/ }));
    await user.click(screen.getByRole('button', { name: 'Call instead' }));
    expect(transport.start).toHaveBeenCalledExactlyOnceWith('call', 'main', '+15550100123');
  });
  it('a chat with a malformed dialed number is refused without starting', async () => {
    const { transport, user } = setup();
    await screen.findAllByRole('radio');
    await user.type(field(), '+1555');
    await user.click(screen.getByRole('tab', { name: /Chat/ }));
    await user.type(screen.getByRole('textbox', { name: /message/i }), 'hello');
    await user.click(first(screen.getAllByRole('button', { name: 'Send' })));
    expect(transport.start).not.toHaveBeenCalled();
  });
  it.each([undefined, '+15550100123'])('a call refused at the per-connection cap says so, never "too fast" (number %s)', async (num) => {
    const { transport, user } = setup();
    transport.start.mockRejectedValueOnce(new TransportError('too_many_calls'));
    await screen.findAllByRole('radio');
    if (num) await user.type(field(), num);
    await user.click(screen.getByRole('button', { name: 'Call us' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Too many calls are open from your connection. End one, then try again.');
  });
  it('an unknown number gets the generic line message and never echoes the number', async () => {
    const { transport, user } = setup();
    transport.start.mockRejectedValueOnce(new TransportError('unavailable'));
    await screen.findAllByRole('radio');
    await user.type(field(), '+15550100999');
    await user.click(screen.getByRole('button', { name: 'Call us' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('That line is not available');
    expect(screen.queryByText('Our systems are down. Call our fixed line instead.')).toBeNull();
    expect(dump()).not.toContain('5550100999');
  });
});

describe('chat', () => {
  it('the first message starts one chat session; the composer keeps text when a send fails', async () => {
    const { transport, user, open } = setup();
    transport.send.mockRejectedValueOnce(new TransportError('rate'));
    transport.start.mockImplementationOnce(() => { open('chat'); return Promise.resolve(); });
    const box = screen.getByLabelText('Message');
    await user.type(box, 'hello there');
    await user.click(first(screen.getAllByRole('button', { name: 'Send' })));
    expect(transport.start).toHaveBeenCalledExactlyOnceWith('chat', 'main');
    open('chat');
    expect(await screen.findByRole('alert')).toHaveTextContent('You are sending messages too fast');
    expect(box).toHaveValue('hello there');
    await user.click(screen.getByRole('button', { name: 'Try again' }));
    await user.click(first(screen.getAllByRole('button', { name: 'Send' })));
    expect(transport.send).toHaveBeenCalledTimes(2);
    expect(transport.start).toHaveBeenCalledTimes(1);
    await waitFor(() => { expect(box).toHaveValue(''); });
  });
  it.each([
    ['too_long', 'That message is too long'],
    ['refused', 'Check it for private details'],
    ['conflict', 'That is not possible right now'],
    ['forbidden', 'Something went wrong'],
  ] as const)('a %s answer shows its own fixed line', async (code, text) => {
    const { transport, user, open } = setup();
    open('chat');
    transport.send.mockRejectedValueOnce(new TransportError(code));
    await user.type(screen.getByLabelText('Message'), 'hi');
    await user.click(first(screen.getAllByRole('button', { name: 'Send' })));
    expect(await screen.findByRole('alert')).toHaveTextContent(text);
  });
  it.each([
    ['refused', 'Message not sent', 'shield', 'Check it for private details such as card numbers'],
    ['rate', 'Too many messages', 'clock', 'You are sending messages too fast'],
    ['too_long', 'Message too long', 'chat', 'That message is too long'],
    ['unavailable', 'We could not reach chat', 'wifi', 'Your message was not sent'],
  ] as const)('a %s send is titled for what happened, with its own icon: a refusal or a limit is not a connection error', async (code, title, icon, text) => {
    const { transport, user, open } = setup();
    open('chat');
    transport.send.mockRejectedValueOnce(new TransportError(code));
    await user.type(screen.getByLabelText('Message'), 'my card is 4929 3847 5566 7788');
    await user.click(first(screen.getAllByRole('button', { name: 'Send' })));
    const alert = await screen.findByRole('alert');
    expect(alert.querySelector('b')?.textContent).toBe(title);
    expect(alert).toHaveTextContent(text);
    expect(alert.querySelector('use')?.getAttribute('href')).toBe(`#i-${icon}`);
    expect(alert.classList.contains('danger')).toBe(code === 'unavailable');
  });
  it('the log is not a live region (a separate one reads finals) and shows the typing row, messages and the inactivity warning', async () => {
    const { emit, open, user } = setup();
    open('chat');
    const log = screen.getByRole('log', { name: 'Chat messages' });
    expect(log).toHaveAttribute('aria-live', 'off');
    emit({ type: 'message', id: 's1', from: 'assistant', text: 'How can I help?' }, { type: 'typing', on: true });
    expect(within(log).getByText('How can I help?')).toBeInTheDocument();
    expect(within(log).getByText('The assistant is typing')).toBeInTheDocument();
    emit({ type: 'idle_warning', on: true });
    expect(screen.getByRole('alert')).toHaveTextContent('Are you still there?');
    await user.click(screen.getByRole('button', { name: 'I am still here' }));
    expect(screen.queryByText('Are you still there?')).not.toBeInTheDocument();
  });
  it('ending the chat asks first, then calls hangup, and a new chat can start', async () => {
    const { transport, emit, open, user } = setup();
    open('chat');
    await user.click(screen.getByRole('button', { name: 'End chat' }));
    expect(screen.getByRole('alert')).toHaveTextContent('End this chat?');
    await user.click(within(screen.getByRole('alert')).getByRole('button', { name: 'End chat' }));
    expect(transport.hangup).toHaveBeenCalledOnce();
    emit({ type: 'ended' });
    expect(screen.getByText('Chat ended')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Start a new chat' }));
    expect(screen.getByLabelText('Message')).toBeInTheDocument();
  });
  it('queue and a person joining show on the chat', () => {
    const { emit, open } = setup();
    open('chat');
    emit({ type: 'queue', position: 2 });
    expect(screen.getByText('You are number 2 in the queue.')).toBeInTheDocument();
    emit({ type: 'agent', state: 'joined', name: 'Sam' });
    expect(within(screen.getByRole('log')).getByText('Sam has joined the chat')).toBeInTheDocument();
    expect(screen.getByText('A person', { selector: '.pill' })).toBeInTheDocument();
  });
  it('a queue with no position shows fixed words, and a person leaving says the assistant is back', () => {
    const { emit, open } = setup();
    open('chat');
    emit({ type: 'queue' });
    expect(screen.getByText('A person will join this chat soon.')).toBeInTheDocument();
    expect(screen.queryByText(/in the queue/)).toBeNull();
    emit({ type: 'agent', state: 'joined', name: 'A colleague' });
    expect(within(screen.getByRole('log')).getByText('A colleague has joined the chat')).toBeInTheDocument();
    emit({ type: 'agent', state: 'left' });
    expect(within(screen.getByRole('log')).getByText('The person has left. The assistant is helping you again.')).toBeInTheDocument();
    expect(screen.getByText('Automated assistant', { selector: '.pill' })).toBeInTheDocument();
  });
});

describe('private fields', () => {
  it('ID, date of birth and code go to submitSecret once, are cleared, and never appear anywhere on the page', async () => {
    const spies = quiet();
    const { transport, emit, open, user } = setup();
    open('chat');
    const secrets = { id: 'C1042', dob: '02 04 1990', code: '482913' } as const;
    for (const kind of ['id', 'dob', 'code'] as const) {
      emit({ type: 'expect', kind });
      const field = screen.getByLabelText(new RegExp({ id: 'Customer ID', dob: 'Date of birth', code: 'One-time code' }[kind]));
      expect(field).toHaveAttribute('type', 'password');
      expect(field).toHaveAttribute('autocomplete', 'off');
      expect(field).toHaveFocus();
      await user.type(field, secrets[kind]);
      expect(dump()).not.toContain(secrets[kind]);
      await user.click(screen.getByRole('button', { name: 'Send' }));
      expect(transport.submitSecret).toHaveBeenLastCalledWith(kind, secrets[kind]);
      expect(field).toHaveValue('');
      emit({ type: 'message', id: `p-${kind}`, from: 'you', text: { id: '[customer ID withheld]', dob: '[date of birth withheld]', code: '[code withheld]' }[kind], secret: true });
    }
    expect(transport.submitSecret).toHaveBeenCalledTimes(3);
    const log = screen.getByRole('log');
    expect(log).toHaveTextContent('[customer ID withheld]');
    expect(log).toHaveTextContent('[date of birth withheld]');
    expect(log).toHaveTextContent('[code withheld]');
    for (const value of Object.values(secrets)) {
      expect(dump()).not.toContain(value);
      expect(document.title + window.location.href).not.toContain(value);
      expect(stored(localStorage)).not.toContain(value);
      expect(stored(sessionStorage)).not.toContain(value);
    }
    for (const spy of spies) expect(spy).not.toHaveBeenCalled();
    expect(transport.send).not.toHaveBeenCalled();
  });
  it('an asked secret can be spoken: Say it records one clip, Stop and send posts it once, nothing is shown', async () => {
    const clip = new Int16Array([1, 2, 3]).buffer;
    const stop = vi.fn(() => Promise.resolve(clip));
    vi.mocked(recordClip).mockResolvedValue({ stop });
    const { transport, emit, open, user } = setup();
    open('chat');
    expect(screen.queryByRole('button', { name: 'Say it' })).not.toBeInTheDocument();
    emit({ type: 'expect', kind: 'id' });
    expect(screen.getByText(/only where no one can hear you/)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Say it' }));
    expect(screen.getByText(/Listening/)).toHaveAttribute('role', 'status');
    await user.click(screen.getByRole('button', { name: 'Stop and send' }));
    expect(transport.speakSecret).toHaveBeenCalledExactlyOnceWith('id', clip);
    expect(transport.submitSecret).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: 'Say it' })).toBeInTheDocument();
  });
  it('a blocked microphone says to type instead and sends nothing', async () => {
    vi.mocked(recordClip).mockRejectedValue(new Error('NotAllowedError'));
    const { transport, emit, open, user } = setup();
    open('chat');
    emit({ type: 'expect', kind: 'dob' });
    await user.click(screen.getByRole('button', { name: 'Say it' }));
    expect(screen.getByRole('alert')).toHaveTextContent('Type your answer instead');
    expect(transport.speakSecret).not.toHaveBeenCalled();
  });
  it('unmounting the field clears the typed value', async () => {
    const { emit, open, user } = setup();
    open('chat');
    emit({ type: 'expect', kind: 'dob' });
    const field = screen.getByLabelText(/Date of birth/);
    await user.type(field, '02041990');
    emit({ type: 'expect', kind: null });
    expect((field as HTMLInputElement).value).toBe('');
  });
  it('a code of the wrong length says "Enter the 6-digit code" and is not sent or counted as a wrong code', async () => {
    const { transport, emit, open, user } = setup();
    open('chat');
    emit({ type: 'expect', kind: 'code' });
    await user.type(screen.getByLabelText(/One-time code/), '123');
    await user.click(screen.getByRole('button', { name: 'Send' }));
    expect(transport.submitSecret).not.toHaveBeenCalled();
    expect(screen.getByRole('alert')).toHaveTextContent('Enter the 6-digit code');
    expect(screen.queryByText(/tries left/)).not.toBeInTheDocument();
  });
  it('a wrong code shows the tries left from the server, and a dead code says so', async () => {
    const { emit, open, user } = setup();
    open('chat');
    emit({ type: 'expect', kind: 'code' });
    await user.type(screen.getByLabelText(/One-time code/), '111111');
    await user.click(screen.getByRole('button', { name: 'Send' }));
    emit({ type: 'secret_error', reason: 'wrong', attemptsLeft: 2 });
    expect(screen.getByRole('alert')).toHaveTextContent('That code is not right. You have 2 tries left.');
    expect(screen.queryByText('Enter the 6-digit code')).not.toBeInTheDocument();
    emit({ type: 'secret_error', reason: 'dead' });
    expect(screen.getByRole('alert')).toHaveTextContent('That code has expired');
  });
  it('the date of birth alone never says the person is confirmed; only the transport verification event does', () => {
    const { emit, open } = setup();
    open('chat');
    emit({ type: 'expect', kind: 'dob' }, { type: 'expect', kind: 'code' });
    expect(screen.queryByText('We have confirmed it is you', { selector: '.pill' })).not.toBeInTheDocument();
    emit({ type: 'verification', tier: 'voice_verified' });
    expect(screen.getByRole('status', { name: 'Verification status' })).toHaveTextContent('Partly verified');
    expect(screen.queryByText('We have confirmed it is you', { selector: '.pill' })).not.toBeInTheDocument();
    emit({ type: 'verification', tier: 'strong_verified' });
    expect(screen.getByRole('status', { name: 'Verification status' })).toHaveTextContent('We have confirmed it is you');
  });
  it('shows the steps while a private field is open', () => {
    const { emit, open } = setup();
    open('chat');
    emit({ type: 'expect', kind: 'dob' });
    const steps = screen.getByRole('list', { name: 'Verification progress' });
    expect(within(steps).getByText(/Date of birth/).closest('li')).toHaveAttribute('aria-current', 'step');
  });
});

describe('PIN keypad', () => {
  it('an agent-opened pad is announced, the Enter PIN button closes it, and a new ask opens it again', async () => {
    const { emit, open, user } = setup();
    open('call');
    emit({ type: 'call', state: 'live' });
    emit({ type: 'expect', kind: 'pin' });
    expect(screen.getByText('The secure PIN keypad is open')).toHaveAttribute('aria-live', 'polite');
    await user.click(screen.getByRole('button', { name: 'Enter PIN' }));
    expect(screen.queryByRole('group', { name: 'Enter your PIN on this keypad' })).toBeNull();
    emit({ type: 'expect', kind: null });
    emit({ type: 'expect', kind: 'pin' });
    expect(screen.getByRole('group', { name: 'Enter your PIN on this keypad' })).toBeInTheDocument();
  });
  it('on a voice call the agent expecting a PIN opens the pad and clearing it closes the pad', () => {
    const { emit, open } = setup();
    open('call');
    emit({ type: 'call', state: 'live' });
    expect(screen.queryByRole('group', { name: 'Enter your PIN on this keypad' })).toBeNull();
    emit({ type: 'expect', kind: 'pin' });
    expect(screen.getByRole('group', { name: 'Enter your PIN on this keypad' })).toBeInTheDocument();
    emit({ type: 'expect', kind: null });
    expect(screen.queryByRole('group', { name: 'Enter your PIN on this keypad' })).toBeNull();
  });
  it('digits go to transport.keypad once, show as dots, are never in the DOM, and the composer is never used', async () => {
    const spies = quiet();
    const { transport, emit, open, user } = setup();
    open('chat');
    emit({ type: 'expect', kind: 'pin' });
    expect(screen.queryByLabelText('Message')).not.toBeInTheDocument();
    const pad = screen.getByRole('group', { name: 'Enter your PIN on this keypad' });
    for (const d of ['4', '8', '2', '1']) await user.click(within(pad).getByRole('button', { name: d }));
    expect(pad.querySelector('output')).toHaveAttribute('aria-label', '4 digits entered');
    expect(pad.querySelector('output')?.textContent).toBe('• • • •');
    await user.type(within(pad).getByLabelText('Customer ID'), 'C1042');
    await user.type(within(pad).getByLabelText('Last 4 digits of your card'), '7788');
    expect(dump()).not.toContain('4821');
    await user.click(within(pad).getByRole('button', { name: 'Send PIN' }));
    expect(transport.keypad).toHaveBeenCalledExactlyOnceWith({ pin: '4821', customerId: 'C1042', cardLast4: '7788' });
    expect(pad.querySelector('output')).toHaveAttribute('aria-label', 'No digits entered');
    expect(within(pad).getByLabelText('Customer ID')).toHaveValue('');
    expect(transport.send).not.toHaveBeenCalled();
    expect(transport.submitSecret).not.toHaveBeenCalled();
    for (const spy of spies) expect(spy).not.toHaveBeenCalled();
  });
  const fillAndSend = async (user: ReturnType<typeof userEvent.setup>, pad: HTMLElement) => {
    for (const d of ['4', '8', '2', '1']) await user.click(within(pad).getByRole('button', { name: d }));
    await user.type(within(pad).getByLabelText('Customer ID'), 'C1042');
    await user.type(within(pad).getByLabelText('Last 4 digits of your card'), '7788');
    await user.click(within(pad).getByRole('button', { name: 'Send PIN' }));
  };
  const padOf = () => screen.getByRole('group', { name: 'Enter your PIN on this keypad' });
  const expectWrong = async () => {
    const alert = await within(padOf()).findByRole('alert');
    expect(alert).toHaveTextContent('That PIN did not match');
    expect(alert).toHaveTextContent('That PIN or card number did not match. Try again, or ask to talk to a person.');
    expect(screen.getAllByRole('alert')).toHaveLength(1);
    expect(document.getElementById(padOf().getAttribute('aria-describedby') ?? '')?.contains(alert)).toBe(true);
    expect(screen.getByLabelText('Customer ID')).toHaveFocus();
    expect(screen.queryByText(/expired|could not reach|could not place/i)).not.toBeInTheDocument();
  };
  it('a wrong PIN in chat keeps the pad open with the message inside it, focus in the first field, twice in a row', async () => {
    const { transport, emit, open, user } = setup();
    transport.keypad.mockRejectedValueOnce(new TransportError('wrong_pin')).mockRejectedValueOnce(new TransportError('wrong_pin'));
    open('chat');
    emit({ type: 'expect', kind: 'pin' });
    await fillAndSend(user, padOf());
    await expectWrong();
    screen.getByRole('button', { name: '1' }).focus();
    await fillAndSend(user, padOf());
    await waitFor(() => { expect(transport.keypad).toHaveBeenCalledTimes(2); });
    await expectWrong();
  });
  it('a wrong PIN on a voice call reopens the pad the caller opened, twice in a row', async () => {
    const { transport, emit, open, user } = setup();
    transport.keypad.mockRejectedValueOnce(new TransportError('wrong_pin')).mockRejectedValueOnce(new TransportError('wrong_pin'));
    open('call');
    emit({ type: 'call', state: 'live' });
    await user.click(screen.getByRole('button', { name: 'Enter PIN' }));
    await fillAndSend(user, padOf());
    await expectWrong();
    screen.getByRole('button', { name: '1' }).focus();
    await fillAndSend(user, padOf());
    await waitFor(() => { expect(transport.keypad).toHaveBeenCalledTimes(2); });
    await expectWrong();
  });
  it('Send PIN does nothing with fewer than 4 digits, and the keypad works from the keyboard', async () => {
    const { transport, emit, open, user } = setup();
    open('chat');
    emit({ type: 'expect', kind: 'pin' });
    const pad = screen.getByRole('group', { name: 'Enter your PIN on this keypad' });
    within(pad).getByRole('button', { name: '1' }).focus();
    await user.keyboard('12');
    expect(pad.querySelector('output')).toHaveAttribute('aria-label', '2 digits entered');
    await user.click(within(pad).getByRole('button', { name: 'Send PIN' }));
    expect(transport.keypad).not.toHaveBeenCalled();
    await user.click(within(pad).getByRole('button', { name: 'Clear' }));
    expect(pad.querySelector('output')).toHaveAttribute('aria-label', 'No digits entered');
  });
  it('an Enter PIN button on a live call opens the secure PIN keypad with no assistant signal, and the PIN goes only to transport.keypad', async () => {
    const { transport, emit, open, user } = setup();
    open('call');
    emit({ type: 'call', state: 'live' });
    expect(screen.queryByRole('group', { name: 'Enter your PIN on this keypad' })).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Enter PIN' }));
    const pad = screen.getByRole('group', { name: 'Enter your PIN on this keypad' });
    for (const d of ['4', '8', '2', '1']) await user.click(within(pad).getByRole('button', { name: d }));
    await user.type(within(pad).getByLabelText('Customer ID'), 'C1042');
    await user.type(within(pad).getByLabelText('Last 4 digits of your card'), '7788');
    expect(dump()).not.toContain('4821');
    await user.click(within(pad).getByRole('button', { name: 'Send PIN' }));
    expect(transport.keypad).toHaveBeenCalledExactlyOnceWith({ pin: '4821', customerId: 'C1042', cardLast4: '7788' });
    expect(transport.send).not.toHaveBeenCalled();
    expect(screen.queryByRole('group', { name: 'Enter your PIN on this keypad' })).not.toBeInTheDocument();
  });
  it('Enter PIN is not offered while on hold, and an open pad closes when the call state changes', async () => {
    const { emit, open, user } = setup();
    open('call');
    emit({ type: 'call', state: 'live' });
    await user.click(screen.getByRole('button', { name: 'Enter PIN' }));
    expect(screen.getByRole('group', { name: 'Enter your PIN on this keypad' })).toBeInTheDocument();
    emit({ type: 'queue', position: 2 });
    expect(screen.queryByRole('group', { name: 'Enter your PIN on this keypad' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Enter PIN' })).not.toBeInTheDocument();
  });
  it('an open PIN pad closes when an agent joins (the call state changes while Controls stays mounted)', async () => {
    const { emit, open, user } = setup();
    open('call');
    emit({ type: 'call', state: 'live' });
    await user.click(screen.getByRole('button', { name: 'Enter PIN' }));
    emit({ type: 'agent', state: 'joined', name: 'Sam' });
    expect(screen.queryByRole('group', { name: 'Enter your PIN on this keypad' })).not.toBeInTheDocument();
  });
  it('a PIN during a call opens the same secure keypad under the call controls', () => {
    const { emit, open } = setup();
    open('call');
    emit({ type: 'call', state: 'live' }, { type: 'expect', kind: 'pin' });
    expect(screen.getByRole('group', { name: 'Enter your PIN on this keypad' })).toBeInTheDocument();
  });
});

describe('switching', () => {
  it('chat to call and back never starts a second session and keeps the thread and the tier', async () => {
    const { transport, emit, open, user } = setup();
    open('chat');
    emit({ type: 'message', id: 's1', from: 'assistant', text: 'Earlier message' }, { type: 'verification', tier: 'strong_verified' });
    await user.click(screen.getByRole('button', { name: 'Call instead' }));
    expect(transport.switchChannel).toHaveBeenCalledWith('call');
    emit({ type: 'switched', to: 'call' }, { type: 'mic', status: 'prompt' }, { type: 'call', state: 'connecting' }, { type: 'call', state: 'live' });
    expect(screen.getByText('Your chat is kept. You will not need to repeat yourself.')).toBeInTheDocument();
    expect(screen.getByRole('status', { name: 'Verification status' })).toHaveTextContent('We have confirmed it is you');
    expect(screen.getByRole('log')).toHaveTextContent('Earlier message');
    await user.click(within(first(screen.getAllByRole('region', { name: 'Call us' }))).getByRole('button', { name: 'Continue in chat' }));
    expect(transport.switchChannel).toHaveBeenLastCalledWith('chat');
    emit({ type: 'switched', to: 'chat' });
    expect(screen.getByRole('log')).toHaveTextContent('You moved from the call to chat');
    expect(transport.start).not.toHaveBeenCalled();
  });
});

describe('transcript download', () => {
  it('saves the blob the transport returns as a .txt file and builds nothing from the page', async () => {
    const create = vi.fn(() => 'blob:x');
    Object.assign(URL, { createObjectURL: create, revokeObjectURL: vi.fn() });
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => undefined);
    const { transport, emit, open, user } = setup();
    open('chat');
    emit({ type: 'message', id: 's1', from: 'assistant', text: 'DISPLAYED ONLY' });
    await user.click(first(screen.getAllByRole('button', { name: 'Download transcript' })));
    expect(transport.download).toHaveBeenCalledOnce();
    await waitFor(() => { expect(click).toHaveBeenCalledOnce(); });
    const blob = (create.mock.calls[0] as unknown as [Blob])[0];
    expect(blob.type).toBe('text/plain');
    expect(await blob.text()).toBe('Assistant: hi');
    expect(await blob.text()).not.toContain('DISPLAYED ONLY');
  });
});

describe('transcript download after the end', () => {
  it('hides the Download button once the 10 minute window has passed (mutant: button always shown)', () => {
    vi.useFakeTimers();
    try {
      const { emit, open } = setup();
      open('chat');
      emit({ type: 'ended' });
      const live = () => screen.queryAllByRole('button', { name: 'Download transcript' }).filter((b) => b.getAttribute('aria-disabled') !== 'true');
      expect(live()).toHaveLength(1);
      act(() => { vi.advanceTimersByTime(DL_WINDOW_MIN * 60_000 - 1000); });
      expect(live()).toHaveLength(1);
      act(() => { vi.advanceTimersByTime(1000); });
      expect(live()).toHaveLength(0);
      expect(screen.getByText('Start a new chat')).toBeInTheDocument();
    } finally { vi.useRealTimers(); }
  });

  it('is offered on the ended screen, calls the transport, and says so when it fails', async () => {
    Object.assign(URL, { createObjectURL: vi.fn(() => 'blob:x'), revokeObjectURL: vi.fn() });
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => undefined);
    const { transport, emit, open, user } = setup();
    open('chat');
    emit({ type: 'ended' });
    expect(screen.getByText('Chat ended')).toBeInTheDocument();
    const dl = screen.getAllByRole('button', { name: 'Download transcript' }).filter((b) => b.getAttribute('aria-disabled') !== 'true');
    expect(dl).toHaveLength(1);
    const [button] = dl as [HTMLElement];
    await user.click(button);
    expect(transport.download).toHaveBeenCalledOnce();
    await waitFor(() => { expect(click).toHaveBeenCalledOnce(); });
    transport.download.mockRejectedValueOnce(new TransportError('unavailable'));
    await user.click(button);
    expect(await screen.findByText('We could not prepare the transcript. Please try again.')).toBeInTheDocument();
  });
});

describe('forget my voice', () => {
  it('is not offered until verified', async () => {
    const { emit, open, user } = setup();
    open('chat');
    emit({ type: 'voice', status: 'enrolled' });
    const button = screen.getByRole('button', { name: /Forget my voice/ });
    expect(button).toHaveAttribute('aria-disabled', 'true');
    await user.click(button);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });
  it('opens a labelled dialog with focus on Cancel, traps Tab, closes on Escape and returns focus', async () => {
    const { emit, open, user } = setup();
    open('chat');
    emit({ type: 'verification', tier: 'strong_verified' }, { type: 'voice', status: 'enrolled' });
    const opener = screen.getByRole('button', { name: /Forget my voice/ });
    await user.click(opener);
    const dialog = screen.getByRole('dialog', { name: 'Delete your voice?' });
    expect(dialog).toHaveAttribute('aria-modal', 'true');
    const cancel = within(dialog).getByRole('button', { name: 'Cancel' });
    const yes = within(dialog).getByRole('button', { name: 'Delete my voice' });
    expect(cancel).toHaveFocus();
    await user.tab();
    expect(yes).toHaveFocus();
    await user.tab();
    expect(cancel).toHaveFocus();
    await user.tab({ shift: true });
    expect(yes).toHaveFocus();
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(opener).toHaveFocus();
  });
  it('shows done only after the server says yes, once, and shows a failure otherwise', async () => {
    const { transport, emit, open, user } = setup();
    open('chat');
    emit({ type: 'verification', tier: 'strong_verified' }, { type: 'voice', status: 'enrolled' });
    let fail: (e: unknown) => void = () => undefined;
    transport.forgetVoice.mockImplementationOnce(() => new Promise<void>((_ok, bad) => { fail = bad; }));
    await user.click(screen.getByRole('button', { name: /Forget my voice/ }));
    await user.click(screen.getByRole('button', { name: 'Delete my voice' }));
    expect(screen.queryByText(/Your voice has been deleted/, { selector: '.grow' })).not.toBeInTheDocument();
    fail(new TransportError('unavailable'));
    expect(await screen.findByText('We could not delete your voice. Please try again.')).toBeInTheDocument();
    expect(screen.getByRole('dialog')).toBeInTheDocument();
    expect(screen.queryByText(/Your voice has been deleted/, { selector: '.grow' })).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Delete my voice' }));
    expect(await screen.findByText(/Your voice has been deleted/, { selector: '.grow' })).toBeInTheDocument();
    expect(transport.forgetVoice).toHaveBeenCalledTimes(2);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });
});

describe('page states', () => {
  it('expired hides the panels, clears the tier, and Start again returns to a fresh page', async () => {
    const { emit, open, user } = setup();
    open('chat');
    emit({ type: 'verification', tier: 'strong_verified' }, { type: 'failed', code: 'expired' });
    expect(screen.getByText('Your session has expired', { selector: 'h2' })).toBeInTheDocument();
    expect(screen.getByText(/ended your session after a period without activity/)).toBeInTheDocument();
    expect(screen.getByRole('status', { name: 'Verification status' })).toHaveTextContent('Not yet verified');
    expect(screen.queryByRole('log')).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Start again' }));
    expect(screen.getByRole('log')).toBeInTheDocument();
  });
  it('unavailable on start shows the fixed line and keeps the number visible', async () => {
    const { transport, user } = setup();
    transport.start.mockRejectedValueOnce(new TransportError('unavailable'));
    await user.click(screen.getByRole('button', { name: 'Call us' }));
    expect(await screen.findByText('We cannot take calls or chats right now')).toBeInTheDocument();
    expect(screen.getAllByRole('link', { name: '0800 555 0100' }).length).toBeGreaterThan(0);
    await user.click(screen.getByRole('button', { name: 'Check again' }));
    expect(screen.queryByText('We cannot take calls or chats right now')).not.toBeInTheDocument();
  });
  it('a network failure with no code is treated as unavailable', async () => {
    const { transport, user } = setup();
    transport.start.mockRejectedValueOnce(new Error('boom: secret detail'));
    await user.click(screen.getByRole('button', { name: 'Call us' }));
    expect(await screen.findByText('We cannot take calls or chats right now')).toBeInTheDocument();
    expect(document.body.textContent).not.toContain('secret detail');
  });
  it('tabs switch with the arrow keys', async () => {
    const { user } = setup();
    screen.getByRole('tab', { name: 'Call us' }).focus();
    await user.keyboard('{ArrowRight}');
    expect(screen.getByRole('tab', { name: 'Chat with us' })).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByRole('tab', { name: 'Chat with us' })).toHaveFocus();
  });
});

describe('the fixture demo path', () => {
  it('plays chat: lost card, ID, date of birth, code, the read-back and a yes (no PIN keypad in a chat)', async () => {
    const fixture = createFixtureTransport({ delay: 0 });
    const user = userEvent.setup();
    render(<App transport={fixture} />);
    await user.type(screen.getByLabelText('Message'), 'I lost my debit card');
    await user.click(first(screen.getAllByRole('button', { name: 'Send' })));
    for (const [label, value] of [['Customer ID', 'C1042'], ['Date of birth', '02041990'], ['One-time code', '482913']] as const) {
      const field = await screen.findByLabelText(new RegExp(label));
      await waitFor(() => { expect(field).toHaveFocus(); });
      await user.type(field, value);
      await user.click(screen.getByRole('button', { name: 'Send' }));
    }
    expect(await screen.findByText('I will freeze your debit card ending 1111. Shall I go ahead?')).toBeInTheDocument();
    expect(screen.queryByRole('group', { name: 'Enter your PIN on this keypad' })).toBeNull();
    await user.type(screen.getByLabelText('Message'), 'yes');
    await user.click(first(screen.getAllByRole('button', { name: 'Send' })));
    expect(await within(screen.getByRole('log')).findByText(/Your card is blocked/)).toBeInTheDocument();
    expect(screen.getByRole('status', { name: 'Verification status' })).toHaveTextContent('We have confirmed it is you');
    expect(document.body.textContent).toContain('[date of birth withheld]');
    expect(dump()).not.toMatch(/C1042|02041990|482913/);
  });
});
