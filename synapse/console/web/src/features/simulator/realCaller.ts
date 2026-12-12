import { getCsrfToken } from '@/api/client';
import { callerEndpoints, KEYPAD_HEADER } from './callerEndpoints';
import { joinRoom as joinLivekit, MicDeniedError, type JoinRoom, type RoomHandle } from './livekit';
import { TransportError, type CallerEvent, type CallerTransport, type EndReason, type Sender } from './callerTransport';

export interface RealCallerOptions {
  readonly fetch?: typeof fetch;
  /** Wait before reconnect number `attempt` (1-based), in ms. */
  readonly backoff?: (attempt: number) => number;
  readonly maxRetries?: number;
  /** The voice room. Tests pass a fake; the default loads livekit-client on first use. */
  readonly joinRoom?: JoinRoom;
}

const ROLES: Readonly<Record<string, Sender>> = { caller: 'you', assistant: 'ai', person: 'person' };
const REASONS: ReadonlySet<string> = new Set<EndReason>([
  'hangup', 'caller_left', 'goodbye', 'lapse', 'turn_limit', 'no_colleague', 'flow_end', 'agent_fault', 'observer_end', 'staff_end', 'closed', 'expired', 'lost',
]);
/** Plain-words failure for a refused request. The console's error is `{error:{code,message,ref}}`; 409 and 422 show its message as a line. */
async function refusal(res: Response): Promise<TransportError> {
  const { error } = (await res.json().catch(() => ({}))) as { error?: { message?: unknown; ref?: unknown } | null };
  const line = typeof error?.message === 'string' ? error.message.trim().slice(0, 300) || undefined : undefined;
  const ref = typeof error?.ref === 'string' ? error.ref.slice(0, 64) : undefined;
  if (res.status === 401 || res.status === 403) return new TransportError('signedout', ref);
  if (res.status === 404 || res.status === 410) return new TransportError('session', ref); // 410: the call expired
  // 409: usually this message was refused (for example during a hand-off). call-state also answers a send to an ended chat with 409 "This chat has ended.": that is the end of the session
  if (res.status === 409) return line && /\bended\b/i.test(line) ? new TransportError('session', ref, line) : new TransportError('service', ref, line);
  if (res.status === 422) return new TransportError('service', ref, line);
  if (res.status === 429) return new TransportError('service', ref, undefined, 'rate');
  if (res.status === 413) return new TransportError('service', ref, undefined, 'size');
  return new TransportError('service', ref);
}

/** Parses an SSE byte stream into `{event, data}` records (the id is the message seq, read from the data). Comments (pings) are skipped. */
async function* sse(body: ReadableStream<Uint8Array>): AsyncGenerator<{ event: string; data: string }> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  let rec = { event: 'message', data: '' };
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) return;
      buffer += decoder.decode(value, { stream: true });
      let nl: number;
      while ((nl = buffer.indexOf('\n')) >= 0) {
        const line = buffer.slice(0, nl).replace(/\r$/, '');
        buffer = buffer.slice(nl + 1);
        if (line === '') {
          if (rec.data !== '') yield rec;
          rec = { event: 'message', data: '' };
        } else if (!line.startsWith(':')) {
          const colon = line.indexOf(':');
          const field = colon < 0 ? line : line.slice(0, colon);
          const val = colon < 0 ? '' : line.slice(colon + 1).replace(/^ /, '');
          if (field === 'event') rec.event = val;
          else if (field === 'data') rec.data += (rec.data ? '\n' : '') + val;
        }
      }
    }
  } finally {
    void reader.cancel().catch(() => undefined);
  }
}

