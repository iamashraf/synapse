import { beforeEach, describe, expect, it } from 'vitest';
import { request } from './client';
import { endpoints, foundationRoutes } from './endpoints';
import { setFixtureUser } from './fixtures/control';
import { resetFixtureDesk, setFixtureDeskDelay, setFixtureTransferredRowEnded } from './fixtures/desk';
import { parseAcceptHandoff, parseOffer, parseOfferList, parseRestore, parseTransferOut, parseTransferTargets } from './schemas';
import { ShapeError } from './validate';

const offer = { eid: 'a1b2c3d4e5f6', call_id: 'c-1', priority: 'normal', trigger: 'caller_asked', reason: 'asked for a person', offer_expires: 1800000000, summary: 'Lost card', verification: 'not verified', kind: 'chat' };
const voice = { eid: 'a1b2c3d4e5f6', state: 'accepted', token: 'secret-jwt', room: 'call-c-1', identity: 'agent-human-ava', kind: 'voice' };
const chat = { eid: 'a1b2c3d4e5f6', state: 'accepted', token: null, room: 'call-c-1', identity: 'agent-human-ava', kind: 'chat', history: [{ seq: 1, role: 'caller', text: 'hi <img onerror=x>', ts: '2026-11-14T10:00:00Z' }] };

describe('desk parsers', () => {
  it('parses an offer row to camelCase and ignores unknown fields', () => {
    const { offers } = parseOfferList({ offers: [{ ...offer, extra: 1 }] });
    expect(offers).toEqual([{ eid: offer.eid, callId: 'c-1', priority: 'normal', trigger: 'caller_asked', reason: offer.reason, offerExpires: 1800000000, summary: 'Lost card', verification: 'not verified', kind: 'chat' }]);
  });
  it('drops a row with a bad kind and keeps the rest', () => {
    const { offers } = parseOfferList({ offers: [{ ...offer, kind: 'sms' }, { ...offer, eid: 'ffffffffffff', kind: 'voice' }, { ...offer, kind: undefined }] });
    expect(offers.map((o) => o.eid)).toEqual(['ffffffffffff']);
  });
  it('still rejects a list that is not an array', () => {
    expect(() => parseOfferList({ offers: 'x' })).toThrow(ShapeError);
  });
  it('accepts a voice handoff with its token and does not read history', () => {
    const out = parseAcceptHandoff({ ...voice, history: 'junk' });
    expect(out).toMatchObject({ kind: 'voice', token: 'secret-jwt', room: 'call-c-1' });
    expect('history' in out).toBe(false);
  });
  it('accepts a chat handoff with text history and a null token', () => {
    const out = parseAcceptHandoff(chat);
    expect(out.kind).toBe('chat');
    if (out.kind === 'chat') expect(out.history).toEqual([{ seq: 1, role: 'caller', text: 'hi <img onerror=x>', ts: '2026-11-14T10:00:00Z' }]);
  });
  it('reads the LiveKit server url from a voice handoff and leaves it out when absent', () => {
    expect(parseAcceptHandoff({ ...voice, ws_url: 'ws://call.localhost:9980' })).toMatchObject({ wsUrl: 'ws://call.localhost:9980' });
    expect(parseAcceptHandoff(voice)).not.toHaveProperty('wsUrl', expect.any(String));
    expect(parseAcceptHandoff({ ...voice, ws_url: null })).toMatchObject({ kind: 'voice' });
  });
  it('rejects a response without kind', () => {
    const { kind: _k, ...noKind } = voice;
    expect(() => parseAcceptHandoff(noKind)).toThrow(ShapeError);
  });
  it('rejects a chat handoff without history and a voice handoff without a token', () => {
    const { history: _h, ...noHistory } = chat;
    expect(() => parseAcceptHandoff(noHistory)).toThrow(ShapeError);
    expect(() => parseAcceptHandoff({ ...voice, token: null })).toThrow(ShapeError);
  });
  it('parses history_dropped, defaults it to 0, and rejects a negative or fractional count', () => {
    expect(parseAcceptHandoff({ ...chat, history_dropped: 3 })).toMatchObject({ historyDropped: 3 });
    expect(parseAcceptHandoff(chat)).toMatchObject({ historyDropped: 0 });
    expect(() => parseAcceptHandoff({ ...chat, history_dropped: -1 })).toThrow(ShapeError);
    expect(() => parseAcceptHandoff({ ...chat, history_dropped: 1.5 })).toThrow(ShapeError);
  });
  it('accepts a chat handoff with the token absent', () => {
    const { token: _t, ...noToken } = chat;
    expect(parseAcceptHandoff(noToken).kind).toBe('chat');
  });
  it('rejects an unknown history role', () => {
    expect(() => parseAcceptHandoff({ ...chat, history: [{ seq: 1, role: 'system', text: 't', ts: 'x' }] })).toThrow(ShapeError);
  });
  it('never puts the token in a shape error', () => {
    try {
      parseAcceptHandoff({ ...voice, room: 5 });
      expect.unreachable();
    } catch (error) {
      expect((error as Error).message).not.toContain('secret-jwt');
    }
  });
});

