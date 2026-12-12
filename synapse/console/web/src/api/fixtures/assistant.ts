import type { FlowGraph } from '../types';

/** Fake builder assistant, in wire shape (snake_case). In memory: reloading the page or calling resetAssistantFixture starts clean. */
interface Message { readonly id: number; readonly role: 'admin' | 'assistant' | 'tool'; readonly text: string; readonly attachments?: readonly string[]; readonly code?: string | null; readonly ok?: boolean; readonly value?: number }
interface Proposal {
  readonly id: string; readonly kind: string; readonly name: string; readonly base_rev: number | null;
  readonly diff: Record<string, unknown>; readonly risk: string; readonly risk_raising: boolean;
  readonly class: string; status: 'staged' | 'accepted' | 'rejected' | 'invalid';
  readonly issues: readonly { readonly code: string; readonly path: string; readonly message: string }[];
}
interface Failure { readonly status: number; readonly code: string; readonly message: string }
type Outcome = { readonly ok: true; readonly status: number; readonly body: unknown } | { readonly ok: false; readonly error: Failure };

export const fixtureProposal: Proposal = {
  id: 'p1', kind: 'flow', name: 'card-lost', base_rev: 3, risk: 'R1', class: 'R1', risk_raising: true, status: 'staged', issues: [],
  diff: {
    changes: [
      { id: 'c0', path: ['steps', 'greet', 'prompt'], op: 'replace', before: 'Say hello.', after: 'Say hello and ask which card. <b>bold</b>', risk: 'R0' },
      { id: 'c1', path: ['steps', 'block', 'tool'], op: 'add', before: null, after: 'freeze_card', risk: 'R1' },
      { id: 'c2', path: ['steps', 'old_check'], op: 'remove', before: 'x', after: null },
    ],
    walk: { edges: 6, edges_covered: 5, issues: ['edge_uncovered'] },
  },
};

export const fixtureInvalidProposal: Proposal = {
  id: 'p2', kind: 'flow', name: 'branch-hours', base_rev: null, risk: 'R0', class: 'R0', risk_raising: false, status: 'invalid',
  diff: { changes: [{ id: 'c0', path: ['steps', 'start'], op: 'add', before: null, after: 'x' }] },
  issues: [{ code: 'unknown_tool', path: 'steps.start.tool', message: 'This tool is not in the catalogue.' }],
};

export const fixtureNoValidatorProposal: Proposal = {
  id: 'p3', kind: 'flow', name: 'new-flow', base_rev: null, risk: 'R0', class: 'R0', risk_raising: false, status: 'invalid',
  diff: { changes: [{ id: 'c0', path: ['steps', 'start'], op: 'add', before: null, after: 'x' }] },
  issues: [{ code: 'no_validator', path: '', message: 'no validator for this kind' }],
};

/** A whole-body proposal that left out a schema-2 flow's typed state: the differ shows it as a removal. */
export const fixtureDropsStateProposal: Proposal = {
  id: 'p5', kind: 'flow', name: 'card_kind_line', base_rev: 2, risk: 'R0', class: 'R0', risk_raising: false, status: 'staged', issues: [],
  diff: { changes: [
    { id: 'c0', path: ['state'], op: 'remove', before: { tries: { type: 'int', default: 0, reducer: 'add' } }, after: null },
    { id: 'c1', path: ['steps', 'help', 'max_turns'], op: 'replace', before: 200, after: 50 },
  ] },
};

/** A new flow that adds the whole `steps` object, as a first proposal from the live assistant does. */
export const fixtureStepsProposal: Proposal = {
  id: 'p6', kind: 'flow', name: 'opening_hours_line', base_rev: null, risk: 'R0', class: 'R0', risk_raising: false, status: 'staged', issues: [],
  diff: { changes: [{ id: 'c0', path: ['steps'], op: 'add', before: null, after: {
    help: { type: 'agent', agent: 'branch_helper', tools: ['search_knowledge'], on: { handoff_human: 'person', done: 'bye', timeout: 'bye' } },
    check: { type: 'call', tool: 'lookup_hours', next: 'help' },
    person: { type: 'escalate', queue: 'general' },
    bye: { type: 'end' },
  } }] },
};

type AssistantMode = 'ok' | 'down' | 'unconfigured' | 'forbidden';
let mode: AssistantMode = 'ok';
let session: { id: string; status: string; turns: number; tokens: number } | null = null;
let messages: Message[] = [];
let proposals: Proposal[] = [];

