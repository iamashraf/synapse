/**
 * Fixture data for staff review of a pending action (/api/approvals) and for coaching (/api/calls/{id}/coach).
 * The rules follow call-state's review_routes.py and hitl.py: the first claim wins, a claim lasts 30 s and bumps the
 * version, only the holder decides on the version it read, and a decision removes the row.
 */
const LEASE_S = 30;
const COACH_GAP_S = 20;

export interface FixtureApproval {
  readonly id: string;
  readonly call_id: string;
  readonly caller_label: string;
  readonly line: string;
  readonly tool: string;
  readonly card: { card: string; kind: string; status: string } | null;
  readonly payload?: Readonly<Record<string, string>> | null;
  readonly options: readonly { card: string; kind: string; status: string }[];
  readonly editable: readonly string[];
  readonly deadline_in: number;
  readonly claimed_by?: string | null;
  readonly lease_in?: number | null;
  readonly version?: number;
}

interface Row {
  readonly base: FixtureApproval;
  deadline: number;
  claimedBy: string | null;
  leaseUntil: number;
  version: number;
}

const nowS = () => Date.now() / 1000;

export const fixtureApprovalRows = {
  replacement: {
    id: 'a1b2c3d4e5f60718', call_id: 'c'.repeat(28) + '7q2k', caller_label: 'Call ref 7Q2K', line: 'Cards line', tool: 'order_replacement_card',
    card: { card: 'card-1', kind: 'debit', status: 'frozen' }, options: [{ card: 'card-2', kind: 'credit', status: 'active' }], editable: ['card'], deadline_in: 110,
  },
  freezeHeld: {
    id: 'b2c3d4e5f6071829', call_id: 'd'.repeat(28) + '4m8t', caller_label: 'Call ref 4M8T', line: 'Cards line', tool: 'request_freeze',
    card: { card: 'card-1', kind: 'credit', status: 'active' }, options: [], editable: [], deadline_in: 75, claimed_by: 'sam', lease_in: 24,
  },
  dispute: {
    id: 'c3d4e5f607182930', call_id: 'e'.repeat(28) + '9w3h', caller_label: 'Call ref 9W3H', line: 'Disputes line', tool: 'open_dispute',
    card: null, options: [], editable: [], deadline_in: 90,
    payload: { txn: 'txn-2', amount: '-189.99', description: 'Northwind Electronics', posted: '2026-11-11', reason: 'I never bought this' },
  },
  forget: {
    id: 'd4e5f60718293a4b', call_id: 'f'.repeat(28) + '2p6x', caller_label: 'Call ref 2P6X', line: 'Main line', tool: 'forget_me',
    card: null, options: [], editable: [], deadline_in: 90, payload: { scope: 'everything' },
  },
} as const satisfies Record<string, FixtureApproval>;

/** Undefined until the first read: the initial deadlines count from when the list is first looked at, not from page load. */
let stored: Row[] | undefined;
const rowsNow = (): Row[] => (stored ??= [fixtureApprovalRows.replacement, fixtureApprovalRows.freezeHeld].map(toRow));
const lastCoach = new Map<string, number>();

const toRow = (base: FixtureApproval): Row => ({
  base,
  deadline: nowS() + base.deadline_in,
  claimedBy: base.claimed_by ?? null,
  leaseUntil: base.lease_in == null ? 0 : nowS() + base.lease_in,
  version: base.version ?? 1,
});

export function setFixtureApprovals(next: readonly FixtureApproval[]): void {
  stored = next.map(toRow);
}

export function resetFixtureApprovals(): void {
  stored = undefined;
  lastCoach.clear();
  fixes = undefined;
}

function view(row: Row, now: number) {
  const lease = row.claimedBy !== null && row.leaseUntil > now ? row.leaseUntil - now : null;
  const { id, call_id, caller_label, line, tool, card, editable, payload } = row.base;
  return {
    id, call_id, caller_label, line, tool, card, editable, payload: payload ?? null,
    options: row.base.editable.includes('card') ? row.base.options : [],
    state: row.claimedBy === null ? 'open' : 'claimed',
    approvers: ['agent', 'supervisor'],
    deadline_in: Math.round(Math.max(0, row.deadline - now) * 10) / 10,
    claimed_by: lease === null ? null : row.claimedBy,
    lease_in: lease === null ? null : Math.round(lease * 10) / 10,
    version: row.version,
  };
}

interface Outcome { readonly status: number; readonly body?: unknown; readonly code?: string }

export function fixtureApprovalList(): Record<string, unknown> {
  const now = nowS();
  stored = rowsNow().filter((row) => row.deadline > now); // a lapsed deadline closes the review, as call-state does on read
  return { approvals: stored.map((row) => view(row, now)), server_time: now };
}

