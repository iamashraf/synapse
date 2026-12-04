import { describe, expect, it, vi } from 'vitest';
import { createRealTransport } from './realTransport';
import type { JoinRoom, RoomHooks } from './livekit';
import { mapFrame } from './frames';
import { expectFrom } from './livekit';
import { ParticipantKind } from 'livekit-client';
import { TransportError, type TransportEvent } from './types';

interface Seen {
  url: string;
  init: RequestInit;
  body: unknown;
}

const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
const sse = (text: string, status = 200) =>
  new Response(new ReadableStream({ start: (c) => { c.enqueue(new TextEncoder().encode(text)); c.close(); } }), { status });

/** A fake gateway: `routes` maps "METHOD path" to a response (or a function of the call count). */
function gateway(routes: Record<string, (n: number) => Response>) {
  const seen: Seen[] = [];
  const counts: Record<string, number> = {};
  const fetchFn = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = input as string;
    const key = `${init?.method ?? 'GET'} ${url}`;
    counts[key] = (counts[key] ?? 0) + 1;
    seen.push({ url, init: init ?? {}, body: typeof init?.body === 'string' ? JSON.parse(init.body) : undefined });
    const route = routes[key];
    return Promise.resolve(route ? route(counts[key]) : json(404, { error: 'not_found' }));
  });
  return { fetch: fetchFn as unknown as typeof fetch, seen, count: (key: string) => counts[key] ?? 0 };
}

// an open stream that never ends, like a quiet real one
const quiet = { 'GET /customer/events': () => new Response(new ReadableStream({ start: () => undefined }), { status: 200 }) };
const make = (routes: Record<string, (n: number) => Response>, extra = {}) => {
  const gw = gateway({ 'POST /customer/session': () => json(200, { ref: 'ab12cd34', channel: 'chat', line: 'main' }), ...quiet, ...routes });
  const events: TransportEvent[] = [];
  const transport = createRealTransport({ fetch: gw.fetch, backoff: () => 0, maxRetries: 3, ...extra });
  transport.subscribe((e) => events.push(e));
  return { gw, transport, events };
};

