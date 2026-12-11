import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Offer } from '@/api';
import { askForAttention, useOfferAlert } from './offerAlert';

const started = vi.fn();
let state = 'running';
class FakeAudio {
  currentTime = 0; destination = {};
  get state() { return state; }
  resume = vi.fn(() => Promise.resolve());
  createGain() { return { gain: { setValueAtTime: vi.fn(), exponentialRampToValueAtTime: vi.fn() }, connect: (n: unknown) => n }; }
  createOscillator() { return { frequency: { value: 0 }, connect: (n: unknown) => n, start: started, stop: vi.fn() }; }
}
const notify = vi.fn();
const offer = (eid: string) => ({ eid }) as Offer;

function fakeNotification(permission: string) {
  const N = Object.assign(function (this: unknown, ...args: unknown[]) { notify(...args); }, { permission, requestPermission: vi.fn(() => Promise.resolve('granted')) });
  vi.stubGlobal('Notification', N);
  return N;
}

beforeEach(() => { vi.useFakeTimers(); state = 'running'; started.mockClear(); notify.mockClear(); document.title = 'Console'; vi.stubGlobal('AudioContext', FakeAudio); });
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); });

describe('useOfferAlert', () => {
  it('beeps, notifies without personal values and flashes the title until the offer is gone', () => {
    fakeNotification('granted');
    const { rerender } = renderHook(({ o }) => useOfferAlert(o, true), { initialProps: { o: [] as Offer[] | undefined } });
    expect(started).not.toHaveBeenCalled();
    rerender({ o: [offer('e1')] });
    expect(started).toHaveBeenCalledOnce();
    expect(notify).toHaveBeenCalledWith('A call is waiting', { tag: 'synapse-offer' });
    expect(document.title).toBe('Call offered');
    act(() => { vi.advanceTimersByTime(1000); });
    expect(document.title).toBe('Console');
    act(() => { vi.advanceTimersByTime(1000); });
    expect(document.title).toBe('Call offered');
    rerender({ o: [offer('e1')] });
    expect(started).toHaveBeenCalledOnce();
    rerender({ o: [] });
    expect(document.title).toBe('Console');
  });

  it('is silent with sound off, and does not notify without permission', () => {
    fakeNotification('denied');
    renderHook(() => useOfferAlert([offer('e1')], false));
    expect(started).not.toHaveBeenCalled();
    expect(notify).not.toHaveBeenCalled();
  });

  it('shows the blocked hint when the browser refuses audio, then clears it', async () => {
    fakeNotification('default');
    state = 'suspended';
    const { result } = renderHook(() => useOfferAlert([offer('e1')], true));
    expect(result.current.blocked).toBe(true);
    state = 'running';
    await act(async () => { result.current.enable(); await Promise.resolve(); });
    expect(result.current.blocked).toBe(false);
  });

  it('asks for notification permission only when called (going Ready)', () => {
    const N = fakeNotification('default');
    expect(N.requestPermission).not.toHaveBeenCalled();
    askForAttention();
    expect(N.requestPermission).toHaveBeenCalledOnce();
  });
});
