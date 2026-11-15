import { TransportError, type ErrorCode } from './types';

export interface SseRecord {
  readonly event: string;
  readonly data: string;
  readonly id: string | undefined;
}

/** Parses an SSE byte stream into records. Comment lines (pings) are skipped. */
export async function* parseSse(body: ReadableStream<Uint8Array>): AsyncGenerator<SseRecord> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  let rec: { event: string; data: string; id: string | undefined } = { event: 'message', data: '', id: undefined };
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
          rec = { event: 'message', data: '', id: undefined };
        } else if (!line.startsWith(':')) {
          const colon = line.indexOf(':');
          const field = colon < 0 ? line : line.slice(0, colon);
          const val = colon < 0 ? '' : line.slice(colon + 1).replace(/^ /, '');
          if (field === 'event') rec.event = val;
          else if (field === 'id') rec.id = val;
          else if (field === 'data') rec.data += (rec.data ? '\n' : '') + val;
        }
      }
    }
  } finally {
    void reader.cancel().catch(() => undefined);
  }
}

export interface FollowOptions {
  /** Opens the stream. `lastId` is sent as `Last-Event-ID` so a dropped stream resumes without loss. */
  readonly open: (lastId: string | undefined, signal: AbortSignal) => Promise<Response>;
  readonly onRecord: (record: SseRecord) => void;
  /** Called once when the stream cannot continue. */
  readonly onGiveUp: (code: ErrorCode) => void;
  readonly signal: AbortSignal;
  readonly backoff?: (attempt: number) => number;
  readonly maxRetries?: number;
}

/** Follows the stream, retrying with backoff and resuming from the last id seen. */
export async function follow({ open, onRecord, onGiveUp, signal, backoff = (n) => 500 * n, maxRetries = 4 }: FollowOptions): Promise<void> {
  const stopped = () => signal.aborted;
  let lastId: string | undefined;
  for (let tries = 0; !stopped(); ) {
    try {
      const res = await open(lastId, signal);
      if (res.status === 410) {
        onGiveUp('expired');
        return;
      }
      if (res.ok && res.body) {
        for await (const rec of parseSse(res.body)) {
          tries = 0;
          if (rec.id !== undefined) lastId = rec.id;
          onRecord(rec);
          if (stopped()) return;
        }
      } else if (res.status >= 400 && res.status < 500 && res.status !== 429) {
        onGiveUp('unavailable');
        return;
      }
    } catch (error) {
      if (stopped() || error instanceof TransportError) return;
    }
    if (++tries > maxRetries) {
      onGiveUp('unavailable');
      return;
    }
    await new Promise((resolve) => setTimeout(resolve, backoff(tries)));
  }
}
