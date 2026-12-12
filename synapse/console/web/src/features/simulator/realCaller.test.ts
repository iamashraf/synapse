import { describe, expect, it, vi } from 'vitest';
import { setCsrfToken } from '@/api/client';
import { MicDeniedError, type JoinRoom } from './livekit';
import { createRealCaller } from './realCaller';
import { TransportError, type CallerEvent } from './callerTransport';

type Handler = (url: string, init: RequestInit) => Response | Promise<Response>;

const enc = new TextEncoder();
/** A response whose body is the given chunks, then closes. */
const sseResponse = (chunks: string[]) =>
  new Response(new ReadableStream({ start(c) { chunks.forEach((x) => { c.enqueue(enc.encode(x)); }); c.close(); } }), { status: 200 });
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
const msg = (seq: number, role: string, text: string) => `id: ${String(seq)}\nevent: message\ndata: ${JSON.stringify({ seq, role, text, ts: `2026-11-14T10:00:0${String(seq)}Z` })}\n\n`;

function setup(handler: Handler, opts: { maxRetries?: number } = {}) {
  const requests: { url: string; init: RequestInit }[] = [];
  const fetchFake = ((url: string, init: RequestInit = {}) => { requests.push({ url, init }); return Promise.resolve(handler(url, init)); }) as unknown as typeof fetch;
  const t = createRealCaller({ fetch: fetchFake, backoff: () => 0, ...opts });
  const events: CallerEvent[] = [];
  t.subscribe((e) => events.push(e));
  return { t, requests, events };
}
const created = (url: string) => (url === '/api/sim/calls' ? json({ call_id: 'c1', room: 'r', keypad_token: 'tok' }) : undefined);
const callers = { callers: [{ name: 'Marta Lindqvist', customer_id: 'C1001', card_last4: '1111' }, { name: 'Daniel Osei', customer_id: 'C1002', card_last4: '3333' }] };
const demo = (url: string) => (url === '/api/demo/simulator' ? json(callers) : undefined);
const settle = () => new Promise((r) => setTimeout(r, 20));
const bodyOf = (r?: { init: RequestInit }) => r?.init.body as string;
const header = (init: RequestInit, name: string) => (init.headers as Record<string, string>)[name];

