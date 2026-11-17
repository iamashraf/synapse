import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import type { AcceptHandoff } from '@/api';
import { renderWithProviders } from '@/test/helpers';
import { ActiveCall } from './ActiveCall';
import { VoiceError, type JoinVoice } from './voice';

const voice: AcceptHandoff = { eid: 'a1b2c3d4e5f6', state: 'accepted', room: 'call-a210', identity: 'agent-human-ava', kind: 'voice', token: 'fixture-token', wsUrl: 'ws://call.localhost:9980' };
const chat: AcceptHandoff = { eid: 'b2c3d4e5f6a1', state: 'accepted', room: 'call-k1c7', identity: 'agent-human-ava', kind: 'chat', history: [{ seq: 1, role: 'caller', text: 'hello <b>x</b>', ts: '2026-11-14T10:00:00Z' }], historyDropped: 2 };

const show = (handoff: AcceptHandoff, callId: string, joinVoice: JoinVoice) => renderWithProviders(<ActiveCall callId={callId} handoff={handoff} joinVoice={joinVoice} onWrapUp={() => undefined} />);

describe('ActiveCall voice', () => {
  it('joins with the server url and the token, then can leave', async () => {
    const leave = vi.fn(() => Promise.resolve());
    const join = vi.fn<JoinVoice>(() => Promise.resolve({ leave }));
    show(voice, 'a210', join);
    await userEvent.click(screen.getByRole('button', { name: 'Join audio' }));
    await screen.findByText('You are on the call.');
    expect(join).toHaveBeenCalledWith('ws://call.localhost:9980', 'fixture-token');
    await userEvent.click(screen.getByRole('button', { name: 'Leave audio' }));
    await waitFor(() => { expect(leave).toHaveBeenCalled(); });
    await screen.findByRole('button', { name: 'Join audio' });
  });
  it.each([
    ['not_wired', 'Audio cannot be joined from this build.'],
    ['denied', 'The microphone was blocked.'],
    ['failed', 'Audio did not connect.'],
  ] as const)('shows the %s refusal as an alert', async (reason, title) => {
    show(voice, 'a210', () => Promise.reject(new VoiceError(reason)));
    await userEvent.click(screen.getByRole('button', { name: 'Join audio' }));
    expect((await screen.findByRole('alert')).textContent).toContain(title);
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
