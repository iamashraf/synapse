import { QueryClientProvider, type QueryClient } from '@tanstack/react-query';
import { useEffect, useState, type ReactNode } from 'react';
import { createQueryClient, setUnauthenticatedHandler } from '@/api';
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
  /** Tests pass their own client and event source. */
  readonly queryClient?: QueryClient;
  readonly createSource?: SourceFactory;
}

/** Query client, router, toasts, session, theme and live updates, in the order they depend on each other. */
export function AppProviders({ children, queryClient, createSource }: AppProvidersProps) {
  const [client] = useState(() => queryClient ?? createQueryClient());
  const fallback = useDefaultSource(createSource !== undefined);
  const [sessionEnded, setSessionEnded] = useState(false);
  // Any API call answered 401 sends the user to the sign-in form; the URL stays, so sign-in lands back on the same screen.
  useEffect(() => {
    ended.current = false;
    setUnauthenticatedHandler(() => {
      if (ended.current) return;
      ended.current = true;
      setSessionEnded(true);
      void client.resetQueries();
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
