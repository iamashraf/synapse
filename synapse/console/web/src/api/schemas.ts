/** Validators for every modelled response. Add one when you add an endpoint. */
import { arrayOf, bool, literal, num, object, optional, str } from './validate';

export const ROLES = ['agent', 'supervisor', 'admin', 'knowledge_reviewer', 'auditor', 'operator', 'engineer'] as const;

export const parseNavEntry = object({
  id: str,
  label: str,
  /** Group heading in the side navigation: "Work", "Tools". */
  group: str,
  path: str,
  /** An icon name. The shell falls back to a default for an unknown one. */
  icon: str,
});

export const parseMe = object({
  id: str,
  name: str,
  roles: arrayOf(literal(...ROLES)),
  team: optional(str),
  skills: arrayOf(str),
  dataTier: literal('full', 'masked'),
  permissions: arrayOf(str),
  nav: arrayOf(parseNavEntry),
  /** Held in memory only (spec 6.4). */
  csrf: str,
  /** False for auditors and knowledge reviewers: they get no event stream (spec 5.3). */
  liveUpdates: bool,
});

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
