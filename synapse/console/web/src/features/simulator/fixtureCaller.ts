import { messages } from './messages';
import type { CallerEvent, CallerMessage, CallerTransport, Sender } from './callerTransport';

/** Fake values the fixture accepts. Made up; no real customer has them. */
export const fixtureCredentials = { pin: '1234', last4: '4321', code: '123456' } as const;
const PERSON_WORDS = /\b(person|human|agent)\b/i;

/** Scripted AI, and a person who joins after a keyword. `delay` is the pause between beats in ms. */
export function createFixtureCaller({ delay = 400 }: { readonly delay?: number } = {}): CallerTransport {
  const listeners = new Set<(event: CallerEvent) => void>();
  let seq = 0;
  let ended = false;
  const timers = new Set<ReturnType<typeof setTimeout>>();

  const emit = (event: CallerEvent) => { if (!ended) listeners.forEach((l) => { l(event); }); };
  const later = (ms: number, fn: () => void) => {
    const t = setTimeout(() => { timers.delete(t); fn(); }, ms);
    timers.add(t);
  };
  const say = (from: Sender, text: string) => {
    const message: CallerMessage = { id: `f${String(++seq)}`, from, text, at: Date.now() };
    emit({ type: 'message', message });
  };

  return {
    callers: () => Promise.resolve([messages.customers.marta, messages.customers.daniel]),
    create: () => new Promise((resolve) => {
      emit({ type: 'progress', step: 1 });
      later(delay, () => {
        resolve({ ref: 'e-1234' });
        later(delay, () => { say('ai', 'Hello, you are through to Synapse Bank. How can I help you today?'); });
      });
    }),
    send: (text) => {
      emit({ type: 'typing', on: true });
      later(delay, () => {
        emit({ type: 'typing', on: false });
        if (PERSON_WORDS.test(text)) {
          say('ai', 'I am passing you to a person.');
          later(delay, () => {
            emit({ type: 'personJoined', at: Date.now() });
            say('person', 'Hello, I am here to help. What do you need?');
          });
        } else {
          say('ai', 'I can help with a lost or stolen card. First I need to check who you are.');
        }
      });
      return Promise.resolve();
    },
    switchToCall: () => new Promise((resolve) => {
      later(delay, resolve);
    }),
    verify: ({ pin, card_last4: last4, dob, code }) =>
      new Promise((resolve) => {
        if (dob !== undefined) { later(delay, () => { resolve({ ok: false, codeSent: true }); }); return; }
        if (code !== undefined) { later(delay, () => { resolve({ ok: code === fixtureCredentials.code }); }); return; }
        later(delay, () => { resolve({ ok: (pin === undefined || pin === fixtureCredentials.pin) && (last4 === undefined || last4 === fixtureCredentials.last4) }); });
      }),
    identity: () => Promise.resolve({ card_last4: fixtureCredentials.last4 }),
    mute: () => Promise.resolve(),
    hangup: () => {
      emit({ type: 'ended', reason: 'hangup' });
      ended = true;
      timers.forEach(clearTimeout);
      return Promise.resolve();
    },
    subscribe: (listener) => { listeners.add(listener); return () => { listeners.delete(listener); }; },
  };
}