describe('desk endpoints', () => {
  it('lists the gateway routes in foundationRoutes', () => {
    const wanted = ['PUT /api/agent/presence', 'POST /api/agent/heartbeat', 'POST /api/agent/leaving', 'GET /api/agent/escalations/offers', 'GET /api/agent/escalations/mine', 'POST /api/agent/escalations/{eid}/accept', 'POST /api/agent/escalations/{eid}/decline', 'POST /api/agent/escalations/{eid}/say', 'POST /api/agent/escalations/{eid}/end', 'POST /api/agent/escalations/{eid}/end-call', 'POST /api/agent/wrapup'];
    expect(foundationRoutes.map((r) => `${r.method} ${r.path}`)).toEqual(expect.arrayContaining(wanted));
    for (const e of [endpoints.agentPresence, endpoints.agentHeartbeat, endpoints.agentLeaving, endpoints.agentOffers, endpoints.agentMine, endpoints.agentAccept, endpoints.agentDecline, endpoints.agentSay, endpoints.agentEnd, endpoints.agentEndCall, endpoints.agentWrapup]) {
      expect(wanted).toContain(`${e.method} ${e.path}`);
    }
  });
});

describe('desk fixtures', () => {
  beforeEach(() => { setFixtureUser('agent'); setFixtureDeskDelay(0); resetFixtureDesk(); });

  it('shows no offers until the delay has passed', async () => {
    setFixtureDeskDelay(60_000);
    expect((await request(endpoints.agentOffers)).offers).toEqual([]);
  });

  it('serves one voice and one chat offer that parse', async () => {
    const { offers } = await request(endpoints.agentOffers);
    expect(offers.map((o) => o.kind).sort()).toEqual(['chat', 'voice']);
  });
  it('accepts a chat offer with masked text history and a voice offer with a token', async () => {
    const { offers } = await request(endpoints.agentOffers);
    for (const o of offers) {
      const out = await request(endpoints.agentAccept, { params: { eid: o.eid } });
      expect(out.kind).toBe(o.kind);
      if (out.kind === 'chat') expect(out.history.length).toBeGreaterThan(0);
      else expect(out.token.length).toBeGreaterThan(0);
    }
  });
  it('declines, sets presence, heartbeats and wraps up', async () => {
    expect(await request(endpoints.agentDecline, { params: { eid: 'a1b2c3d4e5f6' } })).toEqual({ eid: 'a1b2c3d4e5f6', state: 'declined' });
    expect(await request(endpoints.agentPresence, { body: { state: 'ready' } })).toEqual({ state: 'ready' });
    await request(endpoints.agentHeartbeat, { body: { page: 'a'.repeat(32) } });
    expect(await request(endpoints.agentLeaving, { body: { page: 'a'.repeat(32) } })).toEqual({ ok: true });
    expect(await request(endpoints.agentWrapup, { body: { disposition: 'resolved' } })).toEqual({ state: 'ready', disposition: 'resolved' });
  });
  it('ends an accepted chat, and refuses to end one that was never accepted', async () => {
    const { offers } = await request(endpoints.agentOffers);
    const chatOffer = offers.find((o) => o.kind === 'chat');
    if (!chatOffer) throw new Error('no chat offer');
    const body = { disposition: 'resolved', done: ['card_lost'], todo: ['balance'], mood: 'calm', identity_checked: true } as const;
    await expect(request(endpoints.agentEnd, { params: { eid: chatOffer.eid }, body })).rejects.toMatchObject({ status: 409, code: 'conflict' });
    await request(endpoints.agentAccept, { params: { eid: chatOffer.eid } });
    expect(await request(endpoints.agentEnd, { params: { eid: chatOffer.eid }, body })).toEqual({ eid: chatOffer.eid, state: 'returned', presence: 'ready', disposition: 'resolved' });
    expect((await request(endpoints.agentMine)).open).toBeNull(); // the outcome is saved with the hand-back: no wrap-up is left to restore
  });
  it('refuses a hand-back summary outside the closed lists with a 422', async () => {
    const { offers } = await request(endpoints.agentOffers);
    const chatOffer = offers.find((o) => o.kind === 'chat');
    if (!chatOffer) throw new Error('no chat offer');
    await request(endpoints.agentAccept, { params: { eid: chatOffer.eid } });
    const bad = { disposition: 'resolved', done: ['card_lost', 'card_lost'], todo: [], mood: 'calm', identity_checked: true } as const;
    await expect(request(endpoints.agentEnd, { params: { eid: chatOffer.eid }, body: bad })).rejects.toMatchObject({ status: 422 });
  });

  it('says a line on an accepted chat and refuses one on an escalation that was never accepted', async () => {
    const { offers } = await request(endpoints.agentOffers);
    const chatOffer = offers.find((o) => o.kind === 'chat');
    if (!chatOffer) throw new Error('no chat offer');
    await expect(request(endpoints.agentSay, { params: { eid: chatOffer.eid }, body: { text: 'hello' } })).rejects.toMatchObject({ status: 409, code: 'conflict' });
    await request(endpoints.agentAccept, { params: { eid: chatOffer.eid } });
    expect(await request(endpoints.agentSay, { params: { eid: chatOffer.eid }, body: { text: 'hello' } })).toEqual({ ok: true });
    await expect(request(endpoints.agentSay, { params: { eid: chatOffer.eid }, body: { text: '' } })).rejects.toMatchObject({ status: 422 });
  });
  it('shows each scenario', async () => {
    expect((await request(endpoints.agentOffers, { scenario: 'empty' })).offers).toEqual([]);
    const params = { eid: 'a1b2c3d4e5f6' };
    await expect(request(endpoints.agentOffers, { scenario: 'down' })).rejects.toMatchObject({ status: 503, code: 'dependency_down' });
    await expect(request(endpoints.agentAccept, { params, scenario: 'lost_race' })).rejects.toMatchObject({ status: 403, code: 'not_offered_to_you' });
    await expect(request(endpoints.agentAccept, { params, scenario: 'session_expired' })).rejects.toMatchObject({ status: 409, code: 'session_expired' });
    await expect(request(endpoints.agentAccept, { params, scenario: 'expired' })).rejects.toMatchObject({ status: 409, code: 'conflict' });
  });
  it('denies a role without desk.handle', async () => {
    setFixtureUser('admin');
    await expect(request(endpoints.agentOffers)).rejects.toMatchObject({ status: 403 });
    setFixtureUser('agent+supervisor');
    await expect(request(endpoints.agentOffers)).resolves.toBeDefined();
  });
});

