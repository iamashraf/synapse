import { useQuery } from '@tanstack/react-query';
import { createContext, useCallback, useContext, useLayoutEffect, useMemo, type ReactNode } from 'react';
import { apiQuery, endpoints, isApiError, setCsrfToken, type ApiError, type Me, type Permission } from '@/api';
import { can, type Resource } from './permissions';

export type Session =
  | { readonly status: 'loading' }
  | { readonly status: 'error'; readonly error: ApiError | undefined; readonly retry: () => void }
  | { readonly status: 'ready'; readonly me: Me };

const SessionContext = createContext<Session | null>(null);

/** The session is /api/me. The cookie is HttpOnly; the CSRF token it returns stays in memory. */
export function AuthProvider({ children }: { readonly children: ReactNode }) {
  const query = useQuery(apiQuery(endpoints.me));
  const { data, refetch } = query;

  // a layout effect: it runs before every screen's own effects, so the desk's first heartbeat after sign-in carries the token
  useLayoutEffect(() => {
    setCsrfToken(data?.csrf);
  }, [data]);

  const retry = useCallback(() => {
    void refetch();
  }, [refetch]);

  const session = useMemo<Session>(() => {
    if (data) return { status: 'ready', me: data };
    if (query.isError) return { status: 'error', error: isApiError(query.error) ? query.error : undefined, retry };
    return { status: 'loading' };
  }, [data, query.isError, query.error, retry]);

  return <SessionContext value={session}>{children}</SessionContext>;
}

export function useSession(): Session {
  const session = useContext(SessionContext);
  if (!session) throw new Error('useSession needs an AuthProvider');
  return session;
}

/** For screens that render only after the session is ready (everything below the SessionGate). */
export function useMe(): Me {
  const session = useSession();
  if (session.status !== 'ready') throw new Error('useMe used before the session is ready');
  return session.me;
}

/** `const can = useCan(); can('call.listen', call)` */
export function useCan(): (action: Permission, resource?: Resource) => boolean {
  const session = useSession();
  const me = session.status === 'ready' ? session.me : undefined;
  return useCallback((action, resource) => can(me, action, resource), [me]);
}
