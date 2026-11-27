import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { App } from './App';
import { fakeTransport } from './test/fakeTransport';
import { mapFrame } from './transport/frames';

const setup = () => {
  const fake = fakeTransport();
  render(<App transport={fake.transport} />);
  fake.open('chat');
  return { ...fake, user: userEvent.setup() };
};
const frame = (extra: object) => mapFrame('state', JSON.stringify({ state: 'ai', ...extra })).filter((e) => e.type === 'voice'); // 'ai' also maps to agent left

describe('voice status (server word: the state frame voice_status, set by call-state from the own call customer)', () => {
  it('reads only the three known words from the frame and ignores biometric-looking fields', () => {
    expect(frame({ voice_status: 'enrolled', embedding: [0.1], template: 'x', audio: 'y' })).toEqual([{ type: 'voice', status: 'enrolled' }]);
    expect(frame({ voice_status: 'erased' })).toEqual([]);
    expect(frame({ voice_status: 'declined' })).toEqual([]);
  });
  it('not_enrolled and opted_out show plain text and no erase button; enrolled offers it', () => {
    const { emit } = setup();
    emit({ type: 'voice', status: 'not_enrolled' });
    expect(screen.getByText(/Voice recognition is off/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Forget my voice/ })).not.toBeInTheDocument();
    emit({ type: 'voice', status: 'opted_out' });
    expect(screen.getByText(/Voice recognition is off/)).toBeInTheDocument();
    emit({ type: 'voice', status: 'enrolled' });
    expect(screen.getByRole('button', { name: /Forget my voice/ })).toBeInTheDocument();
    expect(screen.queryByText(/Voice recognition is off/)).not.toBeInTheDocument();
  });
  it('erase needs the confirm, calls only forgetVoice, and shows the result without a reload', async () => {
    const { transport, emit, user } = setup();
    emit({ type: 'verification', tier: 'strong_verified' }, { type: 'voice', status: 'enrolled' });
    await user.click(screen.getByRole('button', { name: /Forget my voice/ }));
    expect(transport.forgetVoice).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: 'Delete my voice' }));
    expect(transport.forgetVoice).toHaveBeenCalledOnce();
    expect(await screen.findByText(/Your voice has been deleted/, { selector: '.grow' })).toBeInTheDocument();
    expect(transport.feedback).not.toHaveBeenCalled();
  });
  it('shows no voice section until the server has said a status (no old always-on button)', () => {
    const { emit } = setup();
    emit({ type: 'verification', tier: 'strong_verified' });
    expect(screen.queryByRole('button', { name: /Forget my voice/ })).not.toBeInTheDocument();
    expect(screen.queryByText(/Voice recognition is off/)).not.toBeInTheDocument();
  });
});
