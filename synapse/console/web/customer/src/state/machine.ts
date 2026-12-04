/**
 * The page's state machine: a pure reducer over transport events and a few UI actions.
 * The verification tier is set only by the transport `verification` event. No secret value is ever an action or a field here.
 */
import { t } from '../messages';
import type { Channel, ErrorCode, Expect, From, Grounding, Tier, TransportEvent, VoiceStatus } from '../transport/types';

export type CallPhase = 'idle' | 'perm' | 'denied' | 'connecting' | 'live' | 'hold' | 'agent' | 'recon' | 'ended';

export interface Item {
  readonly id: string;
  readonly from: From;
  readonly text: string;
  readonly secret: boolean;
  readonly grounding?: Grounding;
  readonly seg?: string;
  /** Cut off when the caller spoke: the text ends where the audio ended. */
  readonly truncated?: boolean;
}

/** A line still being spoken: one per speaker, replaced whole. `age`: ticks since speaking went off, for the 10 s orphan rule. */
export interface LivePartial {
  readonly from: From;
  readonly seg: string;
  readonly rev: number;
  readonly text: string;
  readonly held: boolean;
  readonly age: number;
}
/** Ticks (seconds) a partial outlives its speaker's speaking frame before it is dropped as an orphan. */
const ORPHAN_TICKS = 10;

export interface State {
  readonly page: 'ok' | 'down' | 'expired';
  readonly tab: Channel;
  readonly line: string;
  readonly ref: string | null;
  readonly mode: Channel | null;
  readonly done: boolean;
  readonly tier: Tier;
  readonly call: CallPhase;
  readonly ctx: boolean;
  readonly muted: boolean;
  readonly seconds: number;
  readonly queue: { readonly position?: number; readonly etaMinutes?: number } | null;
  readonly agent: string | null;
  readonly items: readonly Item[];
  readonly partials: readonly LivePartial[];
  readonly speaking: Readonly<Partial<Record<From, boolean>>>;
  readonly typing: boolean;
  readonly expect: Expect;
  readonly secretNote: { readonly reason: 'wrong' | 'dead'; readonly attemptsLeft?: number } | null;
  readonly chatEnded: boolean;
  /** A person ended the call (staff_end). The room's close and the stream's frame arrive in either order: once seen, it stays. */
  readonly endedBy: 'staff' | null;
  readonly warn: boolean;
  readonly error: ErrorCode | null;
  readonly feedback: 'open' | 'sent';
  readonly forgot: boolean;
  readonly voice: VoiceStatus | null;
}

export const initial: State = {
  page: 'ok', tab: 'call', line: 'main', ref: null, mode: null, done: false, tier: 'none', call: 'idle', ctx: false, muted: false,
  seconds: 0, queue: null, agent: null, items: [], partials: [], speaking: {}, typing: false, expect: null, secretNote: null, chatEnded: false, endedBy: null, warn: false,
  error: null, feedback: 'open', forgot: false, voice: null,
};

export type UiAction =
  | { readonly type: 'line'; readonly key: string }
  | { readonly type: 'tab'; readonly tab: Channel }
  | { readonly type: 'call_requested' }
  | { readonly type: 'muted'; readonly on: boolean }
  | { readonly type: 'tick' }
  | { readonly type: 'dismiss_error' }
  | { readonly type: 'dismiss_warn' }
  | { readonly type: 'dismiss_queue' }
  | { readonly type: 'new_session' }
  | { readonly type: 'voice_forgotten' }
  | { readonly type: 'feedback_sent' };

export type Action = TransportEvent | UiAction;

/** True while a session exists and has not ended. */
export const isActive = (s: State): boolean => s.ref !== null && !s.done;

/** The call face when connected: a person, the queue or the assistant. */
function liveFace(s: State): CallPhase {
  return s.agent !== null ? 'agent' : s.queue ? 'hold' : 'live';
}

const sys = (s: State, text: string): State => ({ ...s, items: [...s.items, { id: `sys${String(s.items.length)}`, from: 'system', text, secret: false }] });