describe('real caller: chat', () => {
  it('creates a chat call and keeps the keypad token out of the URL', async () => {
    const { t, requests } = setup((url) => created(url) ?? sseResponse([]), { maxRetries: 0 });
    expect(await t.create('chat', 'line', 'cust')).toEqual({ ref: 'c1' });
    expect(requests[0]?.url).toBe('/api/sim/calls');
    expect(JSON.parse(bodyOf(requests[0]))).toEqual({ line: 'line', channel: 'chat' });
    await settle();
    expect(requests.some((r) => r.url.includes('tok'))).toBe(false);
    expect(header(requests[1]?.init ?? {}, 'X-Keypad-Token')).toBe('tok');
    expect(header(requests[1]?.init ?? {}, 'Accept')).toBe('text/event-stream');
    expect(requests[1]?.url).toBe('/api/sim/calls/c1/stream');
  });

  it('sends a message with the token header and maps refusals', async () => {
    const status: { code: number; body: string } = { code: 200, body: '' };
    const { t, requests } = setup((url) => created(url) ?? (url.endsWith('/messages') ? new Response(status.body, { status: status.code }) : new Promise<Response>(() => undefined)));
    await t.create('chat', 'l', 'c');
    await t.send('hi');
    const sent = requests.find((r) => r.url === '/api/sim/calls/c1/messages');
    expect(JSON.parse(bodyOf(sent))).toEqual({ text: 'hi' });
    expect(header(sent?.init ?? {}, 'X-Keypad-Token')).toBe('tok');
    const fail = async (code: number, body = '') => {
      status.code = code; status.body = body;
      return t.send('x').then(() => undefined, (e: unknown) => e as TransportError);
    };
    expect((await fail(404))?.kind).toBe('session');
    expect(await fail(409, JSON.stringify({ error: { code: 'conflict', message: 'This chat has ended.', ref: 'e-9' } }))).toMatchObject({ kind: 'session', ref: 'e-9', line: 'This chat has ended.' });
    expect(await fail(409, JSON.stringify({ error: { code: 'conflict', message: 'A person has the call.', ref: 'e-8' } }))).toMatchObject({ kind: 'service', ref: 'e-8', line: 'A person has the call.' });
    expect(await fail(422, JSON.stringify({ error: { message: 'Use the secure field.' } }))).toMatchObject({ kind: 'service', line: 'Use the secure field.' });
    expect(await fail(409, 'not json')).toMatchObject({ kind: 'service', line: undefined });
    expect(await fail(429, JSON.stringify({ error: { code: 'rate_limited', message: 'slow down' } }))).toMatchObject({ kind: 'service', line: undefined, limit: 'rate' });
    expect(await fail(413)).toMatchObject({ kind: 'service', limit: 'size' });
    expect((await fail(500))?.limit).toBeUndefined();
  });

  it('maps stream messages to you/ai/person, drops unknown roles, ignores pings and unknown states', async () => {
    const { t, events } = setup((url) => created(url) ?? sseResponse([
      ': ping\n\n', msg(1, 'caller', 'hi'), msg(2, 'assistant', 'hello'),
      msg(3, 'robot', 'x'),
      msg(4, 'person', 'yo').slice(0, 20), msg(4, 'person', 'yo').slice(20),
      'event: state\ndata: {"state":"mystery","channel":"chat"}\n\n',
      'event: state\r\ndata: {"state":"person_joined","channel":"chat"}\r\n\r\n',
      'event: state\ndata: {"state":"person_left","channel":"chat"}\n\n',
      'event: state\ndata: {"state":"voice_leg","channel":"chat+voice"}\n\n',
      msg(2, 'assistant', 'dup'),
      'event: state\ndata: {"state":"ended","channel":"chat"}\n\n',
    ]));
    await t.create('chat', 'l', 'c');
    await settle();
    expect(events.map((e) => (e.type === 'message' ? `${e.message.from}:${e.message.id}:${e.message.text}` : e.type))).toEqual([
      'you:s1:hi', 'ai:s2:hello', 'person:s4:yo', 'personJoined', 'personLeft', 'voiceLeg', 'ended',
    ]);
    expect(events.at(-1)).toEqual({ type: 'ended', reason: 'closed' });
  });

  it('reads the message time as an RFC3339 string and carries the ended reason', async () => {
    const { t, events } = setup((url) => created(url) ?? sseResponse([msg(1, 'assistant', 'one'), 'event: state\ndata: {"state":"ended","channel":"chat","reason":"expired"}\n\n']));
    await t.create('chat', 'l', 'c');
    await settle();
    expect(events[0]).toMatchObject({ type: 'message', message: { at: Date.parse('2026-11-14T10:00:01Z') } });
    expect(events.at(-1)).toEqual({ type: 'ended', reason: 'expired' });
  });

  it.each(['caller_left', 'goodbye', 'lapse', 'turn_limit', 'no_colleague', 'flow_end', 'agent_fault', 'observer_end', 'staff_end'])('carries the end reason %s as call-state sent it', async (reason) => {
    const { t, events } = setup((url) => created(url) ?? sseResponse([`event: state\ndata: {"state":"ended","channel":"chat","reason":"${reason}"}\n\n`]));
    await t.create('chat', 'l', 'c');
    await settle();
    expect(events.at(-1)).toEqual({ type: 'ended', reason });
  });

  it('resumes with Last-Event-ID after a drop, then ends as lost after the retries', async () => {
    let streams = 0;
    const { t, requests, events } = setup((url) => {
      if (url === '/api/sim/calls') return json({ call_id: 'c1', room: 'r', keypad_token: 'tok' });
      streams += 1;
      return streams === 1 ? sseResponse([msg(1, 'assistant', 'one')]) : Promise.reject(new Error('down'));
    }, { maxRetries: 2 });
    await t.create('chat', 'l', 'c');
    await settle();
    const gets = requests.filter((r) => r.url.endsWith('/stream'));
    expect(gets.length).toBe(3);
    expect(header(gets[1]?.init ?? {}, 'Last-Event-ID')).toBe('1');
    expect(events.at(-1)).toEqual({ type: 'ended', reason: 'lost' });
  });

  it('shows a line with seq 0 and resumes after it with Last-Event-ID 0', async () => {
    let streams = 0;
    const { t, requests, events } = setup((url) => {
      if (url === '/api/sim/calls') return json({ call_id: 'c1', room: 'r', keypad_token: 'tok' });
      streams += 1;
      return streams === 1 ? sseResponse([msg(0, 'caller', 'first')]) : Promise.reject(new Error('down'));
    }, { maxRetries: 1 });
    await t.create('chat', 'l', 'c');
    await settle();
    expect(events.flatMap((e) => (e.type === 'message' ? [e.message.id] : []))).toEqual(['s0']);
    const gets = requests.filter((r) => r.url.endsWith('/stream'));
    expect(header(gets[0]?.init ?? {}, 'Last-Event-ID')).toBeUndefined();
    expect(header(gets[1]?.init ?? {}, 'Last-Event-ID')).toBe('0');
  });

  it('ends the call on hangup and verifies through the verify route with the token', async () => {
    let verifyRes = (): Response => json({ state: 'verified' });
    const { t, requests } = setup((url) => created(url) ?? demo(url) ?? (url.endsWith('/verify') ? verifyRes() : url.endsWith('/end') ? json({}) : new Promise<Response>(() => undefined)));
    await t.create('chat', 'l', 'Marta Lindqvist');
    expect(await t.verify({ pin: '1234', card_last4: '4321' })).toEqual({ ok: true });
    const v = requests.find((r) => r.url === '/api/sim/calls/c1/verify');
    expect(header(v?.init ?? {}, 'X-Keypad-Token')).toBe('tok');
    expect(JSON.parse(bodyOf(v))).toEqual({ customer_id: 'C1001', pin: '1234', card_last4: '4321' });
    for (const res of [() => json({ state: 'locked' }), () => json({}, 401), () => json({}, 500), () => json({ state: 'verified' }, 201)]) {
      verifyRes = res;
      expect(await t.verify({ pin: '1' })).toEqual({ ok: false });
    }
    await t.hangup();
    expect(requests.some((r) => r.url === '/api/sim/calls/c1/end' && r.init.method === 'POST')).toBe(true);
  });

  it('emits a state once across a reconnect replay, and no line for a person_left with no person_joined', async () => {
    const st = (state: string) => `event: state\ndata: {"state":"${state}","channel":"chat"}\n\n`;
    let streams = 0;
    const { t, events } = setup((url) => {
      if (url === '/api/sim/calls') return json({ call_id: 'c1', room: 'r', keypad_token: 'tok' });
      streams += 1;
      if (streams === 1) return sseResponse([st('person_left'), st('person_joined'), st('voice_leg')]);
      if (streams === 2) return sseResponse([st('voice_leg')]);
      return sseResponse([st('ended')]);
    });
    await t.create('chat', 'l', 'c');
    await vi.waitFor(() => { expect(events.map((e) => e.type)).toEqual(['personJoined', 'voiceLeg', 'ended']); });
  });

  it('a queued state after a person (a transfer) is the person leaving; queued before any person is no line', async () => {
    const st = (state: string) => `event: state\ndata: {"state":"${state}","channel":"chat"}\n\n`;
    const { t, events } = setup((url) => created(url) ?? sseResponse([st('queued'), st('person_joined'), st('queued'), st('person_joined'), st('person_left'), st('ended')]));
    await t.create('chat', 'l', 'c');
    await settle();
    expect(events.map((e) => e.type)).toEqual(['personJoined', 'personLeft', 'personJoined', 'personLeft', 'ended']);
  });

  it('retries a 408 or 429 on the stream, and still ends as closed on 403, 404 and 409', async () => {
    for (const [status, ends] of [[408, false], [429, false], [403, true], [404, true], [409, true]] as const) {
      let streams = 0;
      const { t, events } = setup((url) => {
        if (url === '/api/sim/calls') return json({ call_id: 'c1', room: 'r', keypad_token: 'tok' });
        streams += 1;
        return streams === 1 ? json({}, status) : sseResponse([msg(1, 'assistant', 'back')]);
      });
      await t.create('chat', 'l', 'c');
      await vi.waitFor(() => { expect(ends ? events.some((e) => e.type === 'ended') : events.some((e) => e.type === 'message'), String(status)).toBe(true); });
      expect(streams > 1, String(status)).toBe(!ends);
      expect(events.some((e) => e.type === 'message'), String(status)).toBe(!ends);
      expect(events.at(-1), String(status)).toEqual(ends ? { type: 'ended', reason: 'closed' } : expect.objectContaining({ type: 'message' }));
    }
  });

  it('sends the CSRF header on every POST, not on the stream, and maps 410 to a session end', async () => {
    setCsrfToken('csrf-1');
    try {
      const status = { code: 200 };
      const { t, requests } = setup((url) => created(url) ?? (url.endsWith('/messages') ? json({ error: { code: 'expired', message: 'gone', ref: 'e-5' } }, status.code) : new Promise<Response>(() => undefined)));
      await t.create('chat', 'l', 'c');
      status.code = 410;
      await expect(t.send('x')).rejects.toMatchObject({ kind: 'session', ref: 'e-5' });
      expect(requests.filter((r) => r.init.method === 'POST').every((r) => header(r.init, 'X-CSRF-Token') === 'csrf-1')).toBe(true);
      expect(requests.find((r) => r.url.endsWith('/stream'))?.init.method).toBeUndefined();
    } finally { setCsrfToken(undefined); }
  });

  it('chat verify: date of birth starts it, the code finishes it; the voice keypad route is not used', async () => {
    const { t, requests } = setup((url) => created(url) ?? demo(url) ?? (url.endsWith('/verify/start') ? json({ sent: true }) : url.endsWith('/verify/code') ? json({ verified: true }) : new Promise<Response>(() => undefined)));
    await t.create('chat', 'l', 'Daniel Osei');
    expect(await t.verify({ dob: '1990-02-03' })).toEqual({ ok: false, codeSent: true });
    expect(await t.verify({ code: '123456' })).toEqual({ ok: true });
    const start = requests.find((r) => r.url === '/api/sim/calls/c1/verify/start');
    expect(JSON.parse(bodyOf(start))).toEqual({ customer_id: 'C1002', dob: '1990-02-03' });
    expect(header(start?.init ?? {}, 'X-Keypad-Token')).toBe('tok');
    expect(JSON.parse(bodyOf(requests.find((r) => r.url.endsWith('/verify/code'))))).toEqual({ code: '123456' });
    expect(requests.some((r) => r.url.endsWith('/c1/verify'))).toBe(false);
  });

  it.each([
    ['a wrong date', () => json({ verified: false, attempts_left: 2 })],
    ['a code that could not be sent', () => json({ sent: false, unavailable: true })],
    ['a malformed body', () => new Response('not json', { status: 200 })],
    ['a body that is not an object', () => json([true])],
  ])('chat verify: %s is the same plain not-verified, never code sent', async (_name, reply) => {
    const { t } = setup((url) => created(url) ?? demo(url) ?? (url.endsWith('/verify/start') ? reply() : new Promise<Response>(() => undefined)));
    await t.create('chat', 'l', 'Daniel Osei');
    expect(await t.verify({ dob: '1990-02-03' })).toEqual({ ok: false });
  });

  it('chat verify: a wrong code or a refused start is a plain not-verified', async () => {
    const { t } = setup((url) => created(url) ?? demo(url) ?? (url.endsWith('/verify/start') ? json({}, 429) : url.endsWith('/verify/code') ? json({ verified: false, attempts_left: 2 }) : new Promise<Response>(() => undefined)));
    await t.create('chat', 'l', 'Daniel Osei');
    expect(await t.verify({ dob: '1990-02-03' })).toEqual({ ok: false });
    expect(await t.verify({ code: '000000' })).toEqual({ ok: false });
  });
});