export const setFixtureAssistantMode = (value: AssistantMode): void => { mode = value; };
export function resetAssistantFixture(): void {
  mode = 'ok'; session = null; messages = []; proposals = []; heard = HEARD; failAccept = null; drafts.clear(); lives.clear();
}

const fail = (status: number, code: string, message: string): Outcome => ({ ok: false, error: { status, code, message } });
const ok = (body: unknown, status = 200): Outcome => ({ ok: true, status, body });
const blocked = (): Outcome | null =>
  mode === 'down' ? fail(503, 'dependency_down', 'The builder assistant is not available right now.')
  : mode === 'unconfigured' ? fail(503, 'not_configured', 'The builder assistant is not configured on this server.')
  : mode === 'forbidden' ? fail(403, 'forbidden', 'Not allowed.')
  : null;
const mine = (sid: string): boolean => session !== null && session.id === sid;
export const fixtureChatStatus = (): string | null => session?.status ?? null;

/** What the fake Whisper hears next; null answers the 503 an unwired console gives. Reset to the default by resetAssistantFixture. */
const HEARD = 'Add a step to check the balance.';
let heard: string | null = HEARD;
let failAccept: string | null = null;
let failStatus = 412;
interface Draft { kind: string; name: string; rev: number; body: unknown; updated_by: string; updated_at: string; validation: { ok: boolean; issues: unknown[] } | null; active_version: string | null; waiting_version: string | null; graph?: FlowGraph }
const drafts = new Map<string, Draft>();
const lives = new Map<string, { version: string; graph: FlowGraph }>();
/** The next accept of this proposal id answers 412 (a stale save) or, with 410, an expired proposal. */
export const setFixtureAcceptFails = (id: string | null, status: 410 | 412 = 412): void => { failAccept = id; failStatus = status; };
const stamp = { updated_by: 'alice', updated_at: '2026-11-29T10:00:00Z', validation: null, active_version: null, waiting_version: null };
const withStep = (graph: FlowGraph): FlowGraph => ({ ...graph, nodes: [...graph.nodes, { id: `step_${String(graph.nodes.length)}`, type: 'end' }] });
export function seedFixtureFlowDraft(name: string, graph: FlowGraph, rev: number): void {
  drafts.set(`flow/${name}`, { kind: 'flow', name, rev, body: {}, graph, ...stamp });
}
export function bumpFixtureFlowDraft(name: string): void {
  const d = drafts.get(`flow/${name}`);
  if (d?.graph !== undefined) drafts.set(`flow/${name}`, { ...d, rev: d.rev + 1, graph: withStep(d.graph) });
}
export function seedFixtureFlowLive(name: string, version: string, graph: FlowGraph): void { lives.set(name, { version, graph }); }
export function removeFixtureFlowDraft(name: string): void { drafts.delete(`flow/${name}`); }
export function breakFixtureFlowDraft(name: string): void {
  const d = drafts.get(`flow/${name}`);
  if (d === undefined) return;
  const { graph: _unread, ...rest } = d;
  drafts.set(`flow/${name}`, { ...rest, rev: d.rev + 1 });
}
export const fixtureFlowDraftRev = (name: string): number | undefined => drafts.get(`flow/${name}`)?.rev;
export const setFixtureHeard = (value: string | null): void => { heard = value; };

