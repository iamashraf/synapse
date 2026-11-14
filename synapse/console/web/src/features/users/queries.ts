import { useEffect } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { apiQuery, arrayOf, endpoints, bool, literal, nullable, object, optional, setTransport, str, type Endpoint, type Parser, type Scenario } from '@/api';
import { field } from '@/api/validate';

/** The backend's role order, lowest first. The SPA's own `Role` has no superuser, so the screen keeps its own list. */
export const ROLE_ORDER = ['agent', 'supervisor', 'admin', 'superuser'] as const;
export type UserRole = (typeof ROLE_ORDER)[number];
const role = literal(...ROLE_ORDER);

const team = object({ id: str, name: str });
export type TeamItem = ReturnType<typeof team>;

const user = object({
  id: str,
  staffId: field('staff_id', str),
  name: str,
  role,
  roles: arrayOf(role),
  status: literal('invited', 'active', 'disabled'),
  disabled: bool,
  createdAt: field('created_at', str),
  inviteExpiresAt: field('invite_expires_at', optional(str)),
  team: nullable(team),
  can: arrayOf(literal('disable', 'enable', 'reset_password')),
});
export type UserItem = ReturnType<typeof user>;

const userList = object({ items: arrayOf(user) });
const userOne = object({ user });
const invited = object({ user, invite: object({ code: str, expiresAt: field('expires_at', str) }) });
const teamList = object({ items: arrayOf(team) });
const teamOne = object({ team });
export type Invited = ReturnType<typeof invited>;

type Ep<P extends string, B, R> = Endpoint<P, B, R>;
const get = <P extends string, R>(key: string, path: P, parse: Parser<R>): Ep<P, never, R> => ({ key, method: 'GET', path, parse });
const post = <P extends string, B, R>(key: string, path: P, parse: Parser<R>): Ep<P, B, R> => ({ key, method: 'POST', path, parse });

/** Defined here because src/api/endpoints.ts is shared. Keys are unique to this feature. */
export const usersEndpoints = {
  users: get('users', '/api/users', userList),
  teams: get('teams', '/api/teams', teamList),
  userCreate: post<'/api/users', { readonly name: string; readonly roles: readonly string[] }, Invited>('userCreate', '/api/users', invited),
  userDisable: post<'/api/users/{id}/disable', never, ReturnType<typeof userOne>>('userDisable', '/api/users/{id}/disable', userOne),
  userEnable: post<'/api/users/{id}/enable', never, ReturnType<typeof userOne>>('userEnable', '/api/users/{id}/enable', userOne),
  userReset: post<'/api/users/{id}/reset-password', never, Invited>('userReset', '/api/users/{id}/reset-password', invited),
  userRoles: post<'/api/users/{id}/roles', { readonly roles: readonly string[] }, ReturnType<typeof userOne>>('userRoles', '/api/users/{id}/roles', userOne),
  userTeam: post<'/api/users/{id}/team', { readonly teamId: string | null }, ReturnType<typeof userOne>>('userTeam', '/api/users/{id}/team', userOne),
  teamCreate: post<'/api/teams', { readonly name: string }, ReturnType<typeof teamOne>>('teamCreate', '/api/teams', teamOne),
} as const;

/** `scenario` only does anything in fixture mode. */
export function useUsers(scenario?: Scenario) {
  return useQuery({
    ...apiQuery(usersEndpoints.users, scenario === undefined ? {} : { scenario }),
    ...(scenario === undefined ? {} : { retry: false }),
  });
}

export const useTeams = (enabled: boolean) => useQuery({ ...apiQuery(usersEndpoints.teams), enabled });

export const usersKey = () => apiQuery(usersEndpoints.users).queryKey;
export const teamsKey = () => apiQuery(usersEndpoints.teams).queryKey;

// The check is spelled out so a normal build drops the fixture import (scripts/check-dist.mjs).
if (import.meta.env.VITE_FIXTURES === '1') {
  setTransport(async (request) => {
    const [{ withUsersFixtures }, { fixtureTransport }] = await Promise.all([import('./fixtureApi'), import('@/api/fixtures/transport')]);
    return withUsersFixtures(fixtureTransport)(request);
  });
}

/** Fixture mode only: /api/me was read before this chunk installed the users fixtures, so read it again to get their permissions. */
export function useFixtureSession(): void {
  const client = useQueryClient();
  useEffect(() => {
    if (import.meta.env.VITE_FIXTURES === '1') void client.invalidateQueries({ queryKey: apiQuery(endpoints.me).queryKey });
  }, [client]);
}
