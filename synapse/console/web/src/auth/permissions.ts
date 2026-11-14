import type { Me, Permission } from '@/api';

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
