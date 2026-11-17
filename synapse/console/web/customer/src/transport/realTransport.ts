/** The transport for the customer gateway (synapse/customer). Same-origin, cookie session, every POST carries the CSRF header. */
import { t } from '../messages';
import { mapFrame } from './frames';
import { FALLBACK_LINES } from './lines';
import type { JoinRoom, RoomHandle } from './livekit';
import { follow } from './sse';
import { TransportError, type CallerTransport, type Channel, type ErrorCode, type LineInfo, type SecretKind, type TransportEvent } from './types';

export interface RealOptions {
  readonly fetch?: typeof fetch;
  readonly join?: JoinRoom;
  readonly backoff?: (attempt: number) => number;
  readonly maxRetries?: number;
}

const CODES: ReadonlySet<string> = new Set<ErrorCode>(['expired', 'unavailable', 'rate', 'too_long', 'refused', 'conflict', 'forbidden', 'bad_request']);
const BY_STATUS: Readonly<Record<number, ErrorCode>> = { 400: 'bad_request', 403: 'forbidden', 409: 'conflict', 410: 'expired', 413: 'too_long', 422: 'refused', 429: 'rate' };
const PLACEHOLDER: Record<SecretKind, string> = { id: t('ph_id'), dob: t('ph_dob'), code: t('ph_code') };

/** The page's code for a refused request. Only the gateway's fixed `error` code is read: no server text travels on. */
async function refusal(res: Response): Promise<TransportError> {
  const body = (await res.json().catch(() => undefined)) as { error?: unknown } | undefined;
  const code = typeof body?.error === 'string' ? body.error : '';
  return new TransportError(CODES.has(code) ? (code as ErrorCode) : (BY_STATUS[res.status] ?? 'unavailable'));
}

const lazyJoin: JoinRoom = async (...args) => (await import('./livekit')).joinRoom(...args);

export function createRealTransport({ fetch: doFetch = (...a) => fetch(...a), join = lazyJoin, backoff, maxRetries }: RealOptions = {}): CallerTransport {
  const listeners = new Set<(event: TransportEvent) => void>();
  const emit = (event: TransportEvent) => {
    listeners.forEach((l) => { l(event); });
  };
  const abort = new AbortController();
  let room: RoomHandle | undefined;
  let heldId: string | undefined; // the customer ID waits here (memory only) until the date of birth completes the one verify call
  let channel: Channel | undefined;
  let echoes = 0;
  let following = false;

  async function api(path: string, method: 'GET' | 'POST', body?: unknown): Promise<Response> {
    const headers: Record<string, string> = { 'X-Synapse-Customer': '1' };
    if (method === 'POST') headers['Content-Type'] = 'application/json';
    const res = await doFetch(path, { method, credentials: 'same-origin', headers, ...(method === 'POST' ? { body: JSON.stringify(body ?? {}) } : {}) }).catch(() => {
      throw new TransportError('unavailable');
    });
    if (!res.ok) throw await refusal(res);
    return res;
  }

  const echo = (kind: SecretKind) => {
    echoes += 1;
    emit({ type: 'message', id: `local${String(echoes)}`, from: 'you', text: PLACEHOLDER[kind], secret: true });
  };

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
      onGiveUp: (code) => { emit({ type: 'failed', code }); },
    });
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
      channel = ch;
      emit({ type: 'started', ref: typeof made.ref === 'string' ? made.ref : '', channel: ch });
      startStream();
      if (ch === 'call') await joinCall();
    },
    async send(text) {
      await api('/customer/chat/messages', 'POST', { text });
    },
    async submitSecret(kind, value) {
      if (kind === 'id') {
        heldId = value;
        echo('id');
        emit({ type: 'expect', kind: 'dob' });
        return;
      }
      if (kind === 'dob') {
        const id = heldId;
        heldId = undefined;
        if (id === undefined) throw new TransportError('bad_request');
        await api('/customer/chat/verify/start', 'POST', { customer_id: id, dob: value });
      } else {
        const res = await api('/customer/chat/verify/code', 'POST', { code: value });
        const answer = (await res.json().catch(() => ({}))) as { attempts_left?: unknown; verified?: unknown };
        if (answer.verified === false) {
          emit({ type: 'secret_error', reason: 'wrong', ...(typeof answer.attempts_left === 'number' ? { attemptsLeft: answer.attempts_left } : {}) });
        }
      }
      echo(kind);
    },
    async keypad(input) {
      if (input.dtmf !== undefined) return; // shortcut: no gateway route for menu key presses yet; the keys are not sent
      if (input.pin === undefined || input.customerId === undefined || input.cardLast4 === undefined) throw new TransportError('bad_request');
      await api('/customer/keypad', 'POST', { customer_id: input.customerId, pin: input.pin, card_last4: input.cardLast4 });
      if (channel === 'call') emit({ type: 'expect', kind: null }); // a call has no stream to say the PIN arrived: the pad closes on send
    },
    async switchChannel(to) {
      if (to === channel && (to === 'chat' || room)) return; // a call with no room is a mic retry
      if (to === 'call') {
        if (channel !== 'call') emit({ type: 'switched', to });
        channel = to;
        await joinCall();
        return;
      }
      await api('/customer/chat/switch', 'POST');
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

