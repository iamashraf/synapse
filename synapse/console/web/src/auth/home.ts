import type { Me, Role } from '@/api';
import { useMe } from './AuthProvider';

const rank: readonly Role[] = ['superuser', 'admin', 'flow_designer', 'supervisor', 'agent'];
// Server nav ids (routes_table.py NAV): the wall's id is `calls` (contract v1.4).
const homeId: Readonly<Record<Role, string>> = { superuser: 'overview', admin: 'overview', flow_designer: 'workflows', supervisor: 'calls', agent: 'desk' };
const floorId = 'calls'; // anyone who can watch the floor (calls.watch) lands on it, whatever else they hold

/** Where this person lands: the server's `home`, else the nav entry that is the highest role's home, else the first nav entry. Null when there is no nav. */
export function homeFor(me: Pick<Me, 'role' | 'roles' | 'home' | 'nav'>): string | null {
  if (me.home !== null) return me.home;
  const roles = me.roles.length > 0 ? me.roles : [me.role];
  const highest = rank.find((role) => roles.includes(role));
  const entry = me.nav.find((candidate) => candidate.id === floorId) ?? (highest === undefined ? undefined : me.nav.find((candidate) => candidate.id === homeId[highest]));
  return (entry ?? me.nav[0])?.path ?? null;
}

export const useHome = (): string | null => homeFor(useMe());

/** True when the path is the path of a nav entry or below one. */
export const inNav = (me: Pick<Me, 'nav'>, path: string): boolean =>
  me.nav.some((entry) => path === entry.path || path.startsWith(`${entry.path}/`));
