/** Fixture data for the agent desk (/api/agent/*): one voice offer and one chat offer with a masked history. */
const VOICE = 'a1b2c3d4e5f6';
const CHAT = 'b2c3d4e5f6a1';

/** Offers show up this long after the first look, so fixture mode shows one arriving. Tests set 0. */
let delayMs = 3000;
let firstLook: number | undefined;
const resolved = new Set<string>();
const accepted = new Set<string>();

export function setFixtureDeskDelay(ms: number): void {
  delayMs = ms;
}

export function resetFixtureDesk(): void {
  firstLook = undefined;
  resolved.clear();
  accepted.clear();
}

export function fixtureOffers(): readonly Record<string, unknown>[] {
  firstLook ??= Date.now();
  if (Date.now() - firstLook < delayMs) return [];
  const expires = Math.floor(Date.now() / 1000) + 90;
  return [
    { eid: VOICE, call_id: 'a210', priority: 'normal', trigger: 'caller_asked', reason: 'asked for a person', offer_expires: expires, summary: 'Caller reports a lost card and wants a person.', kind: 'voice' },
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
  if (eid === VOICE) return { ...base, token: 'fixture-token', room: 'call-a210', kind: 'voice', ws_url: 'ws://call.localhost:9980' };
  return {
    ...base, token: null, room: 'call-k1c7', kind: 'chat', history_dropped: 3,
    history: [
      { seq: 1, role: 'caller', text: 'I do not recognise a payment of 40.00 on my card.', ts: '2026-11-13T14:00:02Z' },
      { seq: 2, role: 'agent', text: 'I can help with that. Let me bring in a colleague.', ts: '2026-11-13T14:00:09Z' },
    ],
  };
}
