/** Validators for the builder assistant routes (branch track-builder-chat, synapse/studio/api/assistant.py). */
import { parseFlowGraph } from './schemas';
import { arrayOf, bool, field, jsonValue, literal, nullable, num, object, optional, str, type Parser } from './validate';

export const parseChatSession = object({ id: str, status: str, turns: num, tokens: num });

export const parseMessageAck = object({ messageId: field('message_id', num) });

export const parseTranscript = object({ text: str });

export const parseDraft = object({
  kind: str, name: str, rev: num, body: jsonValue, updatedBy: field('updated_by', str), updatedAt: field('updated_at', str),
  validation: nullable(object({ ok: bool, issues: arrayOf(object({ code: str, path: str, message: str })) })),
  activeVersion: field('active_version', nullable(str)),
  waitingVersion: field('waiting_version', nullable(str)),
  /** A flow draft also as a canvas graph; null when the saved body does not load as a flow, absent for other kinds. */
  graph: optional(nullable(parseFlowGraph)),
});

/** The studio draft a hand save wrote: only its new revision is read. */
export const parseDraftSaved = object({ rev: num });

/** A flow version: only its canvas graph is read (null when the stored body does not load). */
export const parseFlowVersionGraph = object({ graph: nullable(parseFlowGraph) });

/** One page of the studio's blocks of every kind (the workspace keeps the flows). */
export const parseBlocks = object({
  items: arrayOf(object({
    kind: str, name: str, draftRev: field('draft_rev', nullable(num)),
    latest: nullable(object({ version: str, state: str })),
    live: nullable(object({ version: str })),
  })),
  next: nullable(str),
});

export const parseSubmitResult = object({ kind: str, name: str, version: str, state: str });

export const parseChatMessages = object({
  items: arrayOf(
    object({
      id: num,
      role: literal('admin', 'assistant', 'tool'),
      text: str,
      attachments: optional(arrayOf(str)),
      code: optional(nullable(str)),
      ok: optional(bool),
    }),
  ),
  next: nullable(num),
});

/** The studio's key path (a list, so a key holding a dot stays one key), shown as one dotted label. */
const keyPath: Parser<string> = (value, path = '$') => arrayOf(str)(value, path).join('.');

/** The differ's change (synapse/studio/assistant/staging.py diff_bodies). Only `id` is promised; the rest is read when present. */
const parseChange = object({
  id: str,
  path: optional(keyPath),
  op: optional(literal('add', 'remove', 'replace')),
  before: optional(jsonValue),
  after: optional(jsonValue),
  risk: optional(str),
});

const parseWalk = object({ edges: num, edgesCovered: field('edges_covered', num), issues: arrayOf(str) });

export const parseProposal = object({
  id: str,
  kind: str,
  name: str,
  baseRev: field('base_rev', nullable(num)),
  diff: object({ changes: arrayOf(parseChange), walk: optional(parseWalk) }),
  risk: str,
  riskRaising: field('risk_raising', bool),
  status: literal('staged', 'accepted', 'rejected', 'invalid'),
  issues: arrayOf(object({ code: str, path: str, message: str })),
});

export const parseProposals = object({ items: arrayOf(parseProposal) });

export const parseAcceptResult = object({ kind: str, name: str, rev: num });
