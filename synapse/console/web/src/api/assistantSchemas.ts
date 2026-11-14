/** Validators for the builder assistant routes (branch track-builder-chat, synapse/studio/api/assistant.py). */
import { arrayOf, bool, field, jsonValue, literal, nullable, num, object, optional, str } from './validate';

export const parseAssistantStatus = object({ up: bool, heartbeatAgeS: field('heartbeat_age_s', nullable(num)) });

export const parseChatSession = object({ id: str, status: str, turns: num, tokens: num });

export const parseMessageAck = object({ messageId: field('message_id', num) });

export const parseChatMessages = object({
  items: arrayOf(
    object({
      id: num,
      role: literal('admin', 'assistant'),
      text: str,
      attachments: optional(arrayOf(str)),
      code: optional(nullable(str)),
    }),
  ),
  next: nullable(num),
});

/** The differ's change: only `id` is promised. The rest is read when present (a stand-in differ sends path, after, removed). */
const parseChange = object({
  id: str,
  path: optional(str),
  removed: optional(bool),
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

export const parseRejectResult = object({ status: str });
