import { describe, expect, it } from 'vitest';
import { initial, reduce, type Action, type State } from './machine';
import type { TransportEvent } from '../transport/types';

const run = (...actions: Action[]): State => actions.reduce(reduce, initial);
const started = (channel: 'call' | 'chat' = 'chat'): Action => ({ type: 'started', ref: 'ab12cd34', channel });
const say = (id: string, from: 'assistant' | 'you', text: string): Action => ({ type: 'message', id, from, text });

describe('call phases', () => {
  it('walks first -> perm -> connecting -> live -> hold -> agent -> reconnecting -> ended', () => {
    let s = run({ type: 'call_requested' });
    expect(s.call).toBe('perm');
    const steps: Action[] = [started('call'), { type: 'mic', status: 'prompt' }, { type: 'call', state: 'connecting' }];
    s = steps.reduce(reduce, s);
    expect(s.call).toBe('connecting');
    s = reduce(s, { type: 'call', state: 'live' });
    expect(s.call).toBe('live');
    s = reduce(s, { type: 'queue', position: 2, etaMinutes: 1 });
    expect(s.call).toBe('hold');
    expect(s.queue).toEqual({ position: 2, etaMinutes: 1 });
    s = reduce(s, { type: 'agent', state: 'joined', name: 'Sam' });
    expect(s.call).toBe('agent');
    expect(s.agent).toBe('Sam');
    s = reduce(s, { type: 'call', state: 'reconnecting' });
    expect(s.call).toBe('recon');
    s = reduce(s, { type: 'call', state: 'live' });
    expect(s.call).toBe('agent'); // the face before the drop comes back
    s = reduce(s, { type: 'ended' });
    expect(s.call).toBe('ended');
  });
  it('mic denied shows the denied state and Try again restarts the prompt', () => {
    const s = run({ type: 'call_requested' }, started('call'), { type: 'mic', status: 'denied' });
    expect(s.call).toBe('denied');
    expect(reduce(s, { type: 'call_requested' }).call).toBe('perm');
  });
  it('the timer only runs while on a live call', () => {
    const live = run(started('call'), { type: 'call', state: 'live' }, { type: 'tick' }, { type: 'tick' });
    expect(live.seconds).toBe(2);
    expect(reduce({ ...live, call: 'recon' }, { type: 'tick' }).seconds).toBe(2);
  });
  it('a person ending the call is kept whichever end event comes first, and a new session forgets it', () => {
    const staff: Action = { type: 'ended', reason: 'staff_end' };
    expect(run(started('call'), staff, { type: 'ended' }).endedBy).toBe('staff'); // the room closing after the stream's frame
    expect(run(started('call'), { type: 'ended' }, staff).endedBy).toBe('staff'); // the stream's frame after the room closed
    expect(run(started('call'), { type: 'ended' }).endedBy).toBeNull();
    expect(run(started('call'), staff, { type: 'new_session' }).endedBy).toBeNull();
  });
  it('feedback is sent once the call ended', () => {
    const s = run(started('call'), { type: 'ended' }, { type: 'feedback_sent' });
    expect(s.feedback).toBe('sent');
  });
});