function session(s: State, e: TransportEvent): State {
  switch (e.type) {
    case 'switched': {
      const next = { ...s, mode: e.to, tab: e.to };
      if (e.to === 'call') return { ...next, call: 'connecting', ctx: true };
      return sys({ ...next, call: 'idle', ctx: false, queue: null, agent: null }, t('s_switched'));
    }
    case 'mic':
      return { ...s, call: e.status === 'prompt' ? 'perm' : 'denied' };
    case 'call':
      if (e.state === 'connecting') return { ...s, call: 'connecting' };
      if (e.state === 'reconnecting') return { ...s, call: 'recon' };
      return { ...s, call: liveFace(s) };
    case 'queue': {
      const queue = { ...(e.position === undefined ? {} : { position: e.position }), ...(e.etaMinutes === undefined ? {} : { etaMinutes: e.etaMinutes }) };
      const live = s.call === 'live' || s.call === 'hold' || s.call === 'agent';
      return { ...s, queue, agent: null, call: live && s.mode === 'call' ? 'hold' : s.call }; // queued again (a transfer): nobody is with the customer
    }
    case 'agent':
      if (e.state === 'joined' && s.agent === e.name) return s;
      if (e.state === 'left') {
        // also the assistant taking a timed-out queue back: the banner goes; the line only when a person was here, so a repeat adds none
        const back = { ...s, agent: null, queue: null, call: s.call === 'agent' || s.call === 'hold' ? 'live' as const : s.call };
        return s.agent === null ? back : sys(back, t('s_left'));
      }
      return sys({ ...s, agent: e.name, queue: null, call: s.mode === 'call' && s.call !== 'recon' ? 'agent' : s.call }, t('s_joined', e.name));
    case 'message': {
      // The final takes its partial's place in the same step.
      const partials = e.seg === undefined ? s.partials : s.partials.filter((p) => p.seg !== e.seg);
      if (s.items.some((i) => i.id === e.id)) return partials === s.partials ? s : { ...s, partials };
      const item = { id: e.id, from: e.from, text: e.text, secret: e.secret === true, ...(e.grounding ? { grounding: e.grounding } : {}), ...(e.seg === undefined ? {} : { seg: e.seg }), ...(e.truncated ? { truncated: true } : {}) };
      return { ...s, items: [...s.items, item], partials };
    }
    case 'partial': {
      if (s.items.some((i) => i.seg === e.seg)) return s; // already final
      const old = s.partials.find((p) => p.from === e.from);
      if (old?.seg === e.seg && e.rev <= old.rev) return s;
      const next: LivePartial = { from: e.from, seg: e.seg, rev: e.rev, text: e.text, held: e.held, age: 0 };
      return { ...s, partials: old ? s.partials.map((p) => (p === old ? next : p)) : [...s.partials, next] };
    }
    case 'speaking':
      return { ...s, speaking: { ...s.speaking, [e.from]: e.on } };
    case 'typing':
      return { ...s, typing: e.on };
    case 'verification':
      return { ...s, tier: e.tier };
    case 'voice':
      return { ...s, voice: e.status };
    case 'expect':
      return { ...s, expect: e.kind, secretNote: e.kind === s.expect ? s.secretNote : null }; // a repeat frame keeps the step and its note
    case 'secret_error':
      return { ...s, secretNote: e.attemptsLeft === undefined ? { reason: e.reason } : { reason: e.reason, attemptsLeft: e.attemptsLeft } };
    case 'idle_warning':
      return { ...s, warn: e.on };
    case 'ended':
      return {
        ...s, done: true, typing: false, expect: null, queue: null, warn: false, partials: [], speaking: {},
        call: s.mode === 'call' ? 'ended' : s.call, chatEnded: s.mode === 'chat' ? true : s.chatEnded,
        endedBy: e.reason === 'staff_end' ? 'staff' : s.endedBy,
      };
    default:
      return s;
  }
}

export function reduce(s: State, a: Action): State {
  switch (a.type) {
    case 'line':
      return { ...s, line: a.key };
    case 'tab':
      return { ...s, tab: a.tab };
    case 'call_requested':
      return isActive(s) && s.call !== 'denied' ? { ...s, tab: 'call', call: 'connecting', ctx: true } : { ...s, tab: 'call', call: 'perm', ctx: false };
    case 'muted':
      return { ...s, muted: a.on };
    case 'tick': {
      // shortcut: the orphan clock runs on the call timer's tick, so a chat-only partial is never aged out; partials come from voice, so that is fine until chat streams them.
      const partials = s.partials.flatMap((p) => (s.speaking[p.from] === true ? [p] : p.age + 1 >= ORPHAN_TICKS ? [] : [{ ...p, age: p.age + 1 }]));
      const aged = s.partials.length === 0 ? s : { ...s, partials };
      return s.call === 'live' || s.call === 'hold' || s.call === 'agent' ? { ...aged, seconds: s.seconds + 1 } : aged;
    }
    case 'dismiss_error':
      return { ...s, error: null };
    case 'dismiss_warn':
      return { ...s, warn: false };
    case 'dismiss_queue':
      return { ...s, queue: null };
    case 'new_session':
      return { ...initial, line: s.line, tab: s.tab, forgot: s.forgot };
    case 'voice_forgotten':
      return { ...s, forgot: true, voice: 'opted_out' };
    case 'feedback_sent':
      return s.done ? { ...s, feedback: 'sent' } : s;
    case 'started':
      return isActive(s) ? s : { ...initial, line: s.line, forgot: s.forgot, ref: a.ref, mode: a.channel, tab: a.channel, call: a.channel === 'call' ? 'perm' : 'idle' };
    case 'failed':
      if (a.code === 'expired') return s.done ? s : { ...initial, line: s.line, page: 'expired' };
      if (a.code === 'unavailable' && a.start === true) return { ...s, page: 'down', call: 'idle' };
      return { ...s, error: a.code };
    case 'ended': // the stream's frame can come after the room closed and ended the session: it still says who ended it
      return isActive(s) ? session(s, a) : s.done && a.reason === 'staff_end' ? { ...s, endedBy: 'staff' } : s;
    default:
      return isActive(s) ? session(s, a) : s;
  }
}
