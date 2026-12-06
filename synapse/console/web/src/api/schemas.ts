/** Validators for every modelled response. Add one when you add an endpoint. */
import {
  arrayOf, bool, droppedOf, field, jsonValue, literal, nullable, num, object, optional, recordOf, rowsOf, ShapeError, str,
  type Infer, type JsonValue, type Parser,
} from './validate';

/** A transcript line's sequence number: a non-negative safe integer. */
export const seqNum: Parser<number> = (value, path = '$') => {
  if (typeof value === 'number' && Number.isSafeInteger(value) && value >= 0) return value;
  throw new ShapeError(path, 'non-negative integer');
};

/** A line's seq off the wire (REST or live): a bad one reads as missing, so the line is never lost for it. The cut event's seq stays strict (`seqNum`). */
export const lenientSeq: Parser<number | undefined> = (value, path = '$') => {
  try {
    return optional(seqNum)(value, path);
  } catch {
    return undefined;
  }
};

export const ROLES = ['agent', 'supervisor', 'flow_designer', 'admin', 'superuser'] as const;

export const parseNavEntry = object({
  id: str,
  label: str,
  /** Group heading in the side navigation: "Work", "Tools". */
  group: str,
  path: str,
  /** An icon name. The shell falls back to a default for an unknown one. */
  icon: str,
});

/** GET /api/me as the contract writes it (snake_case, the user nested). */
const parseMeWire = object({
  user: object({ id: str, name: str, role: literal(...ROLES) }),
  permissions: arrayOf(str),
  nav: arrayOf(parseNavEntry),
  /** Every role the person holds (v1.6); `user.role` is the highest. Absent from an older server. */
  roles: optional(arrayOf(literal(...ROLES))),
  /** Where to land after sign-in (v1.6d), decided by the server. Absent from an older server. */
  home: optional(str),
  /** Held in memory only (spec 6.4). */
  csrf: str,
  /** False when the server sends this user no event stream. */
  liveUpdates: field('live_updates', bool),
});

/** The UI's flat, camelCase session: the wire's `user` fields beside the rest. */
export const parseMe = (value: unknown, path?: string) => {
  const { user, roles, home, ...rest } = parseMeWire(value, path);
  // A home that is not an app path ("/x") is ignored: the console computes one from the nav instead.
  const safeHome = home !== undefined && /^\/(?!\/)/.test(home) ? home : null;
  return { ...user, roles: (roles?.length ? roles : [user.role]) as readonly (typeof ROLES)[number][], home: safeHome, ...rest };
};

export const parsePresenceAck = object({
  presence: literal('ready', 'not_ready', 'on_call', 'offline'),
});

/** A trace id is 32 lower-case hex characters, or null when the call has no trace. */
const parseTraceId: Parser<string> = (value, path = '$') => {
  const text = str(value, path);
  if (!/^[0-9a-f]{32}$/.test(text)) throw new ShapeError(path, '32 hex characters');
  return text;
};

/** A speaker this console does not know shows as 'other' and never fails the parse; a non-string still does. */
export const speaker: Parser<'caller' | 'agent' | 'system' | 'person' | 'other'> = (value, path = '$') => {
  const s = str(value, path);
  return s === 'caller' || s === 'agent' || s === 'system' || s === 'person' ? s : 'other';
};

/** Why a call ended: one of call-state's store.END_REASONS (labelled in features/wall/messages.ts); any other string is kept and shown generically. Null while live or when absent. */
const endedReason = field('ended_reason', (value, path = '$') => (value === undefined ? null : nullable(str)(value, path)));
/** When the call ended. Only the detail sends it (null while live and on an older row); the list has none, a call.ended event sets it. */
const endedAt = field('ended_at', (value, path = '$') => (value === undefined ? null : nullable(str)(value, path)));

/** `voice` or `chat`; absent or null means voice. Any other string is kept and shown as 'Other'. */
const channel: Parser<string> = (value, path = '$') => (value === undefined || value === null ? 'voice' : str(value, path));

