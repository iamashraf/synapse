import type { Me, Permission, Role } from '@/api';
import serverRoles from './serverRoles.json';

/** Anything the server sent with a `can` list: a call, a document, a review. */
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

// The server's role table (routes_table.py ROLE_PERMISSIONS, insights.read included). A python test pins this JSON to the server.
// Used only to word "who can do this"; what a user may do comes from /api/me.
const rolePermissions = serverRoles as Readonly<Record<Role, readonly string[]>>;
const roleNames: Readonly<Record<Role, string>> = { agent: 'an agent', supervisor: 'a supervisor', flow_designer: 'a flow designer', admin: 'an administrator', superuser: 'a superuser' };

export const roleName = (roles: Role | readonly Role[]): string => (typeof roles === 'string' ? roleNames[roles] : roles.map((role) => roleNames[role]).join(' and '));

/** The roles that hold a permission, as one phrase: "a supervisor or an administrator". Unlisted permissions are the administrator's. */
export function rolesFor(permission: Permission): string {
  const names = (['agent', 'supervisor', 'flow_designer', 'admin', 'superuser'] as const).filter((role) => rolePermissions[role].includes(permission)).map(roleName);
  if (names.length === 0) return roleNames.admin;
  const last = names.pop();
  return names.length === 0 ? (last ?? '') : `${names.join(', ')} or ${last ?? ''}`;
}