describe('requests', () => {
  it('start with a number posts to_number and channel without the line', async () => {
    const { gw, transport } = make({});
    await transport.start('chat', 'main', '+15550100123');
    expect(gw.seen.find((s) => s.url === '/customer/session')?.body).toEqual({ to_number: '+15550100123', channel: 'chat' });
  });
  it('start posts the line and channel with the CSRF header, JSON type and same-origin credentials, then follows events', async () => {
    const { gw, transport, events } = make({});
    await transport.start('chat', 'lost_card');
    const post = gw.seen.find((s) => s.url === '/customer/session');
    expect(post?.body).toEqual({ line: 'lost_card', channel: 'chat' });
    expect(post?.init.credentials).toBe('same-origin');
    expect(post?.init.headers).toMatchObject({ 'X-Synapse-Customer': '1', 'Content-Type': 'application/json' });
    expect(events[0]).toEqual({ type: 'started', ref: 'ab12cd34', channel: 'chat' });
    await vi.waitFor(() => { expect(gw.count('GET /customer/events')).toBeGreaterThan(0); });
  });
  it('a voice call opens the event stream too (its lines share the log); switching to chat keeps that one stream', async () => {
    const join: JoinRoom = () => Promise.resolve({ leave: () => Promise.resolve(), setMuted: () => Promise.resolve() });
    const { gw, transport } = make({ 'POST /customer/session': () => json(200, { ref: 'ab12cd34' }), 'POST /customer/call/token': () => json(200, { token: 't', livekit_url: 'ws://x' }), 'POST /customer/chat/switch': () => json(200, {}) }, { join });
    await transport.start('call', 'lost_card');
    await vi.waitFor(() => { expect(gw.count('GET /customer/events')).toBe(1); });
    await transport.switchChannel('chat');
    await new Promise((r) => setTimeout(r, 20));
    expect(gw.count('GET /customer/events')).toBe(1);
  });
  it('a voice call whose stream is refused stays quiet, and a switch to chat opens the stream again', async () => {
    const join: JoinRoom = () => Promise.resolve({ leave: () => Promise.resolve(), setMuted: () => Promise.resolve() });
    const { gw, transport, events } = make({ 'POST /customer/session': () => json(200, { ref: 'ab12cd34' }), 'POST /customer/call/token': () => json(200, { token: 't', livekit_url: 'ws://x' }), 'POST /customer/chat/switch': () => json(200, {}), 'GET /customer/events': (n) => (n === 1 ? json(409, { error: 'conflict' }) : sse(': ping\n\n')) }, { join });
    await transport.start('call', 'lost_card');
    await vi.waitFor(() => { expect(gw.count('GET /customer/events')).toBe(1); });
    await new Promise((r) => setTimeout(r, 20));
    expect(events.some((e) => e.type === 'failed')).toBe(false);
    await transport.switchChannel('chat');
    await vi.waitFor(() => { expect(gw.count('GET /customer/events')).toBe(2); });
  });
  it('a voice call polls its own tier and emits a change once; the poll stops on hangup', async () => {
    vi.useFakeTimers();
    try {
      const join: JoinRoom = () => Promise.resolve({ leave: () => Promise.resolve(), setMuted: () => Promise.resolve() });
      const tiers = ['unverified', 'unverified', 'strong_verified', 'strong_verified'];
      const { gw, transport, events } = make({
        'POST /customer/session': () => json(200, { ref: 'ab12cd34' }), 'POST /customer/call/token': () => json(200, { token: 't', livekit_url: 'ws://x' }),
        'GET /customer/verification': (n) => json(200, { verification: tiers[Math.min(n, tiers.length) - 1] }), 'POST /customer/end': () => json(200, {}),
      }, { join, pollMs: 1000 });
      await transport.start('call', 'lost_card');
      await vi.advanceTimersByTimeAsync(4000);
      expect(gw.count('GET /customer/verification')).toBe(4);
      expect(events.filter((e) => e.type === 'verification')).toEqual([{ type: 'verification', tier: 'none' }, { type: 'verification', tier: 'strong_verified' }]);
      await transport.hangup();
      await vi.advanceTimersByTimeAsync(3000);
      expect(gw.count('GET /customer/verification')).toBe(4);
    } finally { vi.useRealTimers(); }
  });
  it('a new chat after hangup follows the new session stream and its messages reach the page', async () => {
    const open = (text: string) => new Response(new ReadableStream({ start: (c) => { c.enqueue(new TextEncoder().encode(text)); } }), { status: 200 });
    const second = 'event: message\nid: 0\ndata: {"seq":0,"role":"caller","text":"loan rate?","ts":1}\n\n';
    const { gw, transport, events } = make({ 'GET /customer/events': (n) => (n === 1 ? open(': ping\n\n') : open(second)), 'POST /customer/end': () => json(200, {}) });
    await transport.start('chat', 'main');
    await vi.waitFor(() => { expect(gw.count('GET /customer/events')).toBe(1); });
    await transport.hangup();
    await transport.start('chat', 'product');
    await vi.waitFor(() => { expect(gw.count('GET /customer/events')).toBe(2); });
    await vi.waitFor(() => { expect(events).toContainEqual({ type: 'message', id: 's0', from: 'you', text: 'loan rate?' }); });
  });
  it('a chat call does not poll the tier', async () => {
    vi.useFakeTimers();
    try {
      const { gw, transport } = make({}, { pollMs: 1000 });
      await transport.start('chat', 'main');
      await vi.advanceTimersByTimeAsync(3000);
      expect(gw.count('GET /customer/verification')).toBe(0);
    } finally { vi.useRealTimers(); }
  });
  it('every POST route sends the CSRF header and a JSON body', async () => {
    const ok = () => json(200, {});
    const { gw, transport } = make({ 'POST /customer/chat/messages': ok, 'POST /customer/voice/forget': ok, 'POST /customer/feedback': ok, 'POST /customer/end': ok });
    await transport.start('chat', 'main');
    await transport.send('hello');
    await transport.forgetVoice();
    await transport.feedback(4, 'fine');
    await transport.hangup();
    const posts = gw.seen.filter((s) => s.init.method === 'POST');
    expect(posts.map((p) => p.url)).toEqual(['/customer/session', '/customer/chat/messages', '/customer/voice/forget', '/customer/feedback', '/customer/end']);
    for (const p of posts) expect(p.init.headers).toMatchObject({ 'X-Synapse-Customer': '1', 'Content-Type': 'application/json' });
    expect(posts[1]?.body).toEqual({ text: 'hello' });
    expect(posts[3]?.body).toEqual({ rating: 4, comment: 'fine' });
  });
  it('keypad posts customer_id, pin and card_last4 once, in the body only', async () => {
    const { gw, transport } = make({ 'POST /customer/keypad': () => json(200, { verified: true }) });
    await transport.start('chat', 'main');
    await transport.keypad({ pin: '4821', customerId: 'C1042', cardLast4: '7788' });
    const call = gw.seen.find((s) => s.url === '/customer/keypad');
    expect(call?.body).toEqual({ customer_id: 'C1042', pin: '4821', card_last4: '7788' });
    expect(JSON.stringify(gw.seen.map((s) => [s.url, s.init.headers]))).not.toMatch(/4821|C1042|7788/);
  });
  it('lines falls back to the five known lines when the gateway fails', async () => {
    const { transport } = make({ 'GET /customer/lines': () => json(503, { error: 'unavailable' }) });
    expect((await transport.lines()).map((l) => l.key)).toEqual(['main', 'lost_card', 'product', 'person', 'chat_to_call']);
  });
  it('lines reads the gateway list', async () => {
    const { transport } = make({ 'GET /customer/lines': () => json(200, { lines: [{ key: 'main', label: 'Main line' }, { nope: 1 }], demo_phone: false }) });
    expect(await transport.lines()).toEqual([{ key: 'main', label: 'Main line' }]);
  });
  it('download returns the server text as a text/plain Blob', async () => {
    const { transport } = make({ 'GET /customer/transcript': () => new Response('Assistant: hi\nYou: [date of birth withheld]', { status: 200 }) });
    await transport.start('chat', 'main');
    const blob = await transport.download();
    expect(blob.type).toBe('text/plain');
    expect(await blob.text()).toContain('[date of birth withheld]');
  });
});