const callFields = {
  channel,
  id: str,
  // The gateway replaces a malformed value with null, so these may be null (the screens show a dash).
  line: nullable(str),
  flow: nullable(str),
  version: nullable(str),
  step: nullable(str),
  stepType: field('step_type', nullable(str)),
  /** Null on a step that has no agent (a `say` step). The contract does not say; null is accepted. */
  agent: nullable(str),
  /** "unverified" | "verified" | any other tier the server names. */
  tier: nullable(str),
  state: literal('live', 'ended'),
  startedAt: field('started_at', nullable(str)),
  stepEnteredAt: field('step_entered_at', nullable(str)),
  traceId: field('trace_id', nullable(parseTraceId)),
  endedReason,
  endedAt,
  /** Per-resource permission list (spec 6.2). `can()` reads this. */
  can: arrayOf(str),
};

export const parseCall = object(callFields);

/** GET /api/calls?state=live. `next` follows flows and lines. */
const parseCallListWire = object({ items: arrayOf((value) => value), next: nullable(str) });
export const parseCallList: Parser<{ items: Infer<typeof parseCall>[]; next: string | null; dropped: number }> = (value, path = '$') => {
  const { items, next } = parseCallListWire(value, path);
  // A row whose id the gateway nulled is dropped; any other bad row still fails the list.
  const good = items.flatMap((entry, index) =>
    typeof entry === 'object' && entry !== null && (entry as { id?: unknown }).id === null ? [] : [parseCall(entry, `${path}.items[${String(index)}]`)],
  );
  return { items: good, next, dropped: items.length - good.length };
};

/** An AI line's cited documents (staff only). */
export const citedSources = optional(nullable(arrayOf(object({ document: nullable(str), headingPath: field('heading_path', nullable(str)), effectiveDate: field('effective_date', optional(nullable(str))) }))));

/** GET /api/calls/{id}: the item plus trace_ref, the masked transcript, the path taken and the graph it ran. */
export const parseCallDetail = object({
  ...callFields,
  traceRef: field('trace_ref', nullable(str)),
  traceUrl: field('trace_url', optional(nullable(str))),
  transcript: arrayOf(object({ at: nullable(str), who: nullable(speaker), text: nullable(str), seq: lenientSeq, final: optional(bool), channel: optional(str), truncated: optional(bool), sources: citedSources, flag: optional(object({ kind: literal('injection'), reason: str })) })),
  path: arrayOf(object({ step: nullable(str), event: nullable(str), at: nullable(str) })),
  graphRef: field('graph_ref', nullable(object({ flow: nullable(str), version: nullable(str) }))),
  /** Counts of what memory gave the call (no content); null or absent when it gave nothing. */
  memory: optional(nullable(object({ facts: seqNum, openItems: field('open_items', seqNum) }))),
});

/** GET /api/health: no auth. `dev_banner` is true on the plain-HTTP demo posture. */
export const parseHealth = object({ ok: bool, devBanner: field('dev_banner', bool) });


/** POST /api/login: 204 (no body) signs in; a later 200 {second_factor: "totp"} asks for a second step. */
export const parseLoginResult: Parser<{ readonly kind: 'signed_in' } | { readonly kind: 'second_factor'; readonly factor: 'totp' }> = (value, path = '$') => {
  if (value === undefined) return { kind: 'signed_in' };
  const { secondFactor } = object({ secondFactor: field('second_factor', literal('totp')) })(value, path);
  return { kind: 'second_factor', factor: secondFactor };
};

const parseCatalogueField = object({
  name: str,
  kind: str,
  required: bool,
  min: optional(num),
  max: optional(num),
  options: optional(arrayOf(str)),
});

/** synapse.tools.spec.Kind, in the order the canvas picker groups them. */
export const TOOL_KINDS = ['lookup', 'bank_action', 'session', 'memory', 'knowledge', 'connector', 'control'] as const;

