import type { Expect, From, Grounding, Tier, TransportEvent, VoiceStatus } from './types';

const ROLES: Readonly<Record<string, From>> = { caller: 'you', assistant: 'assistant', person: 'agent' };
const TIERS: ReadonlySet<string> = new Set<Tier>(['none', 'voice_verified', 'strong_verified']);
const VOICE: ReadonlySet<string> = new Set<VoiceStatus>(['not_enrolled', 'enrolled', 'opted_out']);
const EXPECTS: ReadonlySet<string> = new Set(['id', 'dob', 'code', 'pin']);

type Frame = Record<string, unknown>;

const str = (v: unknown): string | undefined => (typeof v === 'string' ? v : undefined);
const num = (v: unknown): number | undefined => (typeof v === 'number' && Number.isFinite(v) ? v : undefined);

function grounding(v: unknown): Grounding | undefined {
  if (typeof v !== 'object' || v === null) return undefined;
  const g = v as Frame;
  const status = str(g['status']);
  if (status !== 'answered' && status !== 'refused_below_floor') return undefined;
  // the worker sends one entry per cited passage: the page lists each document (and version) once, in first-cited order
  const docs = new Map<string, { document: string; headings: string[]; effectiveDate?: string }>();
  for (const s of Array.isArray(g['sources']) ? (g['sources'] as unknown[]) : []) {
    const o = typeof s === 'object' && s !== null ? (s as Frame) : {};
    const document = str(o['document']);
    const headingPath = str(o['heading_path']);
    const effectiveDate = str(o['effective_date']);
    if (document === undefined || headingPath === undefined) continue;
    const key = JSON.stringify([document, effectiveDate]);
    const doc = docs.get(key);
    if (!doc) docs.set(key, { document, headings: [headingPath], ...(effectiveDate === undefined ? {} : { effectiveDate }) });
    else if (!doc.headings.includes(headingPath)) doc.headings.push(headingPath);
  }
  return { status, sources: [...docs.values()] };
}

/**
 * Maps one gateway SSE frame to page events. `message` and `state` (state, channel, reason) exist on call-state today.
 * The extra `state` fields (verification, expect, queue_position, eta_minutes, on, attempts_left) are the
 * planned B9 shape: a frame without them still parses.
 */
export function mapFrame(name: string, raw: string): TransportEvent[] {
  let data: Frame;
  try {
    const parsed: unknown = JSON.parse(raw);
    if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) return [];
    data = parsed as Frame;
  } catch {
    return [];
  }
  if (name === 'message') {
    const from = ROLES[str(data['role']) ?? ''];
    const seq = num(data['seq']);
    const text = str(data['text']);
    const g = grounding(data['grounding']);
    const seg = str(data['seg']);
    return from && seq !== undefined && text !== undefined
      ? [{ type: 'message', id: `s${String(seq)}`, from, text, ...(g ? { grounding: g } : {}), ...(seg === undefined ? {} : { seg }), ...(data['truncated'] === true ? { truncated: true } : {}) }]
      : [];
  }
  if (name === 'partial') {
    const from = ROLES[str(data['role']) ?? ''];
    const seg = str(data['seg']);
    const rev = num(data['rev']);
    const text = str(data['text']);
    return from && seg !== undefined && rev !== undefined && text !== undefined ? [{ type: 'partial', from, seg, rev, text, held: data['held'] === true }] : [];
  }
  if (name === 'speaking') {
    const from = ROLES[str(data['role']) ?? ''];
    return from && typeof data['on'] === 'boolean' ? [{ type: 'speaking', from, on: data['on'] }] : [];
  }
  if (name !== 'state') return [];
  const out: TransportEvent[] = [];
  const state = str(data['state']);
  const verification = str(data['verification']);
  if (verification !== undefined && TIERS.has(verification)) out.push({ type: 'verification', tier: verification as Tier });
  const voice = str(data['voice_status']); // only these three words are read; any other field of the frame is ignored
  if (voice !== undefined && VOICE.has(voice)) out.push({ type: 'voice', status: voice as VoiceStatus });
  if ('expect' in data) {
    const kind = str(data['expect']);
    out.push({ type: 'expect', kind: kind !== undefined && EXPECTS.has(kind) ? (kind as Expect) : null });
  }
  const left = num(data['attempts_left']);
  if (state === 'secret_wrong') out.push({ type: 'secret_error', reason: 'wrong', ...(left === undefined ? {} : { attemptsLeft: left }) });
  else if (state === 'secret_dead') out.push({ type: 'secret_error', reason: 'dead' });
  else if (state === 'person_joined') out.push({ type: 'agent', state: 'joined', name: 'A colleague' }); // never a name from the frame (ADR 0091)
  else if (state === 'person_left' || state === 'ai' || state === 'voice_leg') out.push({ type: 'agent', state: 'left' }); // 'ai', 'voice_leg': the assistant has the chat, no queue, no person
  else if (state === 'queued') {
    const position = num(data['queue_position']);
    const eta = num(data['eta_minutes']);
    out.push({ type: 'queue', ...(position === undefined ? {} : { position }), ...(eta === undefined ? {} : { etaMinutes: eta }) });
  } else if (state === 'typing') out.push({ type: 'typing', on: data['on'] !== false });
  else if (state === 'idle_warning') out.push({ type: 'idle_warning', on: true });
  else if (state === 'ended') out.push(str(data['reason']) === 'staff_end' ? { type: 'ended', reason: 'staff_end' } : { type: 'ended' });
  return out;
}
