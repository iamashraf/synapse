/** Validators for every modelled response. Add one when you add an endpoint. */
import {
  arrayOf, bool, field, jsonValue, literal, nullable, num, object, optional, recordOf, ShapeError, str,
  type JsonValue, type Parser,
} from './validate';

export const ROLES = ['agent', 'supervisor', 'admin'] as const;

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
  /** Held in memory only (spec 6.4). */
  csrf: str,
  /** False when the server sends this user no event stream. */
  liveUpdates: field('live_updates', bool),
});

/** The UI's flat, camelCase session: the wire's `user` fields beside the rest. */
export const parseMe = (value: unknown, path?: string) => {
  const { user, ...rest } = parseMeWire(value, path);
  return { ...user, ...rest };
};

export const parseMyStats = object({
  callsToday: num,
  averageHandleSeconds: num,
});

export const parsePresenceAck = object({
  presence: literal('ready', 'not_ready', 'on_call', 'offline'),
});

const parseHandler = object({
  kind: literal('ai', 'human', 'locked'),
  name: str,
});

export const parseCall = object({
  id: str,
  /** Display name only, already masked by the gateway. */
  caller: str,
  line: str,
  handler: parseHandler,
  startedAt: num,
  verification: literal('none', 'level1', 'level2'),
  /** Per-resource permission list (spec 6.2). `can()` reads this. */
  can: arrayOf(str),
});

export const parseCallList = object({
  items: arrayOf(parseCall),
  /** When the server built this list (epoch ms). Data older than 2 s is shown timestamped. */
  asOf: num,
});

export const parseQueueList = object({
  queues: arrayOf(object({ id: str, name: str, waiting: num })),
});

export const parseTeam = object({
  members: arrayOf(
    object({
      id: str,
      name: str,
      presence: literal('ready', 'not_ready', 'on_call', 'offline'),
    }),
  ),
});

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
  tools: arrayOf(object({ name: str, label: str, stateChanging: field('state_changing', bool) })),
  lines: arrayOf(object({ id: str, kind: literal('fixed', 'built'), label: str, text: optional(str) })),
  limits: recordOf(jsonValue),
});

const FLOW_STATES = ['candidate', 'active', 'retired', 'rejected'] as const;

export const parseFlowList = object({
  items: arrayOf(
    object({
      name: str,
      description: str,
      active: nullable(str),
      versions: arrayOf(
        object({ version: str, state: literal(...FLOW_STATES), sha256: str, createdAt: field('created_at', str), by: str }),
      ),
      can: arrayOf(str),
    }),
  ),
  next: nullable(str),
});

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
});

export const parseValidation = object({
  ok: bool,
  issues: arrayOf(parseIssue),
  coverage: object({ edges: num, covered: num }),
});

export const parseDraftAck = object({ version: str, state: literal('candidate'), sha256: str });

export const parsePublishResult = object({
  state: literal('active'),
  gate: object({ ok: bool, checks: arrayOf(object({ name: str, ok: bool, detail: str })) }),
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

export const parseLineList = object({ items: arrayOf(parseLine), next: nullable(str) });
