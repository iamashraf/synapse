import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it } from 'vitest';
import { App } from './App';
import { fakeTransport } from './test/fakeTransport';

const setup = () => {
  const fake = fakeTransport();
  render(<App transport={fake.transport} />);
  return { ...fake, user: userEvent.setup() };
};
const live = (f: ReturnType<typeof setup>) => {
  f.open('call');
  f.emit({ type: 'call', state: 'live' });
};
const described = (el: HTMLElement) => (el.getAttribute('aria-describedby') ?? '').split(' ').map((id) => document.getElementById(id)?.textContent ?? '').join(' ');
const stubDevices = (devices: { kind: string; label: string; deviceId: string }[] | undefined) => {
  Object.defineProperty(navigator, 'mediaDevices', {
    configurable: true,
    value: devices ? { enumerateDevices: () => Promise.resolve(devices) } : undefined,
  });
};
afterEach(() => { stubDevices(undefined); });

describe('call panel device facts', () => {
  it('shows the device names the browser reports and the transport connection state', async () => {
    stubDevices([
      { kind: 'audioinput', label: 'Jabra Headset', deviceId: 'default' },
      { kind: 'audiooutput', label: 'Jabra Headset Speaker', deviceId: 'default' },
    ]);
    live(setup());
    expect(await screen.findByText('Jabra Headset')).toBeInTheDocument();
    expect(screen.getByText('Jabra Headset Speaker')).toBeInTheDocument();
    expect(screen.getByText('Connected')).toBeInTheDocument();
  });
  it('says plainly when the browser gives no name, and never claims to hear the caller', () => {
    stubDevices(undefined);
    live(setup());
    expect(screen.getByText('Allowed')).toBeInTheDocument();
    expect(screen.queryByText('Speaker')).not.toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/Built-in microphone|Default speaker|hear you/);
  });
  it('shows muted truthfully', async () => {
    const f = setup();
    live(f);
    await f.user.click(screen.getByRole('button', { name: 'Mute' }));
    expect(await screen.findByText('You are muted')).toBeInTheDocument();
  });
});

describe('empty chat', () => {
  it('shows a short prompt instead of a blank log, which goes once a message arrives', () => {
    const f = setup();
    f.open('chat');
    const log = screen.getByRole('log');
    expect(log).toHaveTextContent('Choose a topic below or type your question.');
    expect(log.classList.contains('empty')).toBe(true);
    f.emit({ type: 'message', id: 'm1', from: 'assistant', text: 'Hello' });
    expect(log).not.toHaveTextContent('Choose a topic below');
    expect(log.classList.contains('empty')).toBe(false);
  });
});

describe('feedback form honesty', () => {
  const ended = () => {
    const f = setup();
    f.open('call');
    f.emit({ type: 'ended' });
    return f;
  };
  it('warns that the text is stored', () => {
    ended();
    const box = screen.getByLabelText(/Anything we should know/);
    expect(described(box)).toMatch(/saved.*Do not include.*account numbers/i);
  });
  it('explains why Send is disabled and, on a click, says so and focuses the first rating', async () => {
    const f = ended();
    const send = screen.getByRole('button', { name: 'Send feedback' });
    expect(described(send)).toBe('Choose a rating to send your feedback.');
    await f.user.click(send);
    expect(f.transport.feedback).not.toHaveBeenCalled();
    expect(screen.getByRole('alert')).toHaveTextContent('Choose a rating first');
    expect(screen.getAllByRole('radio', { name: /Poor/ })[0]).toHaveFocus();
    await f.user.click(screen.getByRole('radio', { name: /Good/ }));
    await waitFor(() => { expect(screen.queryByRole('alert')).toBeNull(); });
    expect(described(send)).toBe('');
  });
});
