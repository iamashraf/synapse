import { screen, waitFor } from '@testing-library/react';
import { useState } from 'react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { ApiError, request } from '@/api';
import type * as Api from '@/api';
import { renderWithProviders } from '@/test/helpers';
import { MonitorPanel } from './MonitorPanel';
import { messages as m } from './messages';
import type { Joins } from './transport';

vi.mock('@/api', async (orig) => ({ ...(await orig<typeof Api>()), request: vi.fn() }));
const req = vi.mocked(request);

const ok = (mode: 'listen' | 'whisper') => ({ mode, wsUrl: 'ws://lk', listen: 'tok-listen', aside: mode === 'whisper' ? 'tok-aside' : null });
function joins() {
  const listenLeave = vi.fn(() => Promise.resolve());
  const talkLeave = vi.fn(() => Promise.resolve());
  const setTalking = vi.fn(() => Promise.resolve());
  const j: Joins = {
    listen: vi.fn(() => Promise.resolve({ leave: listenLeave })),
    talk: vi.fn(() => Promise.resolve({ leave: talkLeave, setTalking })),
  };
  return { j, listenLeave, talkLeave, setTalking };
}
const show = (j: Joins, ended = false) => renderWithProviders(<MonitorPanel callId="c1" ended={ended} joins={j} />);

