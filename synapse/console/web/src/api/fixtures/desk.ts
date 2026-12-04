/** Fixture data for the agent desk (/api/agent/*): one voice offer and one chat offer with a masked history. */
const VOICE = 'a1b2c3d4e5f6';
const CHAT = 'b2c3d4e5f6a1';
/** A chat another queue's agent transferred. Offered only with `?transferred=1`, so the usual two offers stay two. */
const MOVED = 'd4e5f6a1b2c3';

/** Offers show up this long after the first look, so fixture mode shows one arriving. Tests set 0. */
let delayMs = 3000;
let firstLook: number | undefined;
const resolved = new Set<string>();
const accepted = new Set<string>();
/** The one escalation this session holds, as GET .../mine would report it after a reload. */
let held: { eid: string; wrap: boolean; body: Record<string, unknown>; movedTo?: { qid: string; name: string; eid: string; ended: boolean } } | undefined;

/** The queues a transfer can go to: two that can take the call, one with nobody signed in, one closed. */
const TARGETS = [
  { qid: 'general', name: 'General', open: true, staffed: true },
  { qid: 'cards', name: 'Cards', open: true, staffed: true },
  { qid: 'fraud', name: 'Fraud', open: true, staffed: false },
  { qid: 'billing', name: 'Billing', open: false, staffed: true },
];
/** The ways the fixture server can refuse a transfer, one per wire answer. Unset: it succeeds. Tests and the browser pass set it. */
export type TransferFailure = 'conflict' | 'bad_target' | 'target_unavailable' | 'transfer_limit' | 'rate_limited' | 'unknown' | 'down';
let transferFailure: TransferFailure | undefined;
export function setFixtureTransferFailure(failure: TransferFailure | undefined): void {
  transferFailure = failure;
}
/** A fixture answer: the status and the JSON body. */
export interface FixtureAnswer { readonly status: number; readonly body: unknown }
const refusal = (status: number, code: string, message: string): FixtureAnswer => ({ status, body: { error: { code, message, ref: 'e-7f31c2' } } });
const REFUSALS: Readonly<Record<TransferFailure, FixtureAnswer>> = {
  conflict: refusal(409, 'conflict', 'This call cannot be transferred right now.'),
  bad_target: refusal(422, 'bad_target', 'That queue cannot take a transfer.'),
  target_unavailable: refusal(409, 'target_unavailable', 'That queue cannot take the call right now.'),
  transfer_limit: refusal(409, 'transfer_limit', 'This call cannot be transferred again.'),
  rate_limited: refusal(429, 'transfer_rate_limited', 'Too many transfers. Try again in a minute.'),
  unknown: refusal(503, 'outcome_unknown', 'The transfer result is not known. Trying again is safe: it never moves the call twice.'),
  down: refusal(503, 'dependency_down', 'The service is not reachable.'),
};

/** GET .../transfer-targets: only for the person who holds the call, and only while it is live. */
export function fixtureTransferTargets(eid: string): FixtureAnswer {
  if (held?.eid !== eid || held.wrap) return REFUSALS.conflict;
  return { status: 200, body: { queues: TARGETS } };
}

/** The call's new row in the target queue has ended since (the server then answers a repeat `transferred`). */
export function setFixtureTransferredRowEnded(ended: boolean): void {
  if (held?.movedTo) held.movedTo.ended = ended;
}

/** The refusal a scenario asks for (`transfer_conflict`, `transfer_unknown`, ...). */
export function fixtureTransferRefusal(scenario: string): FixtureAnswer | undefined {
  const kind = scenario.replace(/^transfer_/, '');
  const map: Readonly<Record<string, TransferFailure>> = { conflict: 'conflict', bad_target: 'bad_target', target_unavailable: 'target_unavailable', limit: 'transfer_limit', rate_limited: 'rate_limited', unknown: 'unknown' };
  const failure = map[kind];
  return failure === undefined ? undefined : REFUSALS[failure];
}

