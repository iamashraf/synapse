import type { Me, Permission, Role } from '@/api';

/** Anything the server sent with a `can` list (spec 6.2): a call, a document, a review. */
export interface Resource {
  readonly can: readonly string[];
}

/**
 * The one place the console decides what to show. It reads only lists the server sent:
 * the user's permissions from /api/me and, when given, the resource's own `can` list.
 * Both must allow the action. An action nobody listed is denied, so unknown actions deny.
 *
 * This only hides or disables controls. The server enforces everything.
 */
export function can(me: Pick<Me, 'permissions'> | undefined, action: Permission, resource?: Resource): boolean {
  if (me === undefined) return false;
  if (!me.permissions.includes(action)) return false;
  return resource === undefined || resource.can.includes(action);
}

// The contract's role table (v1.2). Each role holds its own list; admin holds all of them.
const READ = ['calls.read', 'approvals.decide', 'calls.correct'] as const;
const SUPERVISE = [...READ, 'calls.watch', 'calls.monitor', 'calls.take_over', 'calls.coach', 'desk.handle', 'flows.read', 'lines.read', 'routing.mode', 'reviews.read', 'reviews.score', 'answer.read', 'answer.review', 'cost.read', 'audit.read', 'customers.unlock', 'studio.read', 'studio.disable', 'studio.stepup', 'prompts.read', 'prompts.feedback', 'prompts.release'] as const;
// Contract v1.6b: admins hold no calls.* permission. They see flows, lines and users, not calls.
const ADMIN = ['flows.read', 'lines.read', 'flows.draft', 'flows.publish', 'lines.bind', 'users.read', 'users.manage', 'routing.mode', 'tools.read', 'tools.draft', 'tools.transition', 'studio.chat', 'studio.read', 'studio.build', 'studio.promote', 'studio.disable', 'studio.stepup', 'audit.read', 'erasure.run', 'prompts.read', 'prompts.feedback', 'prompts.release'] as const;
// Mirrors the server's flow_designer entry: builds, tests and publishes; no users, no erasure, no calls.
const FLOW_DESIGNER = ['flows.read', 'lines.read', 'flows.draft', 'flows.publish', 'lines.bind', 'tools.read', 'tools.draft', 'tools.transition', 'retrieval.read', 'sim.run', 'studio.chat', 'studio.read', 'studio.build', 'studio.promote', 'studio.disable', 'studio.stepup'] as const;
// Mirrors the server's superuser entry (routes_table.py ROLE_PERMISSIONS): setup and people, no calls and no tools.
const SUPERUSER = ['flows.read', 'lines.read', 'flows.draft', 'flows.publish', 'lines.bind', 'users.manage', 'users.read', 'users.create', 'users.disable', 'audit.read', 'erasure.run'] as const;
// insights.read: attached by role name so a new role's own list is untouched (routes_table.py INSIGHTS_ROLES).
const INSIGHTS = 'insights.read';
const rolePermissions: Readonly<Record<Role, readonly string[]>> = {
  agent: [...READ, 'desk.handle', 'desk.transfer'],
  supervisor: [...SUPERVISE, INSIGHTS],
  flow_designer: [...FLOW_DESIGNER, INSIGHTS],
  admin: [...ADMIN, INSIGHTS],
  superuser: [...SUPERUSER, INSIGHTS],
};
const roleNames: Readonly<Record<Role, string>> = { agent: 'an agent', supervisor: 'a supervisor', flow_designer: 'a flow designer', admin: 'an administrator', superuser: 'a superuser' };

/** "a supervisor" for the role name, for a sentence; a person who holds several: "an administrator and a supervisor". */
export const roleName = (roles: Role | readonly Role[]): string => (typeof roles === 'string' ? roleNames[roles] : roles.map((role) => roleNames[role]).join(' and '));

/** The roles that hold a permission, as one phrase: "a supervisor or an administrator". Unlisted permissions are the administrator's. */
export function rolesFor(permission: Permission): string {
  const names = (Object.keys(rolePermissions) as Role[]).filter((role) => rolePermissions[role].includes(permission)).map(roleName);
  if (names.length === 0) return roleNames.admin;
  const last = names.pop();
  return names.length === 0 ? (last ?? '') : `${names.join(', ')} or ${last ?? ''}`;
}
