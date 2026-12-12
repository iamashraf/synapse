import { fireEvent, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { setTransport, type AcceptHandoff, type Transport } from '@/api';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderWithProviders } from '@/test/helpers';
import { ActiveCall } from './ActiveCall';
import { ASIDE_POLL_MS } from './queries';
import { messages } from './messages';
import type { JoinAside } from './voice';

const voice: AcceptHandoff = { eid: 'a1b2c3d4e5f6', state: 'accepted', room: 'call-a210', identity: 'agent-human-ava', kind: 'voice', token: 't', wsUrl: 'ws://call.localhost:9980' };
const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } });

afterEach(() => { vi.useRealTimers(); });

describe('desk whisper', () => {
  it('joins the aside room listen-only when a token appears and leaves when it goes', async () => {
    let answer: unknown = { aside: null };
    const transport: Transport = (request) => (new URL(request.url, 'http://x.invalid').pathname === '/api/agent/aside' ? Promise.resolve(json(answer)) : fixtureTransport(request));
    setTransport(transport);
    const leave = vi.fn(() => Promise.resolve());
    const join = vi.fn<JoinAside>(() => Promise.resolve({ leave }));
    renderWithProviders(<ActiveCall callId="a210" handoff={voice} joinVoice={() => Promise.reject(new Error('x'))} joinAside={join} onWrapUp={() => undefined} onHandedBack={() => undefined} />);
    expect(ASIDE_POLL_MS).toBeGreaterThan(0);
    await new Promise((r) => setTimeout(r, 50));
    expect(join).not.toHaveBeenCalled();
    answer = { aside: { token: 'aside-tok', ws_url: 'ws://lk' } };
    await waitFor(() => { expect(join).toHaveBeenCalledWith('ws://lk', 'aside-tok', expect.any(Function)); }, { timeout: ASIDE_POLL_MS + 3000 });
    await screen.findByText(messages.call.whispering);
    answer = { aside: null };
    await waitFor(() => { expect(leave).toHaveBeenCalled(); }, { timeout: ASIDE_POLL_MS + 3000 });
    expect(screen.queryByText(messages.call.whispering)).toBeNull();
  }, 20000);

  it('says so, with a rejoin, when the whisper audio cannot be joined, instead of claiming a supervisor is whispering', async () => {
    setTransport((request) => (new URL(request.url, 'http://x.invalid').pathname === '/api/agent/aside' ? Promise.resolve(json({ aside: { token: 'aside-tok', ws_url: 'ws://lk' } })) : fixtureTransport(request)));
    const leave = vi.fn(() => Promise.resolve());
    const join = vi.fn<JoinAside>().mockRejectedValueOnce(new Error('no')).mockResolvedValue({ leave });
    renderWithProviders(<ActiveCall callId="a210" handoff={voice} joinVoice={() => Promise.reject(new Error('x'))} joinAside={join} onWrapUp={() => undefined} onHandedBack={() => undefined} />);
    await screen.findByText(messages.call.whisperLost.title, undefined, { timeout: ASIDE_POLL_MS + 3000 });
    expect(screen.queryByText(messages.call.whispering)).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: messages.call.whisperLost.rejoin }));
    await screen.findByText(messages.call.whispering);
    expect(join).toHaveBeenCalledTimes(2);
  }, 20000);
});
