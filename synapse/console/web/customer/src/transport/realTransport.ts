/** The transport for the customer gateway (synapse/customer). Same-origin, cookie session, every POST carries the CSRF header. */
import { mapFrame } from './frames';
import { FALLBACK_LINES } from './lines';
import type { JoinRoom, RoomHandle } from './livekit';
import { follow } from './sse';
import { TransportError, type CallerTransport, type Tier, type Channel, type ErrorCode, type LineInfo, type TransportEvent } from './types';

export interface RealOptions {
  readonly fetch?: typeof fetch;
  readonly join?: JoinRoom;
  readonly backoff?: (attempt: number) => number;
  readonly maxRetries?: number;
  /** How often a voice call asks for its own tier (a voice call has no event stream to carry it). */
  readonly pollMs?: number;
}

const CODES: ReadonlySet<string> = new Set<ErrorCode>(['expired', 'unavailable', 'rate', 'too_long', 'refused', 'conflict', 'forbidden', 'bad_request', 'wrong_pin', 'too_many_calls']);
const BY_STATUS: Readonly<Record<number, ErrorCode>> = { 400: 'bad_request', 403: 'forbidden', 409: 'conflict', 410: 'expired', 413: 'too_long', 422: 'refused', 429: 'rate' };

/** The page's code for a refused request. Only the gateway's fixed `error` code is read: no server text travels on. */
async function refusal(res: Response): Promise<TransportError> {
  const body = (await res.json().catch(() => undefined)) as { error?: unknown } | undefined;
  const code = typeof body?.error === 'string' ? body.error : '';
  return new TransportError(CODES.has(code) ? (code as ErrorCode) : (BY_STATUS[res.status] ?? 'unavailable'));
}

const lazyJoin: JoinRoom = async (...args) => (await import('./livekit')).joinRoom(...args);