describe('secrets', () => {
  it('id, dob and code are three secret chat messages; no verify call, nothing in a URL, header, event or console', async () => {
    const spies = (['log', 'info', 'warn', 'error', 'debug'] as const).map((m) => vi.spyOn(console, m));
    const { gw, transport, events } = make({ 'POST /customer/chat/messages': () => json(200, { state: 'sent' }) });
    await transport.start('chat', 'main');
    await transport.submitSecret('id', 'C1042');
    await transport.submitSecret('dob', '1990-04-02');
    await transport.submitSecret('code', '482913');
    expect(gw.seen.filter((s) => s.url.includes('/verify/'))).toHaveLength(0);
    const sent = gw.seen.filter((s) => s.url === '/customer/chat/messages');
    expect(sent.map((m) => m.body)).toEqual([{ text: 'C1042' }, { text: '1990-04-02' }, { text: '482913' }]);
    const everythingElse = JSON.stringify(gw.seen.map((s) => [s.url, s.init.headers, s.init.method]));
    expect(everythingElse).not.toMatch(/C1042|1990|482913/);
    expect(JSON.stringify(events)).not.toMatch(/C1042|1990|482913/);
    expect(events.filter((e) => e.type === 'message' || e.type === 'expect')).toEqual([]); // the transcript and the step come from the stream
    for (const spy of spies) expect(spy).not.toHaveBeenCalled();
  });
  it('a spoken answer is one base64 PCM clip to the voice route, and no event comes back from the post', async () => {
    const { gw, transport, events } = make({ 'POST /customer/chat/voice': () => json(200, { state: 'sent' }) });
    await transport.start('chat', 'main');
    await transport.speakSecret('id', new Int16Array([1, -1]).buffer);
    expect(gw.seen.filter((s) => s.url === '/customer/chat/voice').map((m) => m.body)).toEqual([{ audio: 'AQD//w==' }]);
    expect(events.filter((e) => e.type === 'message')).toEqual([]);
  });
  it('a refused message throws a code-only error that holds no secret', async () => {
    const { transport } = make({ 'POST /customer/chat/messages': () => json(422, { error: 'refused' }) });
    await transport.start('chat', 'main');
    const error = await transport.submitSecret('id', 'C1042').catch((e: unknown) => e);
    expect(error).toBeInstanceOf(TransportError);
    expect(String(error) + JSON.stringify(error)).not.toMatch(/C1042/);
  });
});

