/** Plays the demo path with no gateway. Built only under VITE_FIXTURES; the production build drops this module. */
import { FALLBACK_LINES } from './lines';
import { TransportError, type CallerTransport, type DemoPhone, type From, type SecretKind, type TransportEvent } from './types';

/** The code the fixture phone shows and the fixture accepts. */
export const FIXTURE_CODE = '482913';
export const fixtureDemoPhone: DemoPhone = { read: () => Promise.resolve({ code: FIXTURE_CODE, contactLast2: '42' }) };

const PLACEHOLDERS: Record<SecretKind, string> = { id: '[customer ID withheld]', dob: '[date of birth withheld]', code: '[code withheld]' };
const SAY = {
  greet: 'Hello. I am the Synapse Bank automated assistant. I can help with cards, balances and a lost or stolen card. What do you need?',
  callGreet: 'Hello, this is the Synapse Bank automated assistant. How can I help?',
  askId: 'I am sorry to hear that. First I need to confirm it is you. What is your customer ID?',
  askDob: 'Thank you. What is your date of birth?',
  askCode: 'We have sent a code by text message to your phone ending 42. Type the 6 digits here.',
  ok: 'Thank you. We have confirmed it is you.',
  pin: 'To block the card I need your PIN. Do not type it here. Use the secure keypad.',
  readback: 'I will freeze your debit card ending 1111. Shall I go ahead?',
  blocked: 'Thank you. Your card is blocked and a new one is on its way.',
  handoff: 'I will pass you to a person now. They will see this chat, so you will not need to repeat yourself.',
  agent: 'Hello, this is Sam. I can see you want to block a lost debit card. Which card is it?',
  other: 'I can help with cards, balances and a lost or stolen card. What do you need?',
};

export function createFixtureTransport({ delay = 400 }: { delay?: number } = {}): CallerTransport {
  const listeners = new Set<(event: TransportEvent) => void>();
  const log: string[] = ['Synapse Bank chat transcript', ''];
  let started = false;
  let ids = 0;
  let wrongTries = 0;
  let readback = false; // a chat has no keypad: after the code the agent reads the freeze back and waits for a yes
  const emit = (event: TransportEvent) => {
    listeners.forEach((l) => { l(event); });
  };
  const later = (fn: () => void, n = 1) => { setTimeout(fn, delay * n); };
  const say = (from: From, text: string, secret = false) => {
    ids += 1;
    log.push(`${from === 'you' ? 'You' : from === 'agent' ? 'Sam, a person' : 'Automated assistant'}: ${text}`);
    emit({ type: 'message', id: `f${String(ids)}`, from, text, ...(secret ? { secret } : {}) });
  };
  const assistant = (text: string, then?: () => void) => {
    emit({ type: 'typing', on: true });
    later(() => {
      emit({ type: 'typing', on: false });
      say('assistant', text);
      then?.();
    });
  };
  const goLive = () => {
    emit({ type: 'mic', status: 'prompt' });
    later(() => { emit({ type: 'call', state: 'connecting' }); }, 1);
    later(() => { emit({ type: 'call', state: 'live' }); }, 2);
  };

  return {
    lines: () => Promise.resolve(FALLBACK_LINES),
    start(channel) {
      if (started) return Promise.reject(new Error('the fixture session is already started'));
      started = true;
      emit({ type: 'started', ref: 'f1xture0', channel });
      if (channel === 'chat') assistant(SAY.greet);
      else {
        goLive();
        later(() => { say('assistant', SAY.callGreet); }, 3);
        later(() => { emit({ type: 'verification', tier: 'voice_verified' }); }, 4);
        later(() => { say('assistant', SAY.pin); emit({ type: 'expect', kind: 'pin' }); }, 5); // the agent's synapse.expect attribute, as a voice call sends it
      }
      return Promise.resolve();
    },
    send(text) {
      if (/\d{12}/.test(text.replace(/[\s-]/g, ''))) return Promise.reject(new TransportError('refused')); // a card number: the gateway refuses it unsent
      if (/^offline$/i.test(text.trim())) return Promise.reject(new TransportError('unavailable')); // shows the connection error
      say('you', text);
      if (readback && /^\s*yes\b/i.test(text)) {
        readback = false;
        assistant(SAY.blocked);
      } else if (/person|human|agent/i.test(text)) {
        assistant(SAY.handoff, () => {
          emit({ type: 'queue', position: 2, etaMinutes: 1 });
          later(() => {
            emit({ type: 'agent', state: 'joined', name: 'Sam' });
            say('agent', SAY.agent);
          }, 3);
        });
      } else if (/lost|stolen|card/i.test(text)) {
        assistant(SAY.askId, () => { emit({ type: 'expect', kind: 'id' }); });
      } else assistant(SAY.other);
      return Promise.resolve();
    },
    submitSecret(kind, value) {
      say('you', PLACEHOLDERS[kind], true);
      if (kind === 'id') assistant(SAY.askDob, () => { emit({ type: 'expect', kind: 'dob' }); });
      else if (kind === 'dob') assistant(SAY.askCode, () => { emit({ type: 'expect', kind: 'code' }); });
      else if (value === FIXTURE_CODE) {
        emit({ type: 'verification', tier: 'strong_verified' });
        emit({ type: 'expect', kind: null });
        assistant(SAY.ok, () => {
          say('assistant', SAY.readback);
          readback = true;
        });
      } else {
        wrongTries += 1;
        emit(wrongTries >= 3 ? { type: 'secret_error', reason: 'dead' } : { type: 'secret_error', reason: 'wrong', attemptsLeft: 3 - wrongTries });
      }
      return Promise.resolve();
    },
    speakSecret(kind) {
      return this.submitSecret(kind, kind === 'code' ? FIXTURE_CODE : 'spoken'); // the fixture hears every spoken answer as right
    },
    keypad() {
      emit({ type: 'expect', kind: null });
      assistant(SAY.blocked);
      return Promise.resolve();
    },
    switchChannel(to) {
      emit({ type: 'switched', to });
      if (to === 'call') goLive();
      return Promise.resolve();
    },
    mute: () => Promise.resolve(),
    hangup() {
      started = false;
      wrongTries = 0;
      emit({ type: 'ended' });
      return Promise.resolve();
    },
    download: () => Promise.resolve(new Blob([log.join('\n')], { type: 'text/plain' })),
    forgetVoice: () => Promise.resolve(),
    feedback: () => Promise.resolve(),
    subscribe(listener) {
      listeners.add(listener);
      return () => { listeners.delete(listener); };
    },
  };
}