describe('restore answer', () => {
  const base = { eid: 'a1b2c3d4e5f6', call_id: 'c1', state: 'live', room: 'call-c1', identity: 'agent-human-ann', history: [], history_dropped: 0 };
  it('is null when nothing is open', () => {
    expect(parseRestore({ open: null, presence: null })).toEqual({ open: null, presence: null, reason: null });
    expect(parseRestore({ open: null, presence: 'not_ready', reason: 'meal' })).toEqual({ open: null, presence: 'not_ready', reason: 'meal' });
  });
  it('reads a voice call with its token and ws_url, and a wrap-up without', () => {
    const v = parseRestore({ open: { ...base, kind: 'voice', token: 't', ws_url: 'ws://x:1' }, presence: 'on_call' });
    expect(v.open).toMatchObject({ callId: 'c1', wrapUp: false, handoff: { kind: 'voice', token: 't', wsUrl: 'ws://x:1' } });
    const w = parseRestore({ open: { ...base, kind: 'voice', state: 'wrap_up', token: null, ws_url: null }, presence: 'wrap_up' });
    expect(w.open).toMatchObject({ wrapUp: true });
  });
  it('refuses a live voice call without a token, without echoing it', () => {
    expect(() => parseRestore({ open: { ...base, kind: 'voice', token: null, ws_url: null }, presence: 'on_call' })).toThrow(ShapeError);
  });
});