describe('gateway codes', () => {
  it.each([
    [429, undefined, 'rate'],
    [413, undefined, 'too_long'],
    [422, undefined, 'refused'],
    [410, undefined, 'expired'],
    [422, 'wrong_pin', 'wrong_pin'],
    [409, undefined, 'conflict'],
    [403, undefined, 'forbidden'],
    [400, undefined, 'bad_request'],
    [503, undefined, 'unavailable'],
    [429, 'rate', 'rate'],
    [429, 'too_many_calls', 'too_many_calls'],
    [500, 'something_else', 'unavailable'],
  ])('status %i with error %s maps to %s', async (status, error, code) => {
    const { transport } = make({ 'POST /customer/chat/messages': () => json(status, error === undefined ? {} : { error }) });
    await transport.start('chat', 'main');
    await expect(transport.send('hi')).rejects.toMatchObject({ code });
  });
  it('a network failure is unavailable', async () => {
    const t = createRealTransport({ fetch: (() => Promise.reject(new Error('down'))) as unknown as typeof fetch });
    await expect(t.start('chat', 'main')).rejects.toMatchObject({ code: 'unavailable' });
  });
  it('server text never travels on', async () => {
    const { transport } = make({ 'POST /customer/chat/messages': () => json(422, { error: 'refused', detail: 'SECRET DETAIL' }) });
    await transport.start('chat', 'main');
    const error = await transport.send('x').catch((e: unknown) => e);
    expect(JSON.stringify(error) + String(error)).not.toContain('SECRET DETAIL');
  });
});

describe('event stream', () => {
  it('resumes with Last-Event-ID after a drop and maps frames', async () => {
    const first = 'event: message\nid: 5\ndata: {"seq":5,"role":"assistant","text":"hello","ts":1}\n\n';
    const { gw, transport, events } = make({
      'GET /customer/events': (n) => (n === 1 ? sse(first) : n === 2 ? sse(': ping\n\n') : sse('', 404)),
    });
    await transport.start('chat', 'main');
    await vi.waitFor(() => { expect(gw.count('GET /customer/events')).toBeGreaterThanOrEqual(3); });
    const opens = gw.seen.filter((s) => s.url === '/customer/events');
    expect(opens[0]?.init.headers).not.toHaveProperty('Last-Event-ID');
    expect(opens[1]?.init.headers).toMatchObject({ 'Last-Event-ID': '5' });
    expect(events).toContainEqual({ type: 'message', id: 's5', from: 'assistant', text: 'hello' });
    await vi.waitFor(() => { expect(events).toContainEqual({ type: 'failed', code: 'unavailable' }); });
  });
  it('a line with seq 0 reaches the page and a drop resumes after it', async () => {
    const first = 'event: message\nid: 0\ndata: {"seq":0,"role":"person","text":"hello","ts":1}\n\n';
    const { gw, transport, events } = make({
      'GET /customer/events': (n) => (n === 1 ? sse(first) : sse('', 404)),
    });
    await transport.start('chat', 'main');
    await vi.waitFor(() => { expect(gw.count('GET /customer/events')).toBeGreaterThanOrEqual(2); });
    const opens = gw.seen.filter((s) => s.url === '/customer/events');
    expect(opens[1]?.init.headers).toMatchObject({ 'Last-Event-ID': '0' });
    expect(events).toContainEqual({ type: 'message', id: 's0', from: 'agent', text: 'hello' });
  });
  it('a 410 on the stream is the expired state', async () => {
    const { events, transport } = make({ 'GET /customer/events': () => sse('', 410) });
    await transport.start('chat', 'main');
    await vi.waitFor(() => { expect(events).toContainEqual({ type: 'failed', code: 'expired' }); });
  });
});

