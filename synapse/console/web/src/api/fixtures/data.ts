/**
 * Typed fake data. Fake by construction: invented names, ids and numbers from the reserved
 * fictional range, no real person, no real account, no secret.
 * Because every value is typed with the API types, a fixture that drifts from the schema fails typecheck.
 */
import type { CallList, CallSummary, Me, MyStats, NavEntry, QueueList, Team } from '../types';
import type { FixtureUserKey } from './control';

const FIXTURE_CSRF = 'fixture-csrf-token';

const settingsNav: NavEntry = { id: 'settings', label: 'Settings', group: 'Account', path: '/settings', icon: 'sliders' };
const statesNav: NavEntry = { id: 'states', label: 'Panel states', group: 'Tools', path: '/states', icon: 'layers' };

export const fixtureUsers: Readonly<Record<FixtureUserKey, Me>> = {
  agent: {
    id: 'u-agent-1',
    name: 'Ava Agent',
    roles: ['agent'],
    team: 'team-1',
    skills: ['cards', 'accounts'],
    dataTier: 'full',
    permissions: [
      'agent.presence.set', 'escalation.accept', 'consult.answer', 'call.context', 'call.memory',
      'call.action', 'call.control', 'call.wrapup', 'review.read',
    ],
    nav: [
      { id: 'desk', label: 'Agent desk', group: 'Work', path: '/desk', icon: 'headset' },
      statesNav,
      settingsNav,
    ],
    csrf: FIXTURE_CSRF,
    liveUpdates: true,
  },
  supervisor: {
    id: 'u-sup-1',
    name: 'Sol Supervisor',
    roles: ['supervisor'],
    team: 'team-1',
    skills: ['cards', 'accounts', 'disputes'],
    dataTier: 'full',
    permissions: [
      'agent.presence.set', 'call.context', 'call.memory', 'call.view_live', 'call.intervene', 'call.listen',
      'call.whisper', 'call.barge', 'call.takeover', 'team.view', 'team.presence.force', 'review.read',
      'review.score', 'answer.read', 'answer.verdict',
    ],
    nav: [
      { id: 'wall', label: 'Live wall', group: 'Work', path: '/wall', icon: 'activity' },
      { id: 'team', label: 'Team', group: 'Work', path: '/team', icon: 'users' },
      { id: 'quality', label: 'Quality', group: 'Work', path: '/quality', icon: 'flag' },
      { id: 'answers', label: 'Answer review', group: 'Knowledge', path: '/knowledge/answers', icon: 'book' },
      statesNav,
      settingsNav,
    ],
    csrf: FIXTURE_CSRF,
    liveUpdates: true,
  },
  admin: {
    id: 'u-admin-1',
    name: 'Ari Admin',
    roles: ['admin'],
    team: undefined,
    skills: [],
    dataTier: 'masked',
    permissions: [
      'answer.read', 'answer.verdict', 'document.approve', 'document.reject', 'admin.users.manage',
      'admin.routing.edit', 'admin.prompts.request', 'admin.view', 'admin.erasure.run', 'audit.read', 'audit.export',
    ],
    nav: [
      { id: 'users', label: 'Users', group: 'Admin', path: '/admin/users', icon: 'users' },
      { id: 'routing', label: 'Routing', group: 'Admin', path: '/admin/routing', icon: 'branch' },
      { id: 'ai', label: 'AI agents', group: 'Admin', path: '/admin/ai', icon: 'bot' },
      { id: 'system', label: 'System', group: 'Admin', path: '/admin/system', icon: 'activity' },
      { id: 'documents', label: 'Documents', group: 'Knowledge', path: '/knowledge/documents', icon: 'file' },
      { id: 'audit', label: 'Audit log', group: 'Admin', path: '/audit', icon: 'history' },
      statesNav,
      settingsNav,
    ],
    csrf: FIXTURE_CSRF,
    liveUpdates: true,
  },
};

/** A fixed "now" keeps screenshots and tests stable. Calls started a few minutes before it. */
export const FIXTURE_NOW = Date.UTC(2026, 10, 13, 14, 2, 11);
const minutes = (n: number) => n * 60_000;

export const fixtureCalls: readonly CallSummary[] = [
  { id: 'a210', caller: 'Caller 1001', line: 'Cards line', handler: { kind: 'ai', name: 'Lost-card AI' }, startedAt: FIXTURE_NOW - minutes(2), verification: 'level1', can: ['call.context'] },
  { id: '3f9a', caller: 'Caller 1002', line: 'Cards line', handler: { kind: 'human', name: 'Ava Agent' }, startedAt: FIXTURE_NOW - minutes(4), verification: 'level2', can: ['call.context', 'call.listen'] },
  { id: '7d61', caller: 'Caller 1003', line: 'Accounts line', handler: { kind: 'locked', name: 'Guard lock' }, startedAt: FIXTURE_NOW - minutes(3), verification: 'none', can: ['call.context'] },
  { id: 'b7c4', caller: 'Caller 1004', line: 'Payments line', handler: { kind: 'ai', name: 'Payments AI' }, startedAt: FIXTURE_NOW - minutes(1), verification: 'level1', can: [] },
];

export function callList(items: readonly CallSummary[]): CallList {
  return { items: [...items], asOf: FIXTURE_NOW };
}

export const fixtureStats: MyStats = { callsToday: 14, averageHandleSeconds: 312 };

export const fixtureQueues: QueueList = {
  queues: [
    { id: 'q-cards', name: 'Cards', waiting: 2 },
    { id: 'q-accounts', name: 'Accounts', waiting: 0 },
  ],
};

export const fixtureTeam: Team = {
  members: [
    { id: 'u-agent-1', name: 'Ava Agent', presence: 'ready' },
    { id: 'u-agent-2', name: 'Bo Agent', presence: 'on_call' },
    { id: 'u-agent-3', name: 'Cy Agent', presence: 'not_ready' },
  ],
};
