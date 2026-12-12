import { QueryClientProvider, type QueryClient } from '@tanstack/react-query';
import { useEffect, useState, type ReactNode } from 'react';
import { apiQuery, createQueryClient, endpoints, setUnauthenticatedHandler } from '@/api';
import { AuthProvider, useCan, useMe } from '@/auth';
import { LiveProvider, type SourceFactory } from '@/live';
import { PrimitivesProvider, RouterProvider, ToastProvider } from '@/ui';
import { SessionGate } from './SessionGate';
import { ThemeProvider } from './theme';

/**
 * Fixture mode loads the fake event source lazily. The env check is spelled out so a normal build
 * drops the import and the fixture data with it (npm run build runs scripts/check-dist.mjs).
 * Real mode is synchronous: ready on the first render, no factory (the provider uses EventSource).
 */
function useDefaultSource(skip: boolean): { readonly ready: boolean; readonly source: SourceFactory | undefined } {
  const [loaded, setLoaded] = useState<SourceFactory>();
  useEffect(() => {
    if (skip || import.meta.env.VITE_FIXTURES !== '1') return;
    void import('@/live/fixtureSource').then((module) => {
      setLoaded(() => module.createFixtureSource);
    });
  }, [skip]);
  return { ready: skip || import.meta.env.VITE_FIXTURES !== '1' || loaded !== undefined, source: loaded };
}

function SignedIn({ createSource, children }: { readonly createSource: SourceFactory | undefined; readonly children: ReactNode }) {
  const me = useMe();
  // The server sends live_updates for everyone, but GET /api/events needs calls.read (admins have none): a stream for them is only a 403.
  const can = useCan();
  const live = me.liveUpdates && can('calls.read');
  return (
    <ThemeProvider userId={me.id}>
      <LiveProvider enabled={live} {...(createSource ? { createSource } : {})}>
        {children}
      </LiveProvider>
    </ThemeProvider>
  );
}

/** Drops every other screen's data and resets only /api/me, so the gate shows the truth and nothing refetches into a 401. */
export function resetToSession(client: QueryClient) {
  const me = apiQuery(endpoints.me).queryKey;
  client.removeQueries({ predicate: (query) => query.queryKey[0] !== me[0] });
  return client.resetQueries({ queryKey: me });
}

/** True once the session is known to be over (a 401, or a deliberate sign-out): later 401s must not show "session ended". */
const ended = { current: false };
/** Sign-out calls this before it asks the server to log out, so a 401 racing the logout is not read as a lost session. */
export function markSessionEnding(): void {
  ended.current = true;
}
/** Sign-out calls this when logout failed and the user stays signed in, so a later real expiry still shows the notice. */
export function clearSessionEnding(): void {
  ended.current = false;
}

/** Set when the sign-in form succeeds; the route guard reads it once to send the person home if the page they asked for is not one of their views. */
export const signedInNow = { current: false };

interface AppProvidersProps {
  readonly children: ReactNode;
  readonly queryClient?: QueryClient;
  readonly createSource?: SourceFactory;
}

export function AppProviders({ children, queryClient, createSource }: AppProvidersProps) {
  const [client] = useState(() => queryClient ?? createQueryClient());
  const fallback = useDefaultSource(createSource !== undefined);
  const [sessionEnded, setSessionEnded] = useState(false);
  useEffect(() => {
    ended.current = false;
    setUnauthenticatedHandler(() => {
      if (ended.current) return;
      ended.current = true;
      setSessionEnded(true);
      void resetToSession(client);
    });
    return () => { setUnauthenticatedHandler(undefined); };
  }, [client]);
  if (!fallback.ready) return null;
  return (
    <PrimitivesProvider>
      <QueryClientProvider client={client}>
        <RouterProvider>
          <ToastProvider>
            <AuthProvider>
              <SessionGate sessionEnded={sessionEnded} onSignedIn={() => { signedInNow.current = true; ended.current = false; setSessionEnded(false); }}>
                <SignedIn createSource={createSource ?? fallback.source}>{children}</SignedIn>
              </SessionGate>
            </AuthProvider>
          </ToastProvider>
        </RouterProvider>
      </QueryClientProvider>
    </PrimitivesProvider>
  );
}