describe('frames', () => {
  const frame = (name: string, body: unknown) => mapFrame(name, JSON.stringify(body));
  it('maps roles, tiers and expects', () => {
    expect(frame('message', { seq: 2, role: 'person', text: 'hi' })).toEqual([{ type: 'message', id: 's2', from: 'agent', text: 'hi' }]);
    expect(frame('state', { state: 'ai', verification: 'voice_verified', expect: 'code' })).toEqual([
      { type: 'verification', tier: 'voice_verified' },
      { type: 'expect', kind: 'code' },
      { type: 'agent', state: 'left' }, // 'ai': the assistant has the chat
    ]);
    expect(frame('state', { state: 'ai', verification: 'strong_verified' })).toEqual([{ type: 'verification', tier: 'strong_verified' }, { type: 'agent', state: 'left' }]);
    expect(frame('state', { state: 'ai', expect: 'none' })).toEqual([{ type: 'expect', kind: null }, { type: 'agent', state: 'left' }]);
    expect(frame('state', { state: 'queued', queue_position: 2, eta_minutes: 1 })).toEqual([{ type: 'queue', position: 2, etaMinutes: 1 }]);
    expect(frame('state', { state: 'person_joined', agent: 'Sam' })).toEqual([{ type: 'agent', state: 'joined', name: 'A colleague' }]); // a name in the frame is never shown (ADR 0091)
    expect(frame('state', { state: 'ended', reason: 'hangup' })).toEqual([{ type: 'ended' }]);
    expect(frame('state', { state: 'ended', reason: 'staff_end' })).toEqual([{ type: 'ended', reason: 'staff_end' }]); // the one end the page words
    expect(frame('state', { state: 'ended', reason: 'anything else' })).toEqual([{ type: 'ended' }]);
  });
  it('maps the escalation states call-state sends: queued without a position, a person with no name, back to the assistant', () => {
    expect(frame('state', { state: 'queued', channel: 'chat', verification: 'unverified' })).toEqual([{ type: 'queue' }]);
    expect(frame('state', { state: 'person_joined', channel: 'chat' })).toEqual([{ type: 'agent', state: 'joined', name: 'A colleague' }]);
    expect(frame('state', { state: 'person_left', channel: 'chat' })).toEqual([{ type: 'agent', state: 'left' }]);
    expect(frame('state', { state: 'ai', channel: 'chat' })).toEqual([{ type: 'agent', state: 'left' }]); // a queue that timed out clears
    expect(frame('state', { state: 'voice_leg', channel: 'chat+voice' })).toEqual([{ type: 'agent', state: 'left' }]); // the same with a voice leg
  });
  it('ignores junk and unknown tiers', () => {
    expect(mapFrame('message', 'not json')).toEqual([]);
    expect(frame('state', { state: 'ai', verification: 'god_mode' })).toEqual([{ type: 'agent', state: 'left' }]); // no verification event
    expect(frame('message', { seq: 'x', role: 'assistant', text: 'a' })).toEqual([]);
    expect(frame('other', {})).toEqual([]);
  });
});