describe('chat phases', () => {
  it('follows the expect event through id, dob, code, pin and back to none', () => {
    const kinds = ['id', 'dob', 'code', 'pin', null] as const;
    let s = run(started());
    for (const kind of kinds) {
      s = reduce(s, { type: 'expect', kind });
      expect(s.expect).toBe(kind);
    }
  });
  it('a queue with no position, a person joining and leaving, a transfer and a timed-out queue', () => {
    let s = run(started(), { type: 'queue' });
    expect(s.queue).toEqual({});
    s = reduce(s, { type: 'agent', state: 'joined', name: 'A colleague' });
    expect([s.queue, s.agent]).toEqual([null, 'A colleague']);
    s = reduce(s, { type: 'queue' }); // a transfer: nobody is with the customer while the next queue waits
    expect([s.queue, s.agent]).toEqual([{}, null]);
    s = reduce(s, { type: 'agent', state: 'joined', name: 'A colleague' });
    s = reduce(s, { type: 'agent', state: 'left' });
    expect([s.queue, s.agent]).toEqual([null, null]);
    expect(s.items.at(-1)).toMatchObject({ from: 'system', text: 'The person has left. The assistant is helping you again.' });
    const n = s.items.length;
    s = reduce(s, { type: 'agent', state: 'left' }); // a reconnect sends the state again: no second line
    expect(s.items).toHaveLength(n);
    s = reduce(reduce(s, { type: 'queue' }), { type: 'agent', state: 'left' }); // the wait timed out: the banner goes, no line
    expect([s.queue, s.items.length]).toEqual([null, n]);
  });
  it('typing, queue, agent joined, warn and error each set and clear', () => {
    let s = run(started(), { type: 'typing', on: true });
    expect(s.typing).toBe(true);
    s = reduce(s, { type: 'typing', on: false });
    expect(s.typing).toBe(false);
    s = reduce(s, { type: 'queue', position: 2 });
    expect(s.queue?.position).toBe(2);
    s = reduce(s, { type: 'agent', state: 'joined', name: 'Sam' });
    expect(s.queue).toBeNull();
    expect(s.items.at(-1)).toMatchObject({ from: 'system', text: 'Sam has joined the chat' });
    s = reduce(s, { type: 'idle_warning', on: true });
    expect(s.warn).toBe(true);
    s = reduce(s, { type: 'dismiss_warn' });
    expect(s.warn).toBe(false);
    s = reduce(s, { type: 'failed', code: 'rate' });
    expect(s.error).toBe('rate');
    expect(reduce(s, { type: 'dismiss_error' }).error).toBeNull();
  });
  it('a chat ends: chatEnded is set and later session events are ignored', () => {
    const s = run(started(), say('1', 'assistant', 'hi'), { type: 'ended' }, say('2', 'assistant', 'late'), { type: 'typing', on: true });
    expect(s.chatEnded).toBe(true);
    expect(s.items).toHaveLength(1);
    expect(s.typing).toBe(false);
  });
  it('wrong and dead code notes come from the transport and clear on the next expect', () => {
    let s = run(started(), { type: 'expect', kind: 'code' }, { type: 'secret_error', reason: 'wrong', attemptsLeft: 2 });
    expect(s.secretNote).toEqual({ reason: 'wrong', attemptsLeft: 2 });
    s = reduce(s, { type: 'secret_error', reason: 'dead' });
    expect(s.secretNote).toEqual({ reason: 'dead' });
    expect(reduce(s, { type: 'expect', kind: 'pin' }).secretNote).toBeNull();
  });
  it('a repeated agent joined frame (a resumed stream) adds no second line', () => {
    const s = run(started(), { type: 'agent', state: 'joined', name: 'Sam' }, { type: 'agent', state: 'joined', name: 'Sam' });
    expect(s.items.filter((i) => i.from === 'system')).toHaveLength(1);
  });
  it('drops a repeated message id (a replayed stream)', () => {
    expect(run(started(), say('1', 'assistant', 'hi'), say('1', 'assistant', 'hi')).items).toHaveLength(1);
  });
});

describe('illegal transitions are ignored', () => {
  it.each<TransportEvent>([
    { type: 'call', state: 'live' },
    { type: 'queue', position: 1 },
    { type: 'agent', state: 'joined', name: 'Sam' },
    { type: 'message', id: '1', from: 'assistant', text: 'x' },
    { type: 'verification', tier: 'strong_verified' },
    { type: 'expect', kind: 'id' },
    { type: 'ended' },
  ])('%o before a session starts changes nothing', (event) => {
    expect(reduce(initial, event)).toEqual(initial);
  });
  it('a second started event does not replace the session', () => {
    const s = run(started(), { type: 'started', ref: 'zzzzzzzz', channel: 'chat' });
    expect(s.ref).toBe('ab12cd34');
  });
});

describe('switching channel', () => {
  it('keeps ref, tier and the thread; chat to call, then back', () => {
    let s = run(started(), { type: 'verification', tier: 'strong_verified' }, say('1', 'assistant', 'hello'));
    s = reduce(s, { type: 'switched', to: 'call' });
    expect(s).toMatchObject({ ref: 'ab12cd34', tier: 'strong_verified', tab: 'call', call: 'connecting', ctx: true });
    expect(s.items).toHaveLength(1);
    s = reduce(s, { type: 'switched', to: 'chat' });
    expect(s).toMatchObject({ ref: 'ab12cd34', tier: 'strong_verified', tab: 'chat', call: 'idle' });
    expect(s.items.at(-1)).toMatchObject({ from: 'system', text: 'You moved from the call to chat. Your details are kept.' });
  });
});