describe('real caller: voice', () => {
  const leg = { room: 'r', token: 'jwt', livekit: { ws_url: 'wss://call.localhost:9980' } };
  const room = () => {
    const log: string[] = [];
    let lost: () => void = () => undefined;
    const joinRoom = (url: string, token: string, onLost: () => void) => {
      log.push(`join ${url} ${token}`);
      lost = onLost;
      return Promise.resolve({ setMuted: (on: boolean) => { log.push(on ? 'mute' : 'unmute'); return Promise.resolve(); }, leave: () => { log.push('leave'); return Promise.resolve(); } });
    };
    return { log, joinRoom, drop: () => { lost(); } };
  };
  const voiceHandler = (url: string) => (url === '/api/sim/calls' ? json({ call_id: 'c1', keypad_token: 'tok', ...leg }) : demo(url) ?? (url.endsWith('/verify') ? json({ state: 'verified' }) : url.endsWith('/end') ? json({}) : new Promise<Response>(() => undefined)));

  const withRoom = (joinRoom: JoinRoom, handler: Handler = voiceHandler) => {
    const requests: { url: string; init: RequestInit }[] = [];
    const t = createRealCaller({ fetch: ((u: string, i: RequestInit = {}) => { requests.push({ url: u, init: i }); return Promise.resolve(handler(u, i)); }) as unknown as typeof fetch, joinRoom, backoff: () => 0 });
    const events: CallerEvent[] = [];
    t.subscribe((e) => events.push(e));
    return { t, requests, events };
  };

  it('creates a voice call, joins the room with the token, opens no chat stream, and the token is never in a URL', async () => {
    const r = room();
    const h = withRoom(r.joinRoom);
    const t = h.t;
    expect(await t.create('call', 'main', 'Marta Lindqvist')).toEqual({ ref: 'c1' });
    expect(JSON.parse(bodyOf(h.requests[0]))).toEqual({ line: 'main', channel: 'voice' });
    expect(r.log).toEqual(['join wss://call.localhost:9980 jwt']);
    expect(h.requests.some((x) => x.url.endsWith('/stream') || x.url.includes('jwt') || x.url.includes('tok'))).toBe(false);
    await t.mute(true);
    await t.mute(false);
    expect(await t.verify({ pin: '1234', card_last4: '4321' })).toEqual({ ok: true });
    await t.hangup();
    expect(r.log).toEqual(['join wss://call.localhost:9980 jwt', 'mute', 'unmute', 'leave']);
    expect(h.requests.some((x) => x.url === '/api/sim/calls/c1/end')).toBe(true);
  });

  it('a refused microphone is the mic failure and the call is ended, not left open', async () => {
    const { t, requests } = withRoom(() => Promise.reject(new MicDeniedError()));
    await expect(t.create('call', 'main', 'c')).rejects.toMatchObject({ kind: 'mic', ref: 'c1' });
    expect(requests.some((r) => r.url === '/api/sim/calls/c1/end')).toBe(true);
  });

  it('a failed room join is a service failure; a lost room ends the call as lost', async () => {
    const bad = withRoom(() => Promise.reject(new Error('ws down')));
    await expect(bad.t.create('call', 'main', 'c')).rejects.toMatchObject({ kind: 'service' });
    const r = room();
    const ok = withRoom(r.joinRoom);
    await ok.t.create('call', 'main', 'c');
    r.drop();
    expect(ok.events.at(-1)).toEqual({ type: 'ended', reason: 'lost' });
    expect(r.log.at(-1)).toBe('leave');
  });

  it('a voice answer with no token or ws_url is a service failure', async () => {
    const { t } = withRoom(() => Promise.reject(new Error('unused')), (u) => (u === '/api/sim/calls' ? json({ call_id: 'c1', keypad_token: 'tok' }) : json({})));
    await expect(t.create('call', 'main', 'c')).rejects.toMatchObject({ kind: 'service' });
  });

  it('switches a chat to voice through voice-leg, keeps the stream, then verifies with the keypad route', async () => {
    const r = room();
    const { t, requests } = withRoom(r.joinRoom, (u) => (u === '/api/sim/calls' ? json({ call_id: 'c1', keypad_token: 'tok' }) : u.endsWith('/voice-leg') ? json(leg) : demo(u) ?? (u.endsWith('/verify') ? json({ state: 'verified' }) : new Promise<Response>(() => undefined))));
    await t.create('chat', 'main', 'Marta Lindqvist');
    await t.switchToCall();
    expect(r.log).toEqual(['join wss://call.localhost:9980 jwt']);
    const v = requests.find((x) => x.url === '/api/sim/calls/c1/voice-leg');
    expect(header(v?.init ?? {}, 'X-Keypad-Token')).toBe('tok');
    expect(await t.verify({ pin: '1', card_last4: '4321', dob: '1990-01-01' })).toEqual({ ok: true });
    expect(requests.some((x) => x.url.endsWith('/verify/start'))).toBe(false);
    await t.mute(true);
    expect(r.log.at(-1)).toBe('mute');
  });

  it('a refused microphone on a switch leaves the chat call open', async () => {
    const { t, requests } = withRoom(() => Promise.reject(new MicDeniedError()), (u) => (u === '/api/sim/calls' ? json({ call_id: 'c1', keypad_token: 'tok' }) : u.endsWith('/voice-leg') ? json(leg) : new Promise<Response>(() => undefined)));
    await t.create('chat', 'main', 'c');
    await expect(t.switchToCall()).rejects.toMatchObject({ kind: 'mic' });
    expect(requests.some((r) => r.url.endsWith('/end'))).toBe(false);
  });

  it('a switch cancelled while the room joins leaves the room and does not turn voice on', async () => {
    const log: string[] = [];
    let done: (h: { setMuted: () => Promise<void>; leave: () => Promise<void> }) => void = () => undefined;
    const joinRoom = () => new Promise<{ setMuted: () => Promise<void>; leave: () => Promise<void> }>((r) => { done = r; });
    const { t } = withRoom(joinRoom, (u) => (u === '/api/sim/calls' ? json({ call_id: 'c1', keypad_token: 'tok' }) : u.endsWith('/voice-leg') ? json(leg) : new Promise<Response>(() => undefined)));
    await t.create('chat', 'main', 'c');
    const ctl = new AbortController();
    const p = t.switchToCall(ctl.signal);
    await vi.waitFor(() => { expect(typeof done).toBe('function'); });
    await new Promise((r) => setTimeout(r, 0));
    ctl.abort();
    done({ setMuted: () => Promise.resolve(), leave: () => { log.push('leave'); return Promise.resolve(); } });
    await expect(p).rejects.toBeInstanceOf(TransportError);
    expect(log).toEqual(['leave']);
    await expect(t.mute(true)).rejects.toBeInstanceOf(TransportError);
  });

  it('a switch cancelled before the voice leg answers never joins the room', async () => {
    let answer: (r: Response) => void = () => undefined;
    let asked = false;
    const joinRoom = vi.fn(() => Promise.reject(new Error('must not join')));
    const { t } = withRoom(joinRoom, (u) => (u === '/api/sim/calls' ? json({ call_id: 'c1', keypad_token: 'tok' }) : u.endsWith('/voice-leg') ? new Promise<Response>((r) => { asked = true; answer = r; }) : new Promise<Response>(() => undefined)));
    await t.create('chat', 'main', 'c');
    const ctl = new AbortController();
    const p = t.switchToCall(ctl.signal);
    await vi.waitFor(() => { expect(asked).toBe(true); });
    ctl.abort();
    answer(json(leg));
    await expect(p).rejects.toBeInstanceOf(TransportError);
    expect(joinRoom).not.toHaveBeenCalled();
  });

  it('a switch cancelled while the voice-leg request is open aborts that request', async () => {
    const { t, requests } = withRoom(() => Promise.reject(new Error('must not join')), (u) => (u === '/api/sim/calls' ? json({ call_id: 'c1', keypad_token: 'tok' }) : new Promise<Response>(() => undefined)));
    await t.create('chat', 'main', 'c');
    const ctl = new AbortController();
    void t.switchToCall(ctl.signal).catch(() => undefined);
    await vi.waitFor(() => { expect(requests.some((r) => r.url.endsWith('/voice-leg'))).toBe(true); });
    ctl.abort();
    expect(requests.find((r) => r.url.endsWith('/voice-leg'))?.init.signal?.aborted).toBe(true);
  });

  it('mute with no voice room fails', async () => {
    await expect(withRoom(() => Promise.reject(new Error('x'))).t.mute(true)).rejects.toBeInstanceOf(TransportError);
  });
});

