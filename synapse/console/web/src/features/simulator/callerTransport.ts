import { fixtureMode } from '@/api/mode';
import { createFixtureCaller } from './fixtureCaller';
import { createRealCaller } from './realCaller';

export type Channel = 'call' | 'chat';
/** call-state's store.END_REASONS, plus `lost` (the page's own: the connection dropped). */
export type EndReason = 'hangup' | 'caller_left' | 'goodbye' | 'lapse' | 'turn_limit' | 'no_colleague' | 'flow_end' | 'agent_fault'
  | 'observer_end' | 'staff_end' | 'closed' | 'expired' | 'lost';
/** No `system`: those lines are made by the page itself, never by the far side. */
export type Sender = 'ai' | 'you' | 'person';

export interface CallerMessage {
  readonly id: string;
  readonly from: Sender;
  readonly text: string;
  /** Epoch ms. */
  readonly at: number;
}

export type CallerEvent =
  | { readonly type: 'progress'; readonly step: number }
  | { readonly type: 'message'; readonly message: CallerMessage }
  | { readonly type: 'personJoined'; readonly name?: string; readonly at: number }
  | { readonly type: 'personLeft'; readonly at: number }
  | { readonly type: 'voiceLeg'; readonly at: number }
  | { readonly type: 'typing'; readonly on: boolean }
  | { readonly type: 'ended'; readonly reason: EndReason };

export interface VerifyInput {
  readonly pin?: string;
  readonly card_last4?: string;
  /** Chat only, step 1: the date of birth as YYYY-MM-DD. The bank then sends a one-time code. */
  readonly dob?: string;
  /** Chat only, step 2: the 6-digit one-time code. */
  readonly code?: string;
}

/** Why a transport call failed, in terms the page can explain. `ref` is the support reference. */
export type FailureKind = 'mic' | 'service' | 'signedout' | 'session';

/** A refusal the page can explain in its own words: `rate` is 429, `size` is 413. The kind stays `service`. */
export type Limit = 'rate' | 'size';

export class TransportError extends Error {
  /** `line` is the server's fixed refusal text, to show as a line in the chat. */
  constructor(readonly kind: FailureKind, readonly ref?: string, readonly line?: string, readonly limit?: Limit) {
    super(`caller transport: ${kind}`);
  }
}

/** The one seam between the caller page and whatever carries the call or chat. */
export interface CallerTransport {
  /** The names the demo offers for "Pretend to be" (never ids); empty when the demo cannot say. `create`'s `customer` is one of them, or '' for none. */
  callers(): Promise<readonly string[]>;
  create(channel: Channel, line: string, customer: string): Promise<{ readonly ref: string }>;
  send(text: string): Promise<void>;
  /** `signal` aborts a switch the caller backed out of: a room joined after that is left, so the mic is not left on. */
  switchToCall(signal?: AbortSignal): Promise<void>;
  /** The PIN and last 4 go here and nowhere else: never as a chat message. */
  verify(input: VerifyInput): Promise<{ readonly ok: boolean; /** Chat step 1 worked: ask for the code. */ readonly codeSent?: true; /** The caller's ids could not be found, so nothing was sent. */ readonly unavailable?: true }>;
  /** The chosen customer's card last 4 for the "Pretend to be" card; undefined when the demo cannot say. Never the customer id. */
  identity?(): Promise<{ readonly card_last4: string } | undefined>;
  /** Rejects when the microphone could not be changed. */
  mute(on: boolean): Promise<void>;
  hangup(): Promise<void>;
  subscribe(listener: (event: CallerEvent) => void): () => void;
}

let factory: (() => CallerTransport) | undefined;

/** Tests inject their own transport; `undefined` restores the default. */
export function setCallerTransportFactory(next: (() => CallerTransport) | undefined): void {
  factory = next;
}

export function newCallerTransport(): CallerTransport {
  if (factory) return factory();
  return fixtureMode ? createFixtureCaller() : createRealCaller();
}