/** The live transport: chat and voice, both through the console's /api/sim routes. Voice media goes to LiveKit with the token those routes return. */
export function createRealCaller({ fetch: doFetch = (...a) => fetch(...a), backoff = (n) => 500 * n, maxRetries = 3, joinRoom = joinLivekit }: RealCallerOptions = {}): CallerTransport {
  const listeners = new Set<(event: CallerEvent) => void>();
  const emit = (event: CallerEvent) => { listeners.forEach((l) => { l(event); }); };
  let callId: string | undefined;
  let token: string | undefined; // in memory only
  let lastSeq = -1;
  let lastState: string | undefined;
  let customerName = '';
  let identities: Promise<Map<string, { customer_id: string; card_last4: string }>> | undefined;
  let joined = false;
  let voice = false;
  let room: RoomHandle | undefined;
  let closed = false;
  const abort = new AbortController();

  const isClosed = () => closed; // a function, so TypeScript does not narrow `closed` across awaits
  const call = (path: string, body?: unknown, stay?: AbortSignal) => {
    const headers: Record<string, string> = { 'Content-Type': 'application/json' };
    if (token) headers[KEYPAD_HEADER] = token;
    const csrf = getCsrfToken();
    if (csrf !== undefined) headers['X-CSRF-Token'] = csrf;
    return doFetch(path, { method: 'POST', signal: stay ? AbortSignal.any([abort.signal, stay]) : abort.signal, headers, ...(body === undefined ? {} : { body: JSON.stringify(body) }) });
  };
  /** The demo route's callers by name. Invalid entries are dropped; a repeated name (valid or not) fails the whole response (empty). An empty result (any failure, wrong shape) is not cached: the next call retries. A non-empty one is cached for the page. */
  const loadIdentities = () => {
    if (identities) return identities;
    const p = (async () => {
      const found = new Map<string, { customer_id: string; card_last4: string }>();
      let duplicate = false;
      try {
        const res = await doFetch(callerEndpoints.demoCallers, { signal: abort.signal });
        const list = res.status === 200 ? ((await res.json()) as { callers?: unknown }).callers : undefined;
        const raw: unknown[] = Array.isArray(list) ? list : [];
        const names = raw.map((c) => (c as { name?: unknown } | null)?.name).filter((n) => typeof n === 'string');
        if (new Set(names).size < names.length) duplicate = true; // before validating: an invalid twin still makes the name ambiguous
        for (const c of duplicate ? [] : raw) {
          const { name, customer_id, card_last4 } = (c ?? {}) as Record<string, unknown>;
          if ([name, customer_id].every((v) => typeof v === 'string' && v.length > 0 && v.length <= 64) && typeof card_last4 === 'string' && /^[0-9]{4}$/.test(card_last4)) {
            found.set(name as string, { customer_id: customer_id as string, card_last4 });
          }
        }
      } catch { /* unavailable, retried next time */ }
      return duplicate ? new Map<string, { customer_id: string; card_last4: string }>() : found;
    })();
    identities = p;
    void p.then((m) => { if (!m.size && identities === p) identities = undefined; });
    return p;
  };
  const findWho = async () => (await loadIdentities()).get(customerName);
  const leaveRoom = () => { const r = room; room = undefined; void r?.leave().catch(() => undefined); };
  const finish = (reason: EndReason) => { if (closed) return; closed = true; abort.abort(); leaveRoom(); emit({ type: 'ended', reason }); };

  const onEvent = (name: string, raw: string) => {
    let data: { role?: unknown; seq?: unknown; text?: unknown; ts?: unknown; state?: unknown; reason?: unknown };
    try { data = JSON.parse(raw) as typeof data; } catch { return; }
    if (name === 'message') {
      const from = typeof data.role === 'string' ? ROLES[data.role] : undefined;
      const { seq, text, ts } = data;
      if (!from || typeof seq !== 'number' || typeof text !== 'string' || seq <= lastSeq) return;
      lastSeq = seq;
      const at = Date.parse(String(ts));
      emit({ type: 'message', message: { id: `s${String(seq)}`, from, text, at: Number.isNaN(at) ? Date.now() : at } });
    } else if (name === 'state') {
      // `ai` has no page event; unknown states are ignored.
      const repeat = data.state === lastState;
      if (typeof data.state === 'string') lastState = data.state;
      if (repeat) return;
      if (data.state === 'person_joined') { joined = true; emit({ type: 'personJoined', at: Date.now() }); }
      else if (data.state === 'person_left' || data.state === 'queued') { if (joined) emit({ type: 'personLeft', at: Date.now() }); joined = false; } // queued after a person: a transfer
      else if (data.state === 'voice_leg') emit({ type: 'voiceLeg', at: Date.now() });
      else if (data.state === 'ended') finish(typeof data.reason === 'string' && REASONS.has(data.reason) ? (data.reason as EndReason) : 'closed');
    }
  };

  async function follow(id: string): Promise<void> {
    for (let tries = 0; !isClosed();) {
      try {
        const headers: Record<string, string> = { Accept: 'text/event-stream', [KEYPAD_HEADER]: token ?? '' };
        if (lastSeq >= 0) headers['Last-Event-ID'] = String(lastSeq);
        const res = await doFetch(callerEndpoints.stream(id), { signal: abort.signal, headers });
        if (!res.ok || !res.body) {
          if (res.status >= 400 && res.status < 500 && res.status !== 408 && res.status !== 429) { finish('closed'); return; }
        } else {
          for await (const rec of sse(res.body)) { tries = 0; onEvent(rec.event, rec.data); if (isClosed()) return; }
        }
      } catch {
        if (isClosed()) return;
      }
      if (++tries > maxRetries) { finish('lost'); return; }
      await new Promise((r) => setTimeout(r, backoff(tries)));
    }
  }

  /** Joins the voice room. The microphone prompt shows here; a refusal is the `mic` failure. */
  const enter = async (url: unknown, jwt: unknown, signal?: AbortSignal) => {
    if (typeof url !== 'string' || typeof jwt !== 'string') throw new TransportError('service', callId);
    if (signal?.aborted) throw new TransportError('service', callId); // Stay was pressed before the join: no room, no microphone prompt
    try {
      room = await joinRoom(url, jwt, () => { finish('lost'); });
    } catch (error) {
      throw new TransportError(error instanceof MicDeniedError ? 'mic' : 'service', callId);
    }
    if (isClosed() || signal?.aborted) leaveRoom();
    if (signal?.aborted) throw new TransportError('service', callId);
    voice = true;
  };

  return {
    callers: async () => [...(await loadIdentities()).keys()],
    async create(channel, line, customer) {
      const res = await call(callerEndpoints.create, { line, channel: channel === 'call' ? 'voice' : 'chat' }).catch(() => { throw new TransportError('service'); });
      if (!res.ok) throw await refusal(res);
      const made = (await res.json().catch(() => ({}))) as { call_id?: unknown; keypad_token?: unknown; token?: unknown; livekit?: { ws_url?: unknown } | null };
      if (typeof made.call_id !== 'string' || typeof made.keypad_token !== 'string') throw new TransportError('service');
      callId = made.call_id;
      customerName = customer;
      token = made.keypad_token;
      if (channel === 'chat') { void follow(callId); return { ref: callId }; }
      emit({ type: 'progress', step: 1 });
      try {
        await enter(made.livekit?.ws_url, made.token);
      } catch (error) {
        await call(callerEndpoints.end(callId)).catch(() => undefined);
        throw error;
      }
      return { ref: callId };
    },
    async send(text) {
      if (!callId) throw new TransportError('session');
      const res = await call(callerEndpoints.send(callId), { text }).catch(() => { throw new TransportError('service'); });
      if (!res.ok) throw await refusal(res);
    },
    async switchToCall(signal) {
      if (!callId) throw new TransportError('session');
      const res = await call(callerEndpoints.voiceLeg(callId), undefined, signal).catch(() => { throw new TransportError('service'); });
      if (!res.ok) throw await refusal(res);
      const leg = (await res.json().catch(() => ({}))) as { token?: unknown; livekit?: { ws_url?: unknown } | null };
      await enter(leg.livekit?.ws_url, leg.token, signal);
    },
    async identity() {
      // Only the last 4: the customer id stays inside this file.
      const card_last4 = (await findWho())?.card_last4;
      return card_last4 === undefined ? undefined : { card_last4 };
    },
    async verify(input) {
      if (!callId) throw new TransportError('session');
      const who = await findWho();
      if (!who) return { ok: false, unavailable: true };
      const post = (path: string, body: unknown) => call(path, body).catch(() => { throw new TransportError('service'); });
      // Chat: date of birth first (a code is sent), then the code. Voice: the keypad route. Any non-200 is the uniform cannot-verify answer.
      if (!voice && input.dob !== undefined) {
        const res = await post(callerEndpoints.verifyStart(callId), { customer_id: who.customer_id, dob: input.dob });
        const body = res.status === 200 ? ((await res.json().catch(() => ({}))) as { sent?: unknown } | null) : null;
        return body?.sent === true ? { ok: false, codeSent: true } : { ok: false };
      }
      if (!voice && input.code !== undefined) {
        const res = await post(callerEndpoints.verifyCode(callId), { code: input.code });
        const body = res.status === 200 ? ((await res.json().catch(() => ({}))) as { verified?: unknown }) : {};
        return { ok: body.verified === true };
      }
      const res = await post(callerEndpoints.verify(callId), { pin: input.pin, card_last4: input.card_last4, customer_id: who.customer_id });
      const body = res.status === 200 ? ((await res.json().catch(() => ({}))) as { state?: unknown }) : {};
      return { ok: body.state === 'verified' };
    },
    async mute(on) {
      if (!room) throw new TransportError('service');
      await room.setMuted(on);
    },
    async hangup() {
      const id = callId;
      if (id && !isClosed()) await call(callerEndpoints.end(id)).catch(() => undefined);
      closed = true;
      leaveRoom();
      abort.abort();
    },
    subscribe: (listener) => { listeners.add(listener); return () => { listeners.delete(listener); }; },
  };
}