export function createRealTransport({ fetch: doFetch = (...a) => fetch(...a), join = lazyJoin, backoff, maxRetries, pollMs = 3000 }: RealOptions = {}): CallerTransport {
  const listeners = new Set<(event: TransportEvent) => void>();
  const emit = (event: TransportEvent) => {
    listeners.forEach((l) => { l(event); });
  };
  let abort = new AbortController(); // one per session: hangup aborts it, the next start makes a fresh one
  let room: RoomHandle | undefined;
  let channel: Channel | undefined;
  let following = false;
  let polling = false;

  async function api(path: string, method: 'GET' | 'POST', body?: unknown): Promise<Response> {
    const headers: Record<string, string> = { 'X-Synapse-Customer': '1' };
    if (method === 'POST') headers['Content-Type'] = 'application/json';
    const res = await doFetch(path, { method, credentials: 'same-origin', headers, ...(method === 'POST' ? { body: JSON.stringify(body ?? {}) } : {}) }).catch(() => {
      throw new TransportError('unavailable');
    });
    if (!res.ok) throw await refusal(res);
    return res;
  }

  function startStream() {
    if (following) return;
    following = true;
    void follow({
      signal: abort.signal,
      ...(backoff ? { backoff } : {}),
      ...(maxRetries === undefined ? {} : { maxRetries }),
      open: (lastId, signal) =>
        doFetch('/customer/events', { credentials: 'same-origin', signal, headers: { Accept: 'text/event-stream', ...(lastId ? { 'Last-Event-ID': lastId } : {}) } }),
      onRecord: (rec) => { mapFrame(rec.event, rec.data).forEach(emit); },
      onGiveUp: (code) => {
        following = false; // a later switch to chat may open it again
        // On a call the room carries the call: a lost transcript stream must not show an error on a healthy call.
        if (channel === 'call' && code !== 'expired') return;
        emit({ type: 'failed', code });
      },
    });
  }

  /** A voice call learns its own coarse tier here: the stream that carries it for chat does not exist for voice. Changes only. */
  function startPoll() {
    if (polling) return;
    polling = true;
    const { signal } = abort;
    let last: Tier | undefined;
    const timer = setInterval(() => {
      if (signal.aborted) { clearInterval(timer); return; }
      if (channel !== 'call') return;
      void api('/customer/verification', 'GET').then(async (res) => {
        const { verification } = (await res.json()) as { verification?: unknown };
        const tier = verification === 'unverified' ? 'none' : verification;
        if ((tier === 'none' || tier === 'voice_verified' || tier === 'strong_verified') && tier !== last) { last = tier; emit({ type: 'verification', tier }); }
      }).catch(() => undefined); // a missed poll is retried at the next tick
    }, pollMs);
  }

  async function joinCall(attempt = 0): Promise<void> {
    emit({ type: 'mic', status: 'prompt' });
    const res = await api('/customer/call/token', 'POST');
    const grant = (await res.json().catch(() => ({}))) as { token?: unknown; livekit_url?: unknown };
    if (typeof grant.token !== 'string' || typeof grant.livekit_url !== 'string') throw new TransportError('unavailable');
    try {
      room = await join(grant.livekit_url, grant.token, {
        onMicGranted: () => { emit({ type: 'call', state: 'connecting' }); },
        onConnected: () => { emit({ type: 'call', state: 'live' }); },
        onReconnecting: () => { emit({ type: 'call', state: 'reconnecting' }); },
        onReconnected: () => { emit({ type: 'call', state: 'live' }); },
        onExpect: (kind) => { emit({ type: 'expect', kind }); },
        onLost: () => {
          room = undefined;
          emit({ type: 'call', state: 'reconnecting' });
          // The room closed on us: one fresh join with a new token, else the call is over.
          if (attempt === 0) void joinCall(1).catch(() => { emit({ type: 'ended' }); });
          else emit({ type: 'ended' });
        },
      });
    } catch (error) {
      if (error instanceof Error && error.name === 'MicDeniedError') emit({ type: 'mic', status: 'denied' });
      else emit({ type: 'failed', code: 'unavailable', start: true });
    }
  }

  return {
    async lines(): Promise<readonly LineInfo[]> {
      try {
        const body = (await (await api('/customer/lines', 'GET')).json()) as { lines?: unknown };
        const rows = Array.isArray(body.lines) ? (body.lines as unknown[]) : [];
        const lines = rows.flatMap((r): LineInfo[] => {
          const { key, label } = (r ?? {}) as { key?: unknown; label?: unknown };
          return typeof key === 'string' && typeof label === 'string' ? [{ key, label }] : [];
        });
        return lines.length > 0 ? lines : FALLBACK_LINES;
      } catch {
        return FALLBACK_LINES;
      }
    },
    async start(ch, line, toNumber) {
      const res = await api('/customer/session', 'POST', toNumber === undefined ? { line, channel: ch } : { to_number: toNumber, channel: ch });
      const made = (await res.json().catch(() => ({}))) as { ref?: unknown };
      // a new session (after hangup or a server end) drops the old stream and poll and follows its own
      abort.abort();
      abort = new AbortController();
      following = false;
      polling = false;
      channel = ch;
      emit({ type: 'started', ref: typeof made.ref === 'string' ? made.ref : '', channel: ch });
      // the stream serves voice calls too: it carries the call's lines, partials and speaking frames into the one log
      startStream();
      if (ch === 'call') { await joinCall(); startPoll(); }
    },
    async send(text) {
      await api('/customer/chat/messages', 'POST', { text });
    },
    async submitSecret(_kind, value) {
      // The agent's chat gate owns verification: while its ask is open the gateway holds this message as the secret answer and the
      // transcript row (a placeholder) comes back on the stream. The kind is the gate's, not the page's.
      await api('/customer/chat/messages', 'POST', { text: value });
    },
    async speakSecret(_kind, clip) {
      const bytes = new Uint8Array(clip);
      let binary = '';
      for (let i = 0; i < bytes.length; i += 0x8000) binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
      await api('/customer/chat/voice', 'POST', { audio: btoa(binary) });
    },
    async keypad(input) {
      await api('/customer/keypad', 'POST', { customer_id: input.customerId, pin: input.pin, card_last4: input.cardLast4 });
      if (channel === 'call') emit({ type: 'expect', kind: null }); // a call has no stream to say the PIN arrived: the pad closes on send
    },
    async switchChannel(to) {
      if (to === channel && (to === 'chat' || room)) return; // a call with no room is a mic retry
      if (to === 'call') {
        if (channel !== 'call') emit({ type: 'switched', to });
        channel = to;
        await joinCall();
        startPoll();
        return;
      }
      await api('/customer/chat/switch', 'POST');
      startStream(); // a call that switches to chat gains the stream here
      await room?.leave();
      room = undefined;
      channel = to;
      emit({ type: 'switched', to });
    },
    async mute(on) {
      await room?.setMuted(on);
    },
    async hangup() {
      await api('/customer/end', 'POST');
      await room?.leave();
      room = undefined;
      abort.abort();
      emit({ type: 'ended' });
    },
    async download() {
      const res = await api('/customer/transcript', 'GET');
      return new Blob([await res.text()], { type: 'text/plain' });
    },
    async forgetVoice() {
      await api('/customer/voice/forget', 'POST');
    },
    async feedback(rating, comment) {
      await api('/customer/feedback', 'POST', { rating, comment });
    },
    subscribe(listener) {
      listeners.add(listener);
      return () => { listeners.delete(listener); };
    },
  };
}

