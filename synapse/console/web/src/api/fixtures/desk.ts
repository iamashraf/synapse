/** Fixture data for the agent desk (/api/agent/*): one voice offer and one chat offer with a masked history. */
const VOICE = 'a1b2c3d4e5f6';
const CHAT = 'b2c3d4e5f6a1';

/** Offers show up this long after the first look, so fixture mode shows one arriving. Tests set 0. */
let delayMs = 3000;
let firstLook: number | undefined;
const resolved = new Set<string>();
const accepted = new Set<string>();
/** The one escalation this session holds, as GET .../mine would report it after a reload. */
let held: { eid: string; wrap: boolean; body: Record<string, unknown> } | undefined;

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

export function resetFixtureDesk(): void {
  said = undefined;
  firstLook = undefined;
  resolved.clear();
  accepted.clear();
  held = undefined;
}

export function fixtureOffers(): readonly Record<string, unknown>[] {
  firstLook ??= Date.now();
  if (Date.now() - firstLook < delayMs) return [];
  const expires = Math.floor(Date.now() / 1000) + 90;
  return [
    { eid: VOICE, call_id: 'a210', priority: 'normal', trigger: 'caller_asked', reason: 'asked for a person', offer_expires: expires, summary: 'Caller reports a lost card and wants a person.', verification: 'verified: keypad', kind: 'voice' },
    { eid: CHAT, call_id: 'k1c7', priority: 'high', trigger: 'policy', reason: 'fraud_suspected', offer_expires: expires, summary: 'Chat about an unrecognised payment.', kind: 'chat' },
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
  if (eid !== VOICE && eid !== CHAT) return undefined;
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

/** GET .../mine: the held escalation (with its placeholder token only while it is not in wrap-up), or none. */
export function fixtureMine(): Record<string, unknown> {
  if (!held) return { open: null, presence: null, reason: null };
  const { body, wrap } = held;
  const callId = body['kind'] === 'voice' ? 'a210' : 'k1c7';
  const open = { history: [], history_dropped: 0, ...body, call_id: callId, state: wrap ? 'wrap_up' : 'live', ...(wrap ? { token: null, ws_url: null } : {}) };
  return { open, presence: wrap ? 'wrap_up' : 'on_call', reason: null };
}