export function fixtureClaim(id: string, body: unknown, user: string): Outcome {
  const row = rowsNow().find((r) => r.base.id === id);
  if (!row) return { status: 404, code: 'not_found' };
  const now = nowS();
  const version = (body as { version?: unknown } | undefined)?.version;
  const heldByOther = row.claimedBy !== null && row.claimedBy !== user && row.leaseUntil > now;
  if (version !== row.version || heldByOther || row.deadline <= now) return { status: 409, code: 'conflict' };
  row.claimedBy = user;
  row.leaseUntil = now + LEASE_S;
  row.version += 1;
  return { status: 200, body: view(row, now) };
}

export function fixtureDecide(id: string, body: unknown, user: string): Outcome {
  const row = rowsNow().find((r) => r.base.id === id);
  if (!row) return { status: 404, code: 'not_found' };
  const now = nowS();
  const { outcome, version, card } = (body ?? {}) as { outcome?: unknown; version?: unknown; card?: unknown };
  if (outcome !== 'approve' && outcome !== 'reject' && outcome !== 'edit') return { status: 422, code: 'invalid_request' };
  if (outcome === 'edit' && !(row.base.editable.includes('card') && row.base.options.some((o) => o.card === card))) return { status: 422, code: 'invalid_request' };
  if (outcome !== 'edit' && card !== undefined) return { status: 422, code: 'invalid_request' };
  if (row.claimedBy !== user || row.leaseUntil <= now || version !== row.version || row.deadline <= now) return { status: 409, code: 'conflict' };
  stored = rowsNow().filter((r) => r !== row);
  return { status: 200, body: { id, state: outcome === 'approve' ? 'approved' : outcome === 'reject' ? 'rejected' : 'edited' } };
}

/** One note per call every 20 s; a second one sooner is refused with a 409, as call-state's "coach too soon". */
export function fixtureCoach(callId: string, body: unknown): Outcome {
  const code = (body as { code?: unknown } | undefined)?.code;
  if (code !== 'apologise_then_answer' && code !== 'calm_and_brief' && code !== 'check_in') return { status: 422, code: 'invalid_request' };
  const now = nowS();
  const last = lastCoach.get(callId);
  if (last !== undefined && now - last < COACH_GAP_S) return { status: 409, code: 'conflict' };
  lastCoach.set(callId, now);
  return { status: 200, body: {} };
}

export interface FixtureCorrection {
  readonly action: 'order_replacement_card' | 'request_freeze';
  readonly current: { card: string; kind: string; status: string };
  readonly options: readonly { card: string; kind: string; status: string }[];
}

export const fixtureCorrectionRows = {
  replacement: {
    action: 'order_replacement_card',
    current: { card: 'card-1', kind: 'debit', status: 'active' },
    options: [{ card: 'card-2', kind: 'credit', status: 'active' }, { card: 'card-3', kind: 'debit', status: 'frozen' }],
  },
} as const satisfies Record<string, FixtureCorrection>;

const FIX_LIMIT = 3;
interface Fix { row: FixtureCorrection; made: number }
let fixes: Map<string, Fix> | undefined;
const fixesNow = () => (fixes ??= new Map([['a210', { row: fixtureCorrectionRows.replacement, made: 0 }]]));

export function setFixtureCorrections(next: Readonly<Record<string, FixtureCorrection>>): void {
  fixes = new Map(Object.entries(next).map(([id, row]) => [id, { row, made: 0 }]));
}

export function fixtureCorrection(callId: string): Outcome {
  const fix = fixesNow().get(callId);
  const correction = fix ? { action: fix.row.action, field: 'card', current: fix.row.current, options: fix.row.options } : null;
  return { status: 200, body: { call_id: callId, caller_label: `Call ref ${callId.slice(-4).toUpperCase()}`, correction } };
}

/** Compare and set, as call-state fix_field: the card the person saw must still be the captured one; three changes per action at most. */
export function fixtureCorrect(callId: string, body: unknown): Outcome {
  const { field, value, current } = (body ?? {}) as { field?: unknown; value?: unknown; current?: unknown };
  if (field !== 'card' || typeof value !== 'string' || typeof current !== 'string') return { status: 422, code: 'invalid_request' };
  const fix = fixesNow().get(callId);
  if (fix?.row.current.card !== current || fix.made >= FIX_LIMIT) return { status: 409, code: 'conflict' };
  const picked = fix.row.options.find((o) => o.card === value);
  if (!picked) return { status: 400, code: 'bad_request' };
  const old = fix.row.current;
  fix.row = { ...fix.row, current: picked, options: [old, ...fix.row.options.filter((o) => o !== picked)] };
  fix.made += 1;
  return { status: 200, body: { call_id: callId, field: 'card', old: { card: old.card, kind: old.kind }, new: { card: picked.card, kind: picked.kind } } };
}