describe('real caller: verify identity from the demo route', () => {
  const verifyBody = (requests: { url: string; init: RequestInit }[]) => requests.filter((r) => r.url.endsWith('/verify')).map((r) => JSON.parse(bodyOf(r)) as unknown);
  const run = async (who: string, route: () => Response | Promise<Response>) => {
    const h = setup((url) => created(url) ?? (url === '/api/demo/simulator' ? route() : url.endsWith('/verify') ? json({ state: 'verified' }) : new Promise<Response>(() => undefined)));
    await h.t.create('chat', 'l', who);
    return { ...h, result: await h.t.verify({ pin: '2468', card_last4: '9999' }) };
  };

  it('verifies with the selected entry and caches the route for the page', async () => {
    const { t, requests, result } = await run('Daniel Osei', () => json(callers));
    expect(result).toEqual({ ok: true });
    expect(verifyBody(requests)).toEqual([{ customer_id: 'C1002', pin: '2468', card_last4: '9999' }]);
    expect(JSON.stringify(verifyBody(requests))).not.toContain('3333');
    await t.verify({ pin: '1' });
    expect(requests.filter((r) => r.url === '/api/demo/simulator').length).toBe(1);
  });

  it('the demo ids win over fields in the input', async () => {
    const h = setup((url) => created(url) ?? demo(url) ?? (url.endsWith('/verify') ? json({ state: 'verified' }) : new Promise<Response>(() => undefined)));
    await h.t.create('chat', 'l', 'Daniel Osei');
    await h.t.verify({ pin: '1', customer_id: 'EVIL', card_last4: '0000' } as never);
    expect(verifyBody(h.requests)).toEqual([{ customer_id: 'C1002', pin: '1', card_last4: '0000' }]);
  });

  it('does not cache a failed fetch: the next verify retries', async () => {
    let n = 0;
    const { t, requests } = setup((url) => created(url) ?? (url === '/api/demo/simulator' ? (++n === 1 ? json({}, 500) : json(callers)) : url.endsWith('/verify') ? json({ state: 'verified' }) : new Promise<Response>(() => undefined)));
    await t.create('chat', 'l', 'Daniel Osei');
    expect(await t.verify({ pin: '1' })).toEqual({ ok: false, unavailable: true });
    expect(await t.verify({ pin: '1' })).toEqual({ ok: true });
    expect(verifyBody(requests)).toHaveLength(1);
    await t.verify({ pin: '1' });
    expect(n).toBe(2);
  });

  it.each([
    ['404', () => json({}, 404)],
    ['403', () => json({ error: { code: 'forbidden' } }, 403)],
    ['network error', () => Promise.reject(new Error('down'))],
    ['malformed JSON', () => new Response('<html>', { status: 200 })],
    ['wrong shape', () => json({ callers: 'x' })],
    ['non-string values', () => json({ callers: [{ name: 'Marta Lindqvist', customer_id: 7, card_last4: '1111' }] })],
    ['oversized values', () => json({ callers: [{ name: 'Marta Lindqvist', customer_id: 'C'.repeat(200), card_last4: '1111' }] })],
  ])('does not send verify when the route answers %s', async (_n, route) => {
    const { requests, result } = await run('Marta Lindqvist', route);
    expect(result).toEqual({ ok: false, unavailable: true });
    expect(verifyBody(requests)).toEqual([]);
  });

  it("sends the selected entry's customer_id, not another entry's", async () => {
    const { requests } = await run('Marta Lindqvist', () => json(callers));
    expect(verifyBody(requests)).toEqual([{ customer_id: 'C1001', pin: '2468', card_last4: '9999' }]);
  });

  it('lists the route names and treats two entries with one name as unavailable', async () => {
    const h = setup((url) => demo(url) ?? sseResponse([]));
    expect(await h.t.callers()).toEqual(['Marta Lindqvist', 'Daniel Osei']);
    const dup = { callers: [{ name: 'Dan', customer_id: 'C1', card_last4: '1111' }, { name: 'Dan', customer_id: 'C2', card_last4: '2222' }] };
    const d = setup((url) => created(url) ?? (url === '/api/demo/simulator' ? json(dup) : url.endsWith('/verify') ? json({ state: 'verified' }) : new Promise<Response>(() => undefined)));
    expect(await d.t.callers()).toEqual([]);
    await d.t.create('chat', 'l', 'Dan');
    expect(await d.t.verify({ pin: '1' })).toEqual({ ok: false, unavailable: true });
    expect(await d.t.identity?.()).toBeUndefined();
    expect(verifyBody(d.requests)).toEqual([]);
  });

  it('treats a repeated name as unavailable even when the other copy is invalid', async () => {
    const bad = { callers: [{ name: 'Dan', customer_id: 'C1', card_last4: '1111' }, { name: 'Dan', customer_id: 'C2', card_last4: 'xx' }] };
    const h = setup((url) => (url === '/api/demo/simulator' ? json(bad) : sseResponse([])));
    expect(await h.t.callers()).toEqual([]);
  });

  it('lists no names when the route is off', async () => {
    expect(await setup(() => json({}, 404)).t.callers()).toEqual([]);
  });

  it.each([
    ['wrong shape', () => json({ callers: 'x' })],
    ['empty after validation', () => json({ callers: [{ name: 'Daniel Osei', customer_id: 7, card_last4: '1' }] })],
  ])('does not cache a 200 with %s: the next verify retries', async (_n, bad) => {
    let n = 0;
    const { t } = setup((url) => created(url) ?? (url === '/api/demo/simulator' ? (++n === 1 ? bad() : json(callers)) : url.endsWith('/verify') ? json({ state: 'verified' }) : new Promise<Response>(() => undefined)));
    await t.create('chat', 'l', 'Daniel Osei');
    expect(await t.verify({ pin: '1' })).toEqual({ ok: false, unavailable: true });
    expect(await t.verify({ pin: '1' })).toEqual({ ok: true });
  });

  it('does not cache a synchronous throw from fetch', async () => {
    let n = 0;
    const { t } = setup((url) => {
      if (url === '/api/demo/simulator' && ++n === 1) throw new Error('sync');
      return created(url) ?? demo(url) ?? (url.endsWith('/verify') ? json({ state: 'verified' }) : new Promise<Response>(() => undefined));
    });
    await t.create('chat', 'l', 'Daniel Osei');
    expect(await t.verify({ pin: '1' })).toEqual({ ok: false, unavailable: true });
    expect(await t.verify({ pin: '1' })).toEqual({ ok: true });
  });

  it.each(['123', '12345', '12a4', '１２３４', ' 123', '1234\n'])('drops an entry whose card_last4 is %j', async (bad) => {
    const { requests, result } = await run('Daniel Osei', () => json({ callers: [{ name: 'Daniel Osei', customer_id: 'C1002', card_last4: bad }] }));
    expect(result).toEqual({ ok: false, unavailable: true });
    expect(verifyBody(requests)).toEqual([]);
  });

  it('does not send verify when no entry matches', async () => {
    const { requests, result } = await run('Zed Nobody', () => json(callers));
    expect(result).toEqual({ ok: false, unavailable: true });
    expect(verifyBody(requests)).toEqual([]);
  });
});