export const parseCatalogue = object({
  stepTypes: field(
    'step_types',
    arrayOf(
      object({
        type: str,
        fields: arrayOf(parseCatalogueField),
        events: object({ fixed: arrayOf(str), prefixes: arrayOf(str) }),
      }),
    ),
  ),
  agents: arrayOf(object({ id: str, label: str, tools: arrayOf(str), promptVersion: field('prompt_version', nullable(str)) })),
  tools: arrayOf(
    object({
      name: str,
      label: str,
      stateChanging: field('state_changing', bool),
      kind: literal(...TOOL_KINDS),
      sideEffect: field('side_effect', literal('read', 'write')),
      /** Built-ins are active; a connector tool carries its console state. */
      state: str,
    }),
  ),
  lines: arrayOf(object({ id: str, kind: literal('fixed', 'built'), label: str, text: optional(str) })),
  limits: recordOf(jsonValue),
});

const FLOW_STATES = ['candidate', 'active', 'retired', 'rejected'] as const;

const parseFlowSummary = object({
  name: str,
  description: str,
  active: nullable(str),
  versions: arrayOf(
    object({ version: str, state: literal(...FLOW_STATES), sha256: str, createdAt: field('created_at', str), by: str }),
  ),
  /** Phone numbers bound to this flow (v1.5). Absent from an older server. */
  bindings: optional(arrayOf(object({ line: str, version: str, testOnly: field('test_only', bool) }))),
  can: arrayOf(str),
});
export const parseFlowList = object({ items: rowsOf(parseFlowSummary), dropped: field('items', droppedOf(parseFlowSummary)), next: nullable(str) });

/** A step: `id` and `type` plus whatever fields the catalogue gives that type. */
export type FlowNode = { readonly id: string; readonly type: string } & Readonly<Record<string, JsonValue>>;

const parseFlowNode: Parser<FlowNode> = (value, path = '$') => {
  const record = recordOf(jsonValue)(value, path);
  const { id, type } = record;
  if (typeof id !== 'string') throw new ShapeError(`${path}.id`, 'string');
  if (typeof type !== 'string') throw new ShapeError(`${path}.type`, 'string');
  return { ...record, id, type };
};

/** The gateway sends the integer 1 (Literal[1]); kept as received so a draft or validate request sends it back unchanged. */
const parseFlowSchema: Parser<string | number> = (value, path = '$') => (typeof value === 'number' ? num(value, path) : str(value, path));

export const parseFlowGraph = object({
  schema: parseFlowSchema,
  flow: str,
  description: str,
  start: str,
  /** Schema 2: typed author state, kept as sent so a save writes it back unchanged. Absent on a v1 flow. */
  state: optional(recordOf(jsonValue)),
  nodes: arrayOf(parseFlowNode),
  edges: arrayOf(object({ from: str, event: str, to: str, line: optional(str) })),
});

export const parseFlowVersion = object({
  name: str,
  version: str,
  state: literal(...FLOW_STATES),
  sha256: str,
  graph: parseFlowGraph,
  /** Canvas positions keyed by node id. Never part of the document hash. */
  layout: nullable(recordOf(object({ x: num, y: num }))),
  can: arrayOf(str),
});

export const parseIssue = object({
  code: str,
  severity: literal('error', 'warning'),
  step: optional(str),
  event: optional(str),
  message: str,
  /** The field the issue is about, as dotted keys from the document root. */
  path: optional(str),
});

export const parseValidation = object({
  ok: bool,
  issues: arrayOf(parseIssue),
  coverage: object({ edges: num, covered: num }),
  /** Mermaid text of the compiled LangGraph graph; empty when it cannot be built. Absent from an older server. */
  picture: optional(str),
});

export const parseDraftAck = object({ version: str, state: literal('candidate'), sha256: str, picture: optional(str) });

export const parsePublishResult = object({
  // A committed publish must never read as failed: state and gate may be absent (contract v1.6i), wrong types still fail.
  state: optional(literal('active')),
  gate: optional(object({ ok: bool, checks: arrayOf(object({ name: str, ok: bool, detail: str })) })),
});

export const parseLine = object({
  id: str,
  label: str,
  number: nullable(str),
  flow: str,
  version: str,
  testOnly: field('test_only', bool),
  boundAt: field('bound_at', nullable(str)),
  by: nullable(str),
  can: arrayOf(str),
});

