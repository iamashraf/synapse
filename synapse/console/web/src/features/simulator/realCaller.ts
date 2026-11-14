import { callerEndpoints, KEYPAD_HEADER } from './callerEndpoints';
import { TransportError, type CallerEvent, type CallerTransport, type EndReason, type Sender } from './callerTransport';

export interface RealCallerOptions {
  readonly fetch?: typeof fetch;
  /** Wait before reconnect number `attempt` (1-based), in ms. */
  readonly backoff?: (attempt: number) => number;
  readonly maxRetries?: number;
}

const ROLES: Readonly<Record<string, Sender>> = { caller: 'you', assistant: 'ai', person: 'person' };
const REASONS: ReadonlySet<string> = new Set<EndReason>(['hangup', 'closed', 'expired', 'lost']);
const notWired = (what: string) => Promise.reject(Object.assign(new TransportError('service'), { message: `not wired: ${what} needs livekit-client` }));

/** Plain-words failure for a refused request. 409 and 422 show the server's `detail` line. */
async function refusal(res: Response): Promise<TransportError> {
  const { detail } = (await res.json().catch(() => ({}))) as { detail?: unknown };
  const line = typeof detail === 'string' ? detail.trim().slice(0, 300) || undefined : undefined;
  if (res.status === 401 || res.status === 403) return new TransportError('signedout');
  if (res.status === 404) return new TransportError('session');
  if (res.status === 409) return new TransportError('session', undefined, line);
  if (res.status === 422) return new TransportError('service', undefined, line);
  if (res.status === 429) return new TransportError('service', undefined, undefined, 'rate');
  if (res.status === 413) return new TransportError('service', undefined, undefined, 'size');
  return new TransportError('service');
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

/**
 * The live transport. Chat is wired to the gateway; a voice call and switching to voice
 * still reject, because livekit-client is not installed.
 */
export function createRealCaller({ fetch: doFetch = (...a) => fetch(...a), backoff = (n) => 500 * n, maxRetries = 3 }: RealCallerOptions = {}): CallerTransport {
  const listeners = new Set<(event: CallerEvent) => void>();
  const emit = (event: CallerEvent) => { listeners.forEach((l) => { l(event); }); };
  let callId: string | undefined;
  let token: string | undefined; // in memory only
  let lastSeq = 0;
  let lastState: string | undefined; // the stream re-sends the current state after replay on every reconnect
  let customerName = '';
  let identities: Promise<Map<string, { customer_id: string; card_last4: string }>> | undefined;
  let joined = false;
  let closed = false;
  const abort = new AbortController();

  const isClosed = () => closed; // a function, so TypeScript does not narrow `closed` across awaits
  const call = (path: string, body?: unknown) => {
    const headers: Record<string, string> = { 'Content-Type': 'application/json' };
    if (token) headers[KEYPAD_HEADER] = token;
    return doFetch(path, { method: 'POST', signal: abort.signal, headers, ...(body === undefined ? {} : { body: JSON.stringify(body) }) });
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
  const finish = (reason: EndReason) => { if (closed) return; closed = true; abort.abort(); emit({ type: 'ended', reason }); };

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
      else if (data.state === 'person_left') { if (joined) emit({ type: 'personLeft', at: Date.now() }); joined = false; }
      else if (data.state === 'voice_leg') emit({ type: 'voiceLeg', at: Date.now() });
      else if (data.state === 'ended') finish(typeof data.reason === 'string' && REASONS.has(data.reason) ? (data.reason as EndReason) : 'closed');
    }
  };

  async function follow(id: string): Promise<void> {
    for (let tries = 0; !isClosed();) {
      try {
        const headers: Record<string, string> = { Accept: 'text/event-stream', [KEYPAD_HEADER]: token ?? '' };
        if (lastSeq) headers['Last-Event-ID'] = String(lastSeq);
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

  return {
    callers: async () => [...(await loadIdentities()).keys()],
    async create(channel, _line, customer) {
      if (channel !== 'chat') return notWired('a voice call');
      const res = await call(callerEndpoints.create, { channel: 'chat' }).catch(() => { throw new TransportError('service'); });
      if (!res.ok) throw await refusal(res);
      const made = (await res.json().catch(() => ({}))) as { call_id?: unknown; keypad_token?: unknown };
      if (typeof made.call_id !== 'string' || typeof made.keypad_token !== 'string') throw new TransportError('service');
      callId = made.call_id;
      customerName = customer;
      token = made.keypad_token;
      void follow(callId);
      return { ref: callId };
    },
    async send(text) {
      if (!callId) throw new TransportError('session');
      const res = await call(callerEndpoints.send(callId), { text }).catch(() => { throw new TransportError('service'); });
      if (!res.ok) throw await refusal(res);
    },
    switchToCall: () => notWired('switching to a call'),
    async identity() {
      // Only the last 4: the customer id stays inside this file.
      const card_last4 = (await findWho())?.card_last4;
      return card_last4 === undefined ? undefined : { card_last4 };
    },
    async verify(input) {
      if (!callId) throw new TransportError('session');
      const who = await findWho();
      if (!who) return { ok: false, unavailable: true };
      const res = await call(callerEndpoints.verify(callId), { ...input, customer_id: who.customer_id }).catch(() => { throw new TransportError('service'); });
      // Any non-200 is the uniform cannot-verify answer.
      const body = res.status === 200 ? ((await res.json().catch(() => ({}))) as { state?: unknown }) : {};
      return { ok: body.state === 'verified' };
    },
    mute: () => notWired('the microphone'),
    async hangup() {
      const id = callId;
      if (id && !isClosed()) await call(callerEndpoints.end(id)).catch(() => undefined);
      closed = true;
      abort.abort();
    },
    subscribe: (listener) => { listeners.add(listener); return () => { listeners.delete(listener); }; },
  };
}