describe('real caller: identity', () => {
  it('gives the matched customer last 4 only, never the customer id', async () => {
    const h = setup((url) => created(url) ?? demo(url) ?? sseResponse([]));
    await h.t.create('chat', 'l', 'Daniel Osei');
    expect(await h.t.identity?.()).toEqual({ card_last4: '3333' });
  });
  it('is undefined when the route is off or nothing matches', async () => {
    const h = setup((url) => created(url) ?? (url === '/api/demo/simulator' ? json({}, 403) : sseResponse([])));
    await h.t.create('chat', 'l', 'Daniel Osei');
    expect(await h.t.identity?.()).toBeUndefined();
    const g = setup((url) => created(url) ?? demo(url) ?? sseResponse([]));
    expect(await g.t.identity?.()).toBeUndefined();
  });
});

describe('real caller: call id in paths', () => {
  it('encodes an id with / or ? in every request path', async () => {
    const id = 'a/b?c#d';
    const enc = encodeURIComponent(id);
    const { t, requests } = setup((url) => (url === '/api/sim/calls' ? json({ call_id: id, room: 'r', keypad_token: 'tok' }) : demo(url) ?? (url.endsWith('/verify') ? json({ state: 'verified' }) : url.endsWith('/end') || url.endsWith('/messages') ? json({}) : sseResponse([]))));
    await t.create('chat', 'l', 'Daniel Osei');
    await t.send('hi');
    await t.verify({ pin: '1' });
    await t.hangup();
    await settle();
    const paths = requests.map((r) => r.url).filter((u) => u !== '/api/sim/calls' && u !== '/api/demo/simulator');
    expect(paths).toEqual(expect.arrayContaining([`/api/sim/calls/${enc}/messages`, `/api/sim/calls/${enc}/verify`, `/api/sim/calls/${enc}/end`, `/api/sim/calls/${enc}/stream`]));
    expect(paths.every((u) => u.startsWith(`/api/sim/calls/${enc}/`))).toBe(true);
  });
});