/* Retrieval settings (synapse/console/retrieval_api.py). */
export const parseRetrievalSettings = object({
  topK: field('top_k', num),
  temperature: nullable(num),
  topP: field('top_p', nullable(num)),
  citationRequired: field('citation_required', bool),
});
export const parseRetrievalList = object({
  items: arrayOf(object({ scope: str, settings: parseRetrievalSettings, citationLocked: field('citation_locked', bool) })),
  sampling: bool, // the model that answers accepts temperature and top-p; false: neither is offered
});
export const parseRetrievalSaved = object({ scope: str, settings: parseRetrievalSettings });

export const parseLineList = object({ items: rowsOf(parseLine), dropped: field('items', droppedOf(parseLine)), next: nullable(str) });

/** GET /api/lines/shadowed (synapse/console/adopt.py): studio lines whose callers flows/ takes. */
const parseShadowedLine = object({ line: str, reason: literal('line_id', 'number'), reaches: str });
export const parseShadowedLines = object({ items: rowsOf(parseShadowedLine), dropped: field('items', droppedOf(parseShadowedLine)) });

/* The agent desk (gateway /api/agent/*, synapse/console/agent_api.py). Wire names are snake_case. */
const parseHandoffKind = literal('voice', 'chat');

export const parseOffer = object({
  eid: str,
  callId: field('call_id', str),
  priority: str,
  trigger: str,
  reason: str,
  offerExpires: field('offer_expires', num),
  summary: str,
  verification: optional(str),
  transferredFrom: field('transferred_from', optional(str)),
  kind: parseHandoffKind,
});

/** One bad row is dropped, not the list, so a single odd offer never blanks the desk; `dropped` says how many. */
export const parseOfferList = object({ offers: rowsOf(parseOffer), dropped: field('offers', droppedOf(parseOffer)) });

const parseHandoffBase = { eid: str, state: str, room: str, identity: str };
const parseHistoryLine = object({ seq: num, role: literal('caller', 'agent', 'person'), text: str, ts: str });
const parseVoiceHandoff = object({ ...parseHandoffBase, kind: literal('voice'), token: str, wsUrl: field('ws_url', optional(str)) });
const parseChatHandoff = object({ ...parseHandoffBase, kind: literal('chat'), history: arrayOf(parseHistoryLine),
  historyDropped: field('history_dropped', (value, path = '$') => (value === undefined || value === null ? 0 : seqNum(value, path))),
});

/** Accept's answer. `kind` decides the shape: voice needs the LiveKit token and ignores history; chat needs history (text only) and has no token. */
export const parseAcceptHandoff: Parser<Infer<typeof parseVoiceHandoff> | Infer<typeof parseChatHandoff>> = (value, path = '$') => {
  const { kind } = object({ kind: parseHandoffKind })(value, path);
  return kind === 'voice' ? parseVoiceHandoff(value, path) : parseChatHandoff(value, path);
};

