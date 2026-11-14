/** Fake builder assistant, in wire shape (snake_case). In memory: reloading the page or calling resetAssistantFixture starts clean. */
interface Message { readonly id: number; readonly role: 'admin' | 'assistant'; readonly text: string; readonly attachments?: readonly string[]; readonly code?: null }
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
      { id: 'c0', path: 'steps.greet.prompt', before: 'Say hello.', after: 'Say hello and ask which card.', risk: 'R0' },
      { id: 'c1', path: 'steps.block.tool', before: null, after: 'freeze_card', risk: 'R1' },
      { id: 'c2', path: 'steps.old_check', removed: true },
    ],
    walk: { edges: 6, edges_covered: 5, issues: ['edge_uncovered'] },
  },
};

export const fixtureInvalidProposal: Proposal = {
  id: 'p2', kind: 'flow', name: 'branch-hours', base_rev: null, risk: 'R0', class: 'R0', risk_raising: false, status: 'invalid',
  diff: { changes: [{ id: 'c0', path: 'steps.start', after: 'x' }] },
  issues: [{ code: 'unknown_tool', path: 'steps.start.tool', message: 'This tool is not in the catalogue.' }],
};

let up = true;
let session: { id: string; status: string; turns: number; tokens: number } | null = null;
let messages: Message[] = [];
let proposals: Proposal[] = [];

export const setFixtureAssistantUp = (value: boolean): void => { up = value; };
export function resetAssistantFixture(): void {
  up = true; session = null; messages = []; proposals = [];
}

const fail = (status: number, code: string, message: string): Outcome => ({ ok: false, error: { status, code, message } });
const ok = (body: unknown, status = 200): Outcome => ({ ok: true, status, body });
const down = (): Outcome => fail(503, 'assistant_unavailable', 'The assistant is not running.');
const mine = (sid: string): boolean => session !== null && session.id === sid;

export const assistantFixture = {
  status: (): Outcome => ok({ up, heartbeat_age_s: up ? 2.5 : null }),
  create(): Outcome {
    if (!up) return down();
    session = { id: 's1', status: 'open', turns: 0, tokens: 0 };
    messages = []; proposals = [];
    return ok(session, 201);
  },
  end(sid: string): Outcome {
    if (!up) return down();
    if (!mine(sid) || session === null) return fail(404, 'not_found', 'There is no such chat.');
    session = { ...session, status: 'closed' };
    return ok(session);
  },
  post(sid: string, body: unknown): Outcome {
    if (!up) return down();
    if (!mine(sid) || session === null) return fail(404, 'not_found', 'There is no such chat.');
    if (session.status !== 'open') return fail(409, 'state_conflict', 'The chat is closed.');
    const text = (body as { text?: unknown } | undefined)?.text;
    if (typeof text !== 'string') return fail(400, 'bad_request', 'A message needs text.');
    if (text.length > 2000) return fail(413, 'too_large', 'Too long.');
    if (/\d(?:[ -]?\d){7,}/.test(text)) return fail(400, 'secret_in_message', 'The message holds a secret.');
    const id = messages.length + 1;
    messages = [...messages, { id, role: 'admin', text }, { id: id + 1, role: 'assistant', text: `I drafted a change for: ${text}`, code: null }];
    if (!proposals.some((p) => p.status === 'staged')) proposals = [...proposals, { ...fixtureProposal }];
    if (/invalid/i.test(text) && !proposals.some((p) => p.id === 'p2')) proposals = [...proposals, { ...fixtureInvalidProposal }];
    session = { ...session, turns: session.turns + 1 };
    return ok({ message_id: id }, 202);
  },
  messages(sid: string): Outcome {
    if (!up) return down();
    return mine(sid) ? ok({ items: messages, next: null }) : fail(404, 'not_found', 'There is no such chat.');
  },
  proposals(sid: string): Outcome {
    if (!up) return down();
    return mine(sid) ? ok({ items: proposals }) : fail(404, 'not_found', 'There is no such chat.');
  },
  accept(sid: string, pid: string, body: unknown): Outcome {
    if (!up) return down();
    const found = mine(sid) ? proposals.find((p) => p.id === pid) : undefined;
    if (found === undefined) return fail(404, 'not_found', 'There is no such proposal.');
    if (found.status !== 'staged') return fail(409, 'state_conflict', 'This proposal is no longer open.');
    const { change_ids: ids, if_match_rev: rev } = (body ?? {}) as { change_ids?: unknown; if_match_rev?: unknown };
    if (!Array.isArray(ids) || ids.length === 0 || typeof rev !== 'number') return fail(400, 'bad_request', 'Pick at least one change.');
    if (found.base_rev !== null && rev !== found.base_rev) return fail(412, 'stale_revision', 'The draft changed.');
    found.status = 'accepted';
    return ok({ kind: found.kind, name: found.name, rev: (found.base_rev ?? 0) + 1 });
  },
  reject(sid: string, pid: string): Outcome {
    if (!up) return down();
    const found = mine(sid) ? proposals.find((p) => p.id === pid) : undefined;
    if (found === undefined) return fail(404, 'not_found', 'There is no such proposal.');
    if (found.status !== 'staged') return fail(409, 'state_conflict', 'This proposal is no longer open.');
    found.status = 'rejected';
    return ok({ status: 'rejected' });
  },
};
