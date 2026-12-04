/** The seam between the page and the gateway. The page never decides a verification tier: it renders what `verification` says. */
export type Channel = 'call' | 'chat';
export type Tier = 'none' | 'voice_verified' | 'strong_verified';
export type SecretKind = 'id' | 'dob' | 'code';
/** What the assistant is waiting for. `pin` is entered on the keypad, never in the composer. */
export type Expect = SecretKind | 'pin' | null;
/** The gateway's `{"error": code}` values. */
export type ErrorCode = 'expired' | 'unavailable' | 'rate' | 'too_long' | 'refused' | 'conflict' | 'forbidden' | 'bad_request' | 'wrong_pin' | 'too_many_calls';

export interface LineInfo {
  readonly key: string;
  readonly label: string;
}

/** `pin`, `customerId` and `cardLast4` go to one route together. */
export interface KeypadInput {
  readonly pin: string;
  readonly customerId: string;
  readonly cardLast4: string;
}

export type From = 'assistant' | 'agent' | 'you' | 'system';

/** The server's word on voice recognition (call-state voice_status). opted_out covers declined and erased. */
export type VoiceStatus = 'not_enrolled' | 'enrolled' | 'opted_out';

/** What backed an assistant reply: the documents it cited (each once, with the headings of its cited passages), or that none had the answer. */
export interface Grounding {
  readonly status: 'answered' | 'refused_below_floor';
  readonly sources: readonly { readonly document: string; readonly headings: readonly string[]; readonly effectiveDate?: string }[];
}

export type TransportEvent =
  | { readonly type: 'started'; readonly ref: string; readonly channel: Channel }
  | { readonly type: 'switched'; readonly to: Channel }
  | { readonly type: 'mic'; readonly status: 'prompt' | 'denied' }
  | { readonly type: 'call'; readonly state: 'connecting' | 'live' | 'reconnecting' }
  | { readonly type: 'queue'; readonly position?: number; readonly etaMinutes?: number } // call-state sends no position today
  | { readonly type: 'agent'; readonly state: 'joined'; readonly name: string }
  | { readonly type: 'agent'; readonly state: 'left' }
  /** `seg` ties a final to the partial it replaces; `truncated`: the speaker was cut off and the text ends where the audio ended. */
  | { readonly type: 'message'; readonly id: string; readonly from: From; readonly text: string; readonly secret?: boolean; readonly grounding?: Grounding; readonly seg?: string; readonly truncated?: boolean }
  /** A line still being spoken, masked by the server. `held`: a tail is withheld and a neutral marker stands in for it. */
  | { readonly type: 'partial'; readonly from: From; readonly seg: string; readonly rev: number; readonly text: string; readonly held: boolean }
  | { readonly type: 'speaking'; readonly from: From; readonly on: boolean }
  | { readonly type: 'typing'; readonly on: boolean }
  | { readonly type: 'verification'; readonly tier: Tier }
  | { readonly type: 'voice'; readonly status: VoiceStatus }
  | { readonly type: 'expect'; readonly kind: Expect }
  | { readonly type: 'secret_error'; readonly reason: 'wrong' | 'dead'; readonly attemptsLeft?: number }
  | { readonly type: 'idle_warning'; readonly on: boolean }
  /** `reason`: only the end the page words differently (call-state's staff_end: the person helping ended it). */
  | { readonly type: 'ended'; readonly reason?: 'staff_end' }
  | { readonly type: 'failed'; readonly code: ErrorCode; readonly start?: boolean };

/** A refused or failed request. Carries a code only, never text from the server or the request. */
export class TransportError extends Error {
  constructor(readonly code: ErrorCode) {
    super(code);
    this.name = 'TransportError';
  }
}

export interface CallerTransport {
  lines(): Promise<readonly LineInfo[]>;
  /** Creates the session. Called once per call or chat; switching never calls it again. */
  start(channel: Channel, line: string, toNumber?: string): Promise<void>;
  send(text: string): Promise<void>;
  /** The one path for ID, date of birth and code. The value is posted once and not kept. */
  submitSecret(kind: SecretKind, value: string): Promise<void>;
  /** The same answer spoken: one 16 kHz mono PCM16 clip, posted once and not kept. The assistant's own speech-to-text reads it. */
  speakSecret(kind: SecretKind, clip: ArrayBuffer): Promise<void>;
  keypad(input: KeypadInput): Promise<void>;
  switchChannel(to: Channel): Promise<void>;
  mute(on: boolean): Promise<void>;
  hangup(): Promise<void>;
  /** The server's masked transcript. The page never builds one. */
  download(): Promise<Blob>;
  forgetVoice(): Promise<void>;
  feedback(rating: number, comment: string): Promise<void>;
  subscribe(listener: (event: TransportEvent) => void): () => void;
}

/** Demo only: the one-time code a phone would show. Not a member of any transport. */
export interface DemoPhone {
  read(): Promise<{ readonly code: string; readonly contactLast2: string } | undefined>;
}