describe('transfer wire shapes', () => {
  const offer = { eid: 'a1b2c3d4e5f6', call_id: 'k1', priority: 'normal', trigger: 'transfer', reason: 'moved', offer_expires: 5, summary: 's', kind: 'chat' };
  it('parses transferred_from on an offer, and an offer without it', () => {
    expect(parseOffer({ ...offer, transferred_from: 'General' }).transferredFrom).toBe('General');
    expect(parseOffer(offer).transferredFrom).toBeUndefined();
  });
  const open = { eid: 'a1b2c3d4e5f6', call_id: 'k1c7', state: 'wrap_up', kind: 'chat', room: 'call-k1c7', identity: 'agent-human-ava', token: null, ws_url: null, history: [], history_dropped: 0 };
  it('reads transferred and transferred_to from mine, defaulting to not transferred', () => {
    const moved = parseRestore({ open: { ...open, transferred: true, transferred_to: 'Cards' }, presence: 'wrap_up', reason: null });
    expect(moved.open).toMatchObject({ transferred: true, transferredTo: 'Cards' });
    expect(parseRestore({ open, presence: 'wrap_up', reason: null }).open).toMatchObject({ transferred: false, transferredTo: null });
    expect(parseRestore({ open: { ...open, transferred: true, transferred_to: null }, presence: null }).open).toMatchObject({ transferred: true, transferredTo: null });
  });
  it('lists the two transfer routes and parses their answers', () => {
    const routes = foundationRoutes.map((r) => `${r.method} ${r.path}`);
    expect(routes).toEqual(expect.arrayContaining(['GET /api/agent/escalations/{eid}/transfer-targets', 'POST /api/agent/escalations/{eid}/transfer']));
    expect(parseTransferTargets({ queues: [{ qid: 'cards', name: 'Cards', open: true, staffed: false }] }).queues[0]).toEqual({ qid: 'cards', name: 'Cards', open: true, staffed: false });
    expect(parseTransferOut({ eid: 'b2c3d4e5f6a1', state: 'queued', qid: 'cards', name: 'Cards' })).toMatchObject({ state: 'queued', name: 'Cards' });
    expect(parseTransferOut({ eid: 'a1b2c3d4e5f6', state: 'transferred', qid: null, name: null })).toMatchObject({ state: 'transferred', name: null });
    expect(() => parseTransferOut({ eid: 'x', state: 'moved', qid: null, name: null })).toThrow(ShapeError);
  });
  it('serves targets and a transfer from the fixtures, only for the owner', async () => {
    setFixtureUser('agent'); setFixtureDeskDelay(0); resetFixtureDesk();
    await expect(request(endpoints.agentTransferTargets, { params: { eid: 'b2c3d4e5f6a1' } })).rejects.toMatchObject({ status: 409, code: 'conflict' });
    await request(endpoints.agentAccept, { params: { eid: 'b2c3d4e5f6a1' } });
    const { queues } = await request(endpoints.agentTransferTargets, { params: { eid: 'b2c3d4e5f6a1' } });
    expect(queues.map((q) => q.qid)).toContain('cards');
    const out = await request(endpoints.agentTransfer, { params: { eid: 'b2c3d4e5f6a1' }, body: { qid: 'cards' } });
    expect(out).toMatchObject({ state: 'queued', qid: 'cards', name: 'Cards' });
    expect(out.eid).not.toBe('b2c3d4e5f6a1'); // the NEW escalation, never the desk's own
    const mine = await request(endpoints.agentMine);
    expect(mine.open).toMatchObject({ wrapUp: true, transferred: true, transferredTo: 'Cards' });
    // a repeat while the new row is open answers queued with that row's eid, as the server does
    expect(await request(endpoints.agentTransfer, { params: { eid: 'b2c3d4e5f6a1' }, body: { qid: 'cards' } })).toEqual(out);
    // another queue after the move is a conflict: the call is no longer this person's
    await expect(request(endpoints.agentTransfer, { params: { eid: 'b2c3d4e5f6a1' }, body: { qid: 'general' } })).rejects.toMatchObject({ status: 409, code: 'conflict' });
    // only after the new row has ended does the repeat answer transferred with the old eid
    setFixtureTransferredRowEnded(true);
    expect(await request(endpoints.agentTransfer, { params: { eid: 'b2c3d4e5f6a1' }, body: { qid: 'cards' } })).toMatchObject({ eid: 'b2c3d4e5f6a1', state: 'transferred' });
  });
  it.each([
    ['transfer_conflict', 409, 'conflict'], ['transfer_bad_target', 422, 'bad_target'], ['transfer_target_unavailable', 409, 'target_unavailable'],
    ['transfer_limit', 409, 'transfer_limit'], ['transfer_rate_limited', 429, 'transfer_rate_limited'], ['transfer_unknown', 503, 'outcome_unknown'],
  ] as const)('the %s scenario answers the refusal, whatever the call', async (scenario, status, code) => {
    setFixtureUser('agent'); resetFixtureDesk();
    await expect(request(endpoints.agentTransfer, { params: { eid: 'b2c3d4e5f6a1' }, body: { qid: 'cards' }, scenario })).rejects.toMatchObject({ status, code });
  });
  it('can offer a call another queue transferred, with the queue it came from', async () => {
    setFixtureUser('agent'); setFixtureDeskDelay(0); resetFixtureDesk();
    window.history.replaceState(null, '', '/desk?transferred=1');
    const { offers } = await request(endpoints.agentOffers);
    window.history.replaceState(null, '', '/');
    expect(offers.find((o) => o.trigger === 'transfer')).toMatchObject({ transferredFrom: 'General', kind: 'chat' });
  });
});