describe('MonitorPanel', () => {
  it('listen joins the call room only and never touches the microphone', async () => {
    req.mockReset(); req.mockResolvedValueOnce(ok('listen')).mockResolvedValue(undefined);
    const { j, setTalking } = joins();
    show(j);
    await userEvent.click(screen.getByRole('button', { name: /^Listen in/ }));
    await screen.findByText(m.listening);
    expect(j.listen).toHaveBeenCalledWith('ws://lk', 'tok-listen', expect.any(Function));
    expect(j.talk).not.toHaveBeenCalled();
    expect(setTalking).not.toHaveBeenCalled();
    expect(screen.queryByRole('button', { name: m.talk })).toBeNull();
  });
  it('whisper joins the aside room with the microphone off until Talk', async () => {
    req.mockReset(); req.mockResolvedValueOnce(ok('whisper')).mockResolvedValue(undefined);
    const { j, setTalking } = joins();
    show(j);
    await userEvent.click(screen.getByRole('button', { name: /^Whisper to agent/ }));
    await screen.findByText(m.whispering);
    expect(j.talk).toHaveBeenCalledWith('ws://lk', 'tok-aside', expect.any(Function));
    expect(setTalking).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole('button', { name: m.talk }));
    await screen.findByText(m.talking);
    expect(setTalking).toHaveBeenCalledWith(true);
  });
  it('stop leaves both rooms and tells the server', async () => {
    req.mockReset(); req.mockResolvedValueOnce(ok('whisper')).mockResolvedValue(undefined);
    const { j, listenLeave, talkLeave } = joins();
    show(j);
    await userEvent.click(screen.getByRole('button', { name: /^Whisper to agent/ }));
    await userEvent.click(await screen.findByRole('button', { name: m.stop }));
    expect(listenLeave).toHaveBeenCalled(); expect(talkLeave).toHaveBeenCalled();
    expect(req).toHaveBeenLastCalledWith(expect.objectContaining({ method: 'DELETE' }), expect.anything());
  });
  it('leaves on unmount', async () => {
    req.mockReset(); req.mockResolvedValueOnce(ok('listen')).mockResolvedValue(undefined);
    const { j, listenLeave } = joins();
    const view = show(j);
    await userEvent.click(screen.getByRole('button', { name: /^Listen in/ }));
    await screen.findByText(m.listening);
    view.unmount();
    expect(listenLeave).toHaveBeenCalledTimes(1);
  });
  it('a join that resolves after unmount leaves the room and releases the server slot', async () => {
    req.mockReset(); req.mockResolvedValueOnce(ok('listen')).mockResolvedValue(undefined);
    const { j: base, listenLeave } = joins();
    let release: () => void = () => undefined;
    const j: Joins = { ...base, listen: vi.fn(() => new Promise<{ leave: () => Promise<void> }>((res) => { release = () => { res({ leave: listenLeave }); }; })) };
    const view = show(j);
    await userEvent.click(screen.getByRole('button', { name: /^Listen in/ }));
    await waitFor(() => { expect(j.listen).toHaveBeenCalled(); });
    view.unmount();
    release();
    await waitFor(() => { expect(listenLeave).toHaveBeenCalledTimes(1); });
    expect(req).toHaveBeenLastCalledWith(expect.objectContaining({ method: 'DELETE' }), expect.anything());
  });
  it('a call that ends while the join is in flight leaves the room and never shows Listening', async () => {
    req.mockReset(); req.mockResolvedValueOnce(ok('listen')).mockResolvedValue(undefined);
    const { j: base, listenLeave } = joins();
    let release: () => void = () => undefined;
    const j: Joins = { ...base, listen: vi.fn(() => new Promise<{ leave: () => Promise<void> }>((res) => { release = () => { res({ leave: listenLeave }); }; })) };
    const Harness = () => { const [ended, setEnded] = useState(false); return <><button onClick={() => { setEnded(true); }}>end it</button><MonitorPanel callId="c1" ended={ended} joins={j} /></>; };
    renderWithProviders(<Harness />);
    await userEvent.click(screen.getByRole('button', { name: /^Listen in/ }));
    await waitFor(() => { expect(j.listen).toHaveBeenCalled(); });
    await userEvent.click(screen.getByRole('button', { name: 'end it' }));
    release();
    await waitFor(() => { expect(listenLeave).toHaveBeenCalledTimes(1); });
    expect(screen.queryByText('Listening')).toBeNull();
    expect(req).toHaveBeenLastCalledWith(expect.objectContaining({ method: 'DELETE' }), expect.anything());
  });
  it('renews the lease while active and stops when a renewal is refused', async () => {
    const ticks: (() => void)[] = [];
    const real = globalThis.setInterval;
    const spy = vi.spyOn(globalThis, 'setInterval').mockImplementation(((fn: () => void, ms?: number) => { if (ms === 30_000) { ticks.push(fn); return 0; } return real(fn, ms); }) as unknown as typeof setInterval);
    try {
      req.mockReset(); req.mockResolvedValueOnce(ok('listen')).mockResolvedValue(undefined);
      const { j, listenLeave } = joins();
      show(j);
      await userEvent.click(screen.getByRole('button', { name: /^Listen in/ }));
      await screen.findByText(m.listening);
      expect(ticks).toHaveLength(1);
      ticks[0]?.();
      expect(req).toHaveBeenLastCalledWith(expect.objectContaining({ path: '/api/calls/{id}/monitor/renew' }), expect.anything());
      req.mockReset(); req.mockImplementation((e: { path: string }) => (e.path.endsWith('/renew') ? Promise.reject(new Error('no')) : Promise.resolve(undefined)));
      ticks[0]?.();
      await screen.findByText(m.lapsed);
      expect(listenLeave).toHaveBeenCalled();
    } finally { spy.mockRestore(); }
  });
  it('is disabled with a reason once the call has ended', () => {
    show(joins().j, true);
    expect(screen.getByRole('button', { name: /^Listen in/ })).toHaveProperty('ariaDisabled', 'true');
    expect(screen.getByRole('button', { name: /^Whisper to agent/ })).toHaveProperty('ariaDisabled', 'true');
    expect(screen.getAllByText(m.ended).length).toBeGreaterThan(0);
  });
  it.each([['no_human_agent', 409], ['monitor_busy', 409], ['not_monitorable', 409], ['rate_limited', 429], ['forbidden', 403]] as const)('shows the %s message', async (code, status) => {
    req.mockReset(); req.mockRejectedValueOnce(new ApiError('http', 'x', status, code));
    show(joins().j);
    await userEvent.click(screen.getByRole('button', { name: /^Whisper to agent/ }));
    expect((await screen.findByRole('alert')).textContent).toContain(m.errors[code].title);
  });
  it('a failed join says so and releases the server slot', async () => {
    req.mockReset(); req.mockResolvedValueOnce(ok('listen')).mockResolvedValue(undefined);
    const { j } = joins();
    vi.mocked(j.listen).mockRejectedValueOnce(new Error('x'));
    show(j);
    await userEvent.click(screen.getByRole('button', { name: /^Listen in/ }));
    expect((await screen.findByRole('alert')).textContent).toContain(m.errors.joinFailed.title);
    await waitFor(() => { expect(req).toHaveBeenLastCalledWith(expect.objectContaining({ method: 'DELETE' }), expect.anything()); });
  });
});