/** POST .../transfer. Success moves the call: the answer carries the NEW escalation's eid, and the held one goes to wrap-up as transferred. */
export function fixtureTransfer(eid: string, qid: unknown): FixtureAnswer {
  const moved = held?.eid === eid ? held.movedTo : undefined;
  if (moved) { // a repeat is answered for the SAME queue only, and never moves the call twice
    if (moved.qid !== qid) return REFUSALS.conflict;
    return { status: 200, body: moved.ended ? { eid, state: 'transferred', qid: moved.qid, name: moved.name } : { eid: moved.eid, state: 'queued', qid: moved.qid, name: moved.name } };
  }
  if (transferFailure) return REFUSALS[transferFailure];
  const target = TARGETS.find((t) => t.qid === qid);
  if (held?.eid !== eid || held.wrap) return REFUSALS.conflict;
  if (!target) return REFUSALS.bad_target;
  if (!target.open || !target.staffed) return REFUSALS.target_unavailable;
  held.wrap = true;
  held.movedTo = { qid: target.qid, name: target.name, eid: 'c3d4e5f6a1b2', ended: false };
  return { status: 200, body: { eid: 'c3d4e5f6a1b2', state: 'queued', qid: target.qid, name: target.name } };
}

export function setFixtureDeskDelay(ms: number): void {
  delayMs = ms;
}

let said: { state: string; reason: string | null } | undefined;
/** What the agent last set, as the server would hold it. */
export function fixtureSetPresence(state: string, reason: unknown): void {
  said = { state, reason: typeof reason === 'string' ? reason : null };
}
/** The heartbeat reply: the held call's state, else what the agent set, else no row. */
export function fixtureHeartbeat(): Record<string, unknown> {
  const presence = fixtureMine()['presence'] ?? said?.state ?? null;
  return { ok: true, presence, reason: presence === said?.state ? said.reason : null };
}

/** The person lines the worker delivered, per call: a reply the server took shows in that call's transcript, as on the stack. */
const spoken = new Map<string, string[]>();
export function fixtureSpoke(eid: string, text: string): void {
  const callId = eid === VOICE ? 'a210' : 'k1c7';
  spoken.set(callId, [...(spoken.get(callId) ?? []), text]);
}
export function fixtureSpoken(callId: string): readonly string[] {
  return spoken.get(callId) ?? [];
}

export function resetFixtureDesk(): void {
  spoken.clear();
  said = undefined;
  firstLook = undefined;
  resolved.clear();
  accepted.clear();
  held = undefined;
  transferFailure = undefined;
}

export function fixtureOffers(): readonly Record<string, unknown>[] {
  firstLook ??= Date.now();
  if (Date.now() - firstLook < delayMs) return [];
  const expires = Math.floor(Date.now() / 1000) + 90;
  return [
    { eid: VOICE, call_id: 'a210', priority: 'normal', trigger: 'caller_asked', reason: 'asked for a person', offer_expires: expires, summary: 'Caller reports a lost card and wants a person.', verification: 'verified: keypad', kind: 'voice' },
    { eid: CHAT, call_id: 'k1c7', priority: 'high', trigger: 'policy', reason: 'fraud_suspected', offer_expires: expires, summary: 'Chat about an unrecognised payment.', kind: 'chat' },
    ...(new URLSearchParams(window.location.search).get('transferred') === '1'
      ? [{ eid: MOVED, call_id: 'm9x2', priority: 'normal', trigger: 'transfer', reason: 'moved to this queue', offer_expires: expires, summary: 'Chat about a card that was not delivered.', kind: 'chat', transferred_from: 'General' }]
      : []),
  ].filter((offer) => !resolved.has(offer.eid));
}

/** True once this session accepted the escalation: the only ones the person may speak on. */
export function fixtureOwns(eid: string): boolean {
  return accepted.has(eid);
}

export function fixtureResolve(eid: string): void {
  resolved.add(eid);
}

/** Accept's wire body. The token is a placeholder, not a credential. */
export function fixtureAccept(eid: string): Record<string, unknown> | undefined {
  const base = { eid, state: 'accepted', identity: 'agent-human-ava' };
  if (eid !== VOICE && eid !== CHAT && eid !== MOVED) return undefined;
  accepted.add(eid);
  const body = acceptBody(eid, base);
  held = { eid, wrap: false, body };
  return body;
}