describe('call', () => {
  const joinOk = () => {
    const calls: { url: string; token: string }[] = [];
    let hooks: RoomHooks | undefined;
    const handle = { setMuted: vi.fn(() => Promise.resolve()), leave: vi.fn(() => Promise.resolve()) };
    const join: JoinRoom = (url, token, h) => {
      calls.push({ url, token });
      hooks = h;
      h.onMicGranted();
      h.onConnected();
      return Promise.resolve(handle);
    };
    return { join, calls, handle, hooks: () => hooks };
  };
  const tokenRoute = { 'POST /customer/call/token': () => json(200, { token: 'tok123', livekit_url: 'ws://call.localhost:9980' }) };

  it('the room hook onExpect becomes an expect event, and the keypad send on a call clears it', async () => {
    const room = joinOk();
    const { transport, events } = make({ ...tokenRoute, 'POST /customer/keypad': () => json(200, {}) }, { join: room.join });
    await transport.start('call', 'main');
    room.hooks()?.onExpect('pin');
    expect(events.at(-1)).toEqual({ type: 'expect', kind: 'pin' });
    await transport.keypad({ pin: '4821', customerId: 'C1042', cardLast4: '7788' });
    expect(events.at(-1)).toEqual({ type: 'expect', kind: null });
  });
  it('start(call) asks for a token, joins with it and reports prompt, connecting, live', async () => {
    const room = joinOk();
    const { transport, events } = make(tokenRoute, { join: room.join });
    await transport.start('call', 'main');
    expect(room.calls).toEqual([{ url: 'ws://call.localhost:9980', token: 'tok123' }]);
    expect(events.map((e) => (e.type === 'call' ? e.state : e.type === 'mic' ? `mic:${e.status}` : e.type))).toEqual(['started', 'mic:prompt', 'connecting', 'live']);
  });
  it('mic denied is the denied state, not a failure page', async () => {
    const join: JoinRoom = () => Promise.reject(Object.assign(new Error('mic_denied'), { name: 'MicDeniedError' }));
    const { transport, events } = make(tokenRoute, { join });
    await transport.start('call', 'main');
    expect(events).toContainEqual({ type: 'mic', status: 'denied' });
    expect(events.some((e) => e.type === 'failed')).toBe(false);
  });
  it('a join failure is the unavailable page', async () => {
    const { transport, events } = make(tokenRoute, { join: () => Promise.reject(new Error('ws down')) });
    await transport.start('call', 'main');
    expect(events).toContainEqual({ type: 'failed', code: 'unavailable', start: true });
  });
  it('reconnect events map to reconnecting and back to live', async () => {
    const room = joinOk();
    const { transport, events } = make(tokenRoute, { join: room.join });
    await transport.start('call', 'main');
    room.hooks()?.onReconnecting();
    room.hooks()?.onReconnected();
    expect(events.slice(-2)).toEqual([{ type: 'call', state: 'reconnecting' }, { type: 'call', state: 'live' }]);
  });
  it('switching never creates a second session; call to chat leaves the room, chat to call gets a token', async () => {
    const room = joinOk();
    const { gw, transport, events } = make({ ...tokenRoute, 'POST /customer/chat/switch': () => json(200, {}) }, { join: room.join });
    await transport.start('call', 'main');
    await transport.switchChannel('chat');
    expect(room.handle.leave).toHaveBeenCalledOnce();
    await transport.switchChannel('call');
    expect(gw.count('POST /customer/session')).toBe(1);
    expect(gw.count('POST /customer/chat/switch')).toBe(1);
    expect(gw.count('POST /customer/call/token')).toBe(2);
    expect(events.filter((e) => e.type === 'switched').map((e) => (e as { to: string }).to)).toEqual(['chat', 'call']);
  });
  it('mute goes to the room', async () => {
    const room = joinOk();
    const { transport } = make(tokenRoute, { join: room.join });
    await transport.start('call', 'main');
    await transport.mute(true);
    expect(room.handle.setMuted).toHaveBeenCalledWith(true);
  });
});

describe('no phone', () => {
  it('the real transport object has no phone or demo member', () => {
    const t = createRealTransport();
    const keys = Object.keys(t).map((k) => k.toLowerCase());
    expect(keys.filter((k) => /phone|demo|otp/.test(k))).toEqual([]);
    expect('phone' in t).toBe(false);
    expect('demoPhone' in t).toBe(false);
  });
});

describe('expectFrom: the agent participant\'s synapse.expect attribute', () => {
  it('opens on pin from the agent only', () => {
    expect(expectFrom(ParticipantKind.AGENT, { 'synapse.expect': 'pin' })).toBe('pin');
    expect(expectFrom(ParticipantKind.STANDARD, { 'synapse.expect': 'pin' })).toBeUndefined();
    expect(expectFrom(ParticipantKind.INGRESS, { 'synapse.expect': 'pin' })).toBeUndefined();
  });
  it('an empty value closes, an unknown value is none, another attribute is not heard', () => {
    expect(expectFrom(ParticipantKind.AGENT, { 'synapse.expect': '' })).toBeNull();
    expect(expectFrom(ParticipantKind.AGENT, { 'synapse.expect': 'dob' })).toBeNull();
    expect(expectFrom(ParticipantKind.AGENT, { 'synapse.expect': '4821 pin' })).toBeNull();
    expect(expectFrom(ParticipantKind.AGENT, { 'synapse.agent': 'lost_card' })).toBeUndefined();
  });
});