describe('verification tier', () => {
  it('comes only from the verification event', () => {
    expect(run(started()).tier).toBe('none');
    expect(run(started(), { type: 'verification', tier: 'voice_verified' }).tier).toBe('voice_verified');
    expect(run(started(), { type: 'verification', tier: 'strong_verified' }).tier).toBe('strong_verified');
  });
  it('no other action can raise it', () => {
    const others: Action[] = [
      { type: 'line', key: 'main' }, { type: 'tab', tab: 'chat' }, { type: 'call_requested' }, { type: 'muted', on: true }, { type: 'tick' },
      { type: 'dismiss_error' }, { type: 'dismiss_warn' }, { type: 'dismiss_queue' }, { type: 'voice_forgotten' }, { type: 'feedback_sent' },
      { type: 'expect', kind: 'dob' }, { type: 'switched', to: 'call' }, { type: 'agent', state: 'joined', name: 'Sam' }, { type: 'ended' },
    ];
    for (const action of others) expect(reduce(run(started()), action).tier).toBe('none');
  });
  it('an expired session drops the tier', () => {
    expect(run(started(), { type: 'verification', tier: 'strong_verified' }, { type: 'failed', code: 'expired' }).tier).toBe('none');
  });
});

describe('page states', () => {
  it('expired shows the expired page and clears the session', () => {
    const s = run(started(), say('1', 'assistant', 'hi'), { type: 'failed', code: 'expired' });
    expect(s).toMatchObject({ page: 'expired', ref: null, items: [], expect: null });
  });
  it('a wrong PIN keeps the session and shows the error', () => {
    const before = run(started(), say('1', 'assistant', 'hi'), { type: 'verification', tier: 'strong_verified' }, { type: 'expect', kind: 'pin' });
    const s = reduce(before, { type: 'failed', code: 'wrong_pin' });
    expect(s).toMatchObject({ page: 'ok', ref: before.ref, items: before.items, tier: before.tier, expect: 'pin', error: 'wrong_pin' });
  });
  it('expired after a normal end keeps the ended screen', () => {
    const ended = run(started(), say('1', 'assistant', 'hi'), { type: 'ended' });
    expect(ended.done).toBe(true);
    expect(reduce(ended, { type: 'failed', code: 'expired' })).toBe(ended);
  });
  it('unavailable on start shows the down page; elsewhere it is a chat error', () => {
    expect(run({ type: 'failed', code: 'unavailable', start: true }).page).toBe('down');
    expect(run(started(), { type: 'failed', code: 'unavailable' })).toMatchObject({ page: 'ok', error: 'unavailable' });
  });
  it('Check again and Start again return to a fresh page and keep the line', () => {
    const down = run({ type: 'line', key: 'lost_card' }, { type: 'failed', code: 'unavailable', start: true });
    expect(reduce(down, { type: 'new_session' })).toMatchObject({ page: 'ok', line: 'lost_card', ref: null });
  });
});

describe('privacy', () => {
  it('voice_forgotten sets done', () => {
    expect(run({ type: 'voice_forgotten' }).forgot).toBe(true);
  });
});

describe('secrets never reach the state', () => {
  it('only the placeholder the transport echoed is stored', () => {
    const s = run(started(), { type: 'message', id: '1', from: 'you', text: '[date of birth withheld]', secret: true });
    expect(JSON.stringify(s)).toContain('[date of birth withheld]');
    expect(JSON.stringify(s)).not.toMatch(/1990|C1234|482913/);
  });
});

describe('the secret form follows the state frame', () => {
  const expectOf = (kind: 'id' | 'dob' | 'code' | null): Action => ({ type: 'expect', kind });
  it('a repeat frame mid-form keeps the step and the wrong-code note; the next step clears it', () => {
    let s = run(started(), expectOf('code'), { type: 'secret_error', reason: 'wrong', attemptsLeft: 2 });
    s = reduce(s, expectOf('code'));
    expect(s.expect).toBe('code');
    expect(s.secretNote).toEqual({ reason: 'wrong', attemptsLeft: 2 });
    expect(reduce(s, expectOf('dob')).secretNote).toBeNull();
  });
  it('expect null closes the form', () => {
    expect(run(started(), expectOf('dob'), expectOf(null)).expect).toBeNull();
  });
});
