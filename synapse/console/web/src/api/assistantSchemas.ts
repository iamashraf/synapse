import { parseFlowGraph } from './schemas';
import { arrayOf, bool, droppedOf, field, jsonValue, literal, nullable, num, object, optional, rowsOf, str, type Parser } from './validate';

const issue = object({ code: str, path: str, message: str });

export const parseChatSession = object({ id: str, status: str, turns: num, tokens: num });

export const parseMessageAck = object({ messageId: field('message_id', num) });

export const parseTranscript = object({ text: str });

export const parseDraft = object({
  kind: str, name: str, rev: num, body: jsonValue, updatedBy: field('updated_by', str), updatedAt: field('updated_at', str),
  validation: nullable(object({ ok: bool, issues: arrayOf(issue) })),
  activeVersion: field('active_version', nullable(str)),
  waitingVersion: field('waiting_version', nullable(str)),
  /** A flow draft also as a canvas graph; null when the saved body does not load as a flow, absent for other kinds. */
  graph: optional(nullable(parseFlowGraph)),
});

export const parseDraftSaved = object({ rev: num });

/** A flow version: only its canvas graph is read (null when the stored body does not load). */
export const parseFlowVersionGraph = object({ graph: nullable(parseFlowGraph) });

export const parseSubmitResult = object({ kind: str, name: str, version: str, state: str });

const chatMessage = object({
  id: num,
  role: literal('admin', 'assistant', 'tool'),
  text: str,
  attachments: optional(arrayOf(str)),
  code: optional(nullable(str)),
  ok: optional(bool),
  value: optional(num),
});

export const parseChatMessages = object({ items: rowsOf(chatMessage), dropped: field('items', droppedOf(chatMessage)), next: nullable(num) });

const keyPath: Parser<string> = (value, path = '$') => arrayOf(str)(value, path).join('.');

/** The differ's change. Only `id` is promised; the rest is read when present. */
const parseChange = object({
  id: str,
  path: optional(keyPath),
  op: optional(literal('add', 'remove', 'replace')),
  before: optional(jsonValue),
  after: optional(jsonValue),
  risk: optional(str),
});

const parseWalk = object({ edges: num, edgesCovered: field('edges_covered', num), issues: arrayOf(str) });

const parseProposal = object({
  id: str,
  kind: str,
  name: str,
  baseRev: field('base_rev', nullable(num)),
  diff: object({ changes: arrayOf(parseChange), walk: optional(parseWalk) }),
  risk: str,
  riskRaising: field('risk_raising', bool),
  status: literal('staged', 'accepted', 'rejected', 'invalid'),
  issues: arrayOf(issue),
  draftDeps: field('draft_deps', optional(arrayOf(object({ kind: str, name: str })))),
});

export const parseProposals = object({
  items: rowsOf(parseProposal),
  dropped: field('items', droppedOf(parseProposal)),
  promoteOrder: field('promote_order', optional(arrayOf(object({ kind: str, name: str })))),
});

export const parseAcceptResult = object({ kind: str, name: str, rev: num });