/** GET /api/agent/escalations/mine: the agent's own open escalation, to restore the desk after a reload. `wrapUp` has no token or history to join. */
const parseOpenEscalation = object({
  ...parseHandoffBase, callId: field('call_id', str), kind: parseHandoffKind,
  token: nullable(str), wsUrl: field('ws_url', optional(nullable(str))),
  history: arrayOf(parseHistoryLine), historyDropped: field('history_dropped', seqNum),
  transferred: (value, path = '$') => (value === undefined || value === null ? false : bool(value, path)),
  transferredTo: field('transferred_to', optional(nullable(str))),
});
export const parseRestore: Parser<{
  open: { callId: string; wrapUp: boolean; transferred: boolean; transferredTo: string | null; handoff: Infer<typeof parseAcceptHandoff> } | null; presence: string | null; reason: string | null;
}> = (value, path = '$') => {
  const { open, presence, reason: said } = object({ open: nullable(parseOpenEscalation), presence: nullable(str), reason: optional(nullable(str)) })(value, path);
  const reason = said ?? null;
  if (!open) return { open: null, presence, reason };
  const wrapUp = open.state === 'wrap_up';
  if (open.kind === 'voice' && !wrapUp && !open.token) throw new ShapeError(`${path}.open.token`, 'string');
  const { callId, token, wsUrl, history, historyDropped, transferred, transferredTo, ...base } = open;
  const handoff = open.kind === 'voice'
    ? { ...base, kind: 'voice' as const, token: token ?? '', ...(wsUrl ? { wsUrl } : {}) }
    : { ...base, kind: 'chat' as const, history, historyDropped };
  return { open: { callId, wrapUp, transferred, transferredTo: transferredTo ?? null, handoff }, presence, reason };
};
/** GET .../transfer-targets: the other queues, each with whether it is open and has someone signed in. */
export const parseTransferTargets = object({ queues: arrayOf(object({ qid: str, name: str, open: bool, staffed: bool })) });
/** POST .../transfer: `queued` carries the NEW escalation's eid (never the desk's own call); `transferred` is a repeat after that row ended. */
export const parseTransferOut = object({ eid: str, state: literal('queued', 'transferred'), qid: nullable(str), name: nullable(str) });
export const parseAgentPresenceAck = object({ state: literal('ready', 'not_ready', 'offline') });
export const parseHeartbeat = object({ presence: nullable(literal('ready', 'not_ready', 'offline', 'reserved', 'on_call', 'wrap_up')), reason: nullable(str) });
export const parseSayAck = object({ ok: bool });
// LiveKit tokens: parsed to strings for the join and never rendered, logged or stored.
export const parseMonitorStart = object({ mode: literal('listen', 'whisper'), wsUrl: field('ws_url', str), listen: str, aside: nullable(str) });
export const parseAside = object({ aside: nullable(object({ token: str, wsUrl: field('ws_url', str) })) });
export const parseDeclineAck = object({ eid: str, state: str });
/** Hand-back's answer. With a summary the disposition is saved at once: `presence` is where the person goes (no wrap-up form). */
export const parseEndAck = object({ eid: str, state: str, presence: optional(str), disposition: optional(str) });
export const parseWrapupAck = object({ state: str, disposition: literal('resolved', 'callback_needed', 'transferred', 'no_answer') });

// Staff review of a pending action (gateway agent_api.py, call-state review_routes.py). Closed codes and card handles only.
const parseApprovalCard = object({ card: str, kind: literal('debit', 'credit'), status: literal('active', 'frozen') });
export const parseApproval = object({
  id: str,
  callId: field('call_id', str),
  callerLabel: field('caller_label', str),
  line: str,
  tool: literal('order_replacement_card', 'request_freeze'),
  state: literal('open', 'claimed'),
  card: nullable(parseApprovalCard),
  options: arrayOf(parseApprovalCard),
  approvers: arrayOf(str),
  editable: arrayOf(str),
  deadlineIn: field('deadline_in', num),
  claimedBy: field('claimed_by', nullable(str)),
  leaseIn: field('lease_in', nullable(num)),
  version: num,
});

/** One bad row is dropped, not the list: an unknown action or card kind never blanks the screen; `dropped` says how many. */
export const parseApprovalList = object({ approvals: rowsOf(parseApproval), dropped: field('approvals', droppedOf(parseApproval)) });
export const parseDecideAck = object({ id: str, state: literal('approved', 'rejected', 'edited') });

// A person corrects a captured field of the assistant's pending action (call-state review_routes.py). Card handles only, never digits.
// `status` stays a string: the captured card may be in any bank state, and the screen words the ones it knows.
const parseFixCard = object({ card: str, kind: literal('debit', 'credit'), status: str });
export const parseCorrectionView = object({
  callId: field('call_id', str),
  callerLabel: field('caller_label', str),
  correction: nullable(object({
    action: literal('order_replacement_card', 'request_freeze'),
    field: literal('card'),
    current: parseFixCard,
    options: arrayOf(parseFixCard),
  })),
});
const parseFixSide = object({ card: str, kind: literal('debit', 'credit') });
export const parseCorrectAck = object({ callId: field('call_id', str), field: literal('card'), old: parseFixSide, new: parseFixSide });