function acceptBody(eid: string, base: Record<string, unknown>): Record<string, unknown> {
  if (eid === VOICE) return { ...base, token: 'fixture-token', room: 'call-a210', kind: 'voice', ws_url: 'ws://call.localhost:9980' };
  return {
    ...base, token: null, room: 'call-k1c7', kind: 'chat', history_dropped: 3,
    history: [
      { seq: 1, role: 'caller', text: 'I do not recognise a payment of 40.00 on my card.', ts: '2026-11-13T14:00:02Z' },
      { seq: 2, role: 'agent', text: 'I can help with that. Let me bring in a colleague.', ts: '2026-11-13T14:00:09Z' },
    ],
  };
}

export function fixtureEnded(eid: string): void {
  if (held?.eid === eid) held.wrap = true;
}

export function fixtureWrapped(): void {
  held = undefined;
}

const TOPICS = ['card_lost', 'card_freeze', 'card_replacement', 'balance', 'transactions', 'complaint', 'other'];
const topicList = (v: unknown) => Array.isArray(v) && v.length <= TOPICS.length && new Set(v).size === v.length && v.every((t) => TOPICS.includes(t as string));
const SUMMARY_KEYS = ['disposition', 'done', 'todo', 'mood', 'identity_checked'];

/**
 * POST .../end (call-state hand_back). No body: the old way, the agent goes to wrap-up. With the closed summary: it is checked
 * like the gateway's HandBack model (422), the disposition is saved at once and the agent is Ready, with no wrap-up left.
 */
export function fixtureHandBack(eid: string, body: unknown): FixtureAnswer {
  const summary = body === undefined || body === null ? undefined : (body as Record<string, unknown>);
  if (summary) {
    const fine = ['resolved', 'callback_needed', 'no_answer'].includes(summary['disposition'] as string) && topicList(summary['done'] ?? [])
      && topicList(summary['todo'] ?? []) && ['calm', 'upset', 'confused'].includes(summary['mood'] as string)
      && typeof summary['identity_checked'] === 'boolean' && Object.keys(summary).every((k) => SUMMARY_KEYS.includes(k));
    if (!fine) return refusal(422, 'invalid_request', 'The request is not valid.');
  }
  if (!fixtureOwns(eid)) return refusal(409, 'conflict', 'The request conflicts with the current state.');
  if (!summary) {
    fixtureEnded(eid);
    return { status: 200, body: { eid, state: 'returned' } };
  }
  if (held?.eid === eid) fixtureWrapped();
  return { status: 200, body: { eid, state: 'returned', presence: 'ready', disposition: summary['disposition'] } };
}

/** POST .../end-call (call-state end_call): only the call this session holds; the call ends and the agent goes to wrap-up. */
export function fixtureEndCall(eid: string): FixtureAnswer {
  if (!fixtureOwns(eid)) return refusal(409, 'conflict', 'The request conflicts with the current state.');
  fixtureEnded(eid);
  return { status: 200, body: { eid, state: 'ended' } };
}

/** GET .../mine: the held escalation (with its placeholder token only while it is not in wrap-up), or none. */
/**
 * A supervisor's take-over (POST /api/calls/{id}/take-over): a live call becomes this session's held voice call, so the
 * desk restores it. A call that is not live, or the `take_over_refused` scenario, gets the one refusal; a held call is busy.
 */
export function fixtureTakeOver(callId: string, live: boolean, scenario: string | undefined): FixtureAnswer {
  if (scenario === 'take_over_busy' || (held && !held.wrap)) return refusal(409, 'take_over_busy', 'Finish your own call before you take over another.');
  if (scenario === 'take_over_refused' || !live) return refusal(409, 'take_over_refused', 'This call cannot be taken over.');
  const body = { ...acceptBody(VOICE, { eid: VOICE, state: 'live', identity: 'agent-human-sam' }), call_id: callId };
  accepted.add(VOICE);
  held = { eid: VOICE, wrap: false, body };
  return { status: 200, body };
}

export function fixtureMine(): Record<string, unknown> {
  if (!held) return { open: null, presence: null, reason: null };
  const { body, wrap } = held;
  const callId = typeof body['call_id'] === 'string' ? body['call_id'] : body['kind'] === 'voice' ? 'a210' : 'k1c7';
  const open = {
    history: [], history_dropped: 0, ...body, call_id: callId, state: wrap ? 'wrap_up' : 'live', ...(wrap ? { token: null, ws_url: null } : {}),
    transferred: held.movedTo !== undefined, transferred_to: held.movedTo?.name ?? null,
  };
  return { open, presence: wrap ? 'wrap_up' : 'on_call', reason: null };
}
