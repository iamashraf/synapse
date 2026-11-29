import { act } from '@testing-library/react';
import { vi } from 'vitest';
import { FALLBACK_LINES } from '../transport/lines';
import type { CallerTransport, TransportEvent } from '../transport/types';

/** A scripted transport: every method is a spy that resolves, and `emit` plays a transport event into the page. */
export function fakeTransport() {
  const listeners = new Set<(e: TransportEvent) => void>();
  const transport = {
    lines: vi.fn(() => Promise.resolve(FALLBACK_LINES)),
    start: vi.fn(() => Promise.resolve()),
    send: vi.fn(() => Promise.resolve()),
    submitSecret: vi.fn(() => Promise.resolve()),
    speakSecret: vi.fn(() => Promise.resolve()),
    keypad: vi.fn(() => Promise.resolve()),
    switchChannel: vi.fn(() => Promise.resolve()),
    mute: vi.fn(() => Promise.resolve()),
    hangup: vi.fn(() => Promise.resolve()),
    download: vi.fn(() => Promise.resolve(new Blob(['Assistant: hi'], { type: 'text/plain' }))),
    forgetVoice: vi.fn(() => Promise.resolve()),
    feedback: vi.fn(() => Promise.resolve()),
    subscribe: (l: (e: TransportEvent) => void) => {
      listeners.add(l);
      return () => { listeners.delete(l); };
    },
  } satisfies CallerTransport;
  const emit = (...events: TransportEvent[]) => {
    act(() => {
      for (const e of events) listeners.forEach((l) => { l(e); });
    });
  };
  /** Emits `started` the way the real transport does after start() resolves. */
  const open = (channel: 'call' | 'chat' = 'chat') => { emit({ type: 'started', ref: 'ab12cd34', channel }); };
  return { transport, emit, open };
}