export const assistantFixture = {
  transcribe(body: unknown): Outcome {
    const no = blocked();
    if (no !== null) return no;
    if (heard === null) return fail(503, 'not_configured', 'Voice input is not configured on this server.');
    const audio = (body as { audio?: unknown } | undefined)?.audio;
    return typeof audio === 'string' && audio.length > 0 ? ok({ text: heard }) : fail(400, 'bad_request', 'The recording could not be read.');
  },
  create(): Outcome {
    const no = blocked();
    if (no !== null) return no;
    session = { id: 's1', status: 'open', turns: 0, tokens: 0 };
    messages = []; proposals = [];
    return ok(session, 201);
  },
  end(sid: string): Outcome {
    const no = blocked();
    if (no !== null) return no;
    if (!mine(sid) || session === null) return fail(404, 'not_found', 'There is no such chat.');
    if (session.status === 'open') session = { ...session, status: 'closed' };
    return ok(session);
  },
  post(sid: string, body: unknown): Outcome {
    const no = blocked();
    if (no !== null) return no;
    if (!mine(sid) || session === null) return fail(404, 'not_found', 'There is no such chat.');
    if (session.status !== 'open') return fail(409, 'state_conflict', 'The chat is closed.');
    const text = (body as { text?: unknown } | undefined)?.text;
    if (typeof text !== 'string') return fail(400, 'bad_request', 'A message needs text.');
    if (text.length > 2000) return fail(422, 'invalid_request', 'Too long.');
    if (/\d(?:[ -]?\d){7,}/.test(text)) return fail(400, 'bad_request', 'The builder assistant did not accept this request.');
    const id = messages.length + 1;
    const say = (reply: string, code: string | null = null): Message[] => [{ id: id + 1, role: 'assistant', text: reply, code }];
    const refused = /over the cap/i.test(text) ? say('The spend cap for the assistant is reached. Nothing was changed.', 'limit')
      : /go down/i.test(text) ? say('The assistant is unavailable right now. Nothing was changed.', 'unavailable')
      : /no key/i.test(text) ? say('The assistant is not set up: ask an admin to configure the assistant key. Nothing was changed.', 'no_key')
      : /too many steps/i.test(text) ? [{ id: id + 1, role: 'assistant' as const, text: 'I stopped this turn at its limit of 8 tool calls. Ask for a smaller step, or split the request.', code: 'turn_tool_calls', value: 8 }]
      : /hold the answer/i.test(text) ? [] : null;
    const noChange = /change nothing/i.test(text);
    messages = [...messages, { id, role: 'admin', text },
      ...(noChange ? [{ id: id + 1, role: 'tool' as const, text: 'draft.propose', code: 'no_change', ok: false }, ...(/recover/i.test(text) ? [{ id: id + 2, role: 'tool' as const, text: 'catalogue.read', ok: true }] : []), ...say('I could not stage that: it changes nothing.').map((x) => ({ ...x, id: id + 3 }))]
        : refused ?? say(`I drafted a change for: ${text}`))];
    if (/over the cap/i.test(text)) session = { ...session, status: 'limit' };
    if (/add steps/i.test(text) && !proposals.some((p) => p.id === 'p6')) proposals = [...proposals, { ...fixtureStepsProposal }];
    if (refused === null && !proposals.some((p) => p.status === 'staged')) proposals = [...proposals, { ...fixtureProposal, id: proposals.some((p) => p.id === 'p1') ? `p1-${String(proposals.length)}` : 'p1' }];
    if (/invalid/i.test(text) && !proposals.some((p) => p.id === 'p2')) proposals = [...proposals, { ...fixtureInvalidProposal }];
    if (/validator/i.test(text) && !proposals.some((p) => p.id === 'p3')) proposals = [...proposals, { ...fixtureNoValidatorProposal }];
    if (/drop state/i.test(text) && !proposals.some((p) => p.id === 'p5')) proposals = [...proposals, { ...fixtureDropsStateProposal }];
    if (/two drafts/i.test(text)) proposals = [...proposals, { ...fixtureProposal, id: 'p4', name: 'branch-hours' }];
    session = { ...session, turns: session.turns + 1 };
    return ok({ message_id: id }, 202);
  },
  messages(sid: string): Outcome {
    const no = blocked();
    if (no !== null) return no;
    return mine(sid) ? ok({ items: messages, next: null }) : fail(404, 'not_found', 'There is no such chat.');
  },
  proposals(sid: string): Outcome {
    const no = blocked();
    if (no !== null) return no;
    return mine(sid) ? ok({ items: proposals }) : fail(404, 'not_found', 'There is no such chat.');
  },
  accept(sid: string, pid: string, body: unknown): Outcome {
    const no = blocked();
    if (no !== null) return no;
    const found = mine(sid) ? proposals.find((p) => p.id === pid) : undefined;
    if (found === undefined) return fail(404, 'not_found', 'There is no such proposal.');
    if (found.status !== 'staged') return fail(409, 'state_conflict', 'This proposal is no longer open.');
    const { change_ids: ids, if_match_rev: rev } = (body ?? {}) as { change_ids?: unknown; if_match_rev?: unknown };
    if (!Array.isArray(ids) || ids.length === 0 || typeof rev !== 'number') return fail(400, 'bad_request', 'Pick at least one change.');
    if (found.base_rev !== null && rev !== found.base_rev) return fail(412, 'stale_revision', 'The draft changed.');
    if (found.id === failAccept) return failStatus === 410 ? fail(410, 'proposal_expired', 'This proposal expired.') : fail(412, 'stale_revision', 'The draft changed.');
    found.status = 'accepted';
    const saved = (found.base_rev ?? 0) + 1;
    const changes = (found.diff as { changes?: { path?: string[]; after?: unknown; removed?: boolean }[] }).changes ?? [];
    const before = drafts.get(`${found.kind}/${found.name}`)?.graph;
    drafts.set(`${found.kind}/${found.name}`, {
      kind: found.kind, name: found.name, rev: saved, ...stamp, ...(before === undefined ? {} : { graph: withStep(before) }),
      body: Object.fromEntries(changes.filter((c) => c.removed !== true).map((c) => [c.path?.join('.') ?? '?', c.after ?? null])),
    });
    return ok({ kind: found.kind, name: found.name, rev: saved });
  },
  draft(kind: string, name: string): Outcome {
    const no = blocked();
    if (no !== null) return no;
    const d = drafts.get(`${kind}/${name}`);
    if (d === undefined) return fail(404, 'not_found', 'Nothing was found here.');
    return ok(kind === 'flow' ? { ...d, graph: d.graph ?? null } : d);
  },
  save(name: string, body: unknown, ifMatch: string | undefined, ifNoneMatch?: string): Outcome {
    const no = blocked();
    if (no !== null) return no;
    const d = drafts.get(`flow/${name}`);
    const graph = (body as { graph?: FlowGraph } | undefined)?.graph;
    if (graph === undefined) return fail(422, 'invalid_request', 'The request has the wrong shape.');
    if (ifNoneMatch === '*') {
      if (d !== undefined) return fail(412, 'stale', 'The draft changed.');
      drafts.set(`flow/${name}`, { kind: 'flow', name, rev: 1, body: {}, graph, ...stamp });
      return ok({ kind: 'flow', name, rev: 1 }, 201);
    }
    if (d === undefined) return fail(428, 'precondition_required', 'There is no draft to save over.');
    if (ifMatch?.replaceAll('"', '') !== String(d.rev)) return fail(412, 'stale', 'The draft changed.');
    drafts.set(`flow/${name}`, { ...d, rev: d.rev + 1, graph });
    return ok({ kind: 'flow', name, rev: d.rev + 1 });
  },
  blocks(after: string | null, limit: number): Outcome {
    const no = blocked();
    if (no !== null) return no;
    const flows = [...drafts.values()].filter((d) => d.kind === 'flow').map((d) => ({ kind: 'flow', name: d.name, draft_rev: d.rev, latest: null, test: null, live: null, gate: null }));
    const live = [...lives].filter(([n]) => !drafts.has(`flow/${n}`)).map(([n, l]) => ({ kind: 'flow', name: n, draft_rev: null, latest: null, test: null, live: { version: l.version, sha256: 'f'.repeat(64), disabled: false, regate: false }, gate: null }));
    const all = [{ kind: 'agent', name: 'triage', draft_rev: null, latest: null, test: null, live: null, gate: null }, ...flows, ...live].sort((a, b) => a.name.localeCompare(b.name));
    const rest = all.filter((b) => after === null || b.name > after);
    const items = rest.slice(0, Math.min(limit, 100));
    return ok({ items, next: rest.length > items.length ? items[items.length - 1]?.name ?? null : null });
  },
  version(name: string, version: string): Outcome {
    const no = blocked();
    if (no !== null) return no;
    const l = lives.get(name);
    return l?.version === version ? ok({ graph: l.graph }) : fail(404, 'not_found', 'Nothing was found here.');
  },
  submit(kind: string, name: string, body: unknown): Outcome {
    const no = blocked();
    if (no !== null) return no;
    const d = drafts.get(`${kind}/${name}`);
    if (d === undefined) return fail(404, 'not_found', 'Nothing was found here.');
    const rev = (body as { expected_rev?: unknown } | undefined)?.expected_rev;
    if (rev !== d.rev) return fail(412, 'stale_revision', 'The draft changed.');
    if (d.waiting_version !== null) return fail(409, 'state_conflict', 'This draft already waits for approval.');
    d.validation = { ok: true, issues: [] };
    d.waiting_version = 'v001';
    return ok({ kind, name, version: 'v001', state: 'candidate' });
  },
};
