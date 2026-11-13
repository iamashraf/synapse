import { QueryClientProvider, type QueryClient } from '@tanstack/react-query';
import { useEffect, useRef, useState, type ReactNode } from 'react';
import { createQueryClient, setUnauthenticatedHandler } from '@/api';
import { AuthProvider, useMe } from '@/auth';
import { LiveProvider, type SourceFactory } from '@/live';
import { createFixtureSource } from '@/live/fixtureSource';
import { RouterProvider, ToastProvider } from '@/ui';
import { SessionGate } from './SessionGate';
import { ThemeProvider } from './theme';

// The env check is spelled out so a normal build drops the fixture source.
const defaultSource: SourceFactory | undefined = import.meta.env.VITE_FIXTURES === '1' ? createFixtureSource : undefined;

function SignedIn({ createSource, children }: { readonly createSource: SourceFactory | undefined; readonly children: ReactNode }) {
  const me = useMe();
  return (
    <ThemeProvider userId={me.id}>
      <LiveProvider enabled={me.liveUpdates} {...(createSource ? { createSource } : {})}>
        {children}
      </LiveProvider>
    </ThemeProvider>
  );
}

interface AppProvidersProps {
  readonly children: ReactNode;
  /** Tests pass their own client and event source. */
  readonly queryClient?: QueryClient;
  readonly createSource?: SourceFactory;
}

/** Query client, router, toasts, session, theme and live updates, in the order they depend on each other. */
export function AppProviders({ children, queryClient, createSource = defaultSource }: AppProvidersProps) {
  const [client] = useState(() => queryClient ?? createQueryClient());
  const [sessionEnded, setSessionEnded] = useState(false);
  const ended = useRef(false);
  // Any API call answered 401 sends the user to the sign-in form; the URL stays, so sign-in lands back on the same screen.
  useEffect(() => {
    setUnauthenticatedHandler(() => {
      if (ended.current) return;
      ended.current = true;
      setSessionEnded(true);
      void client.resetQueries();
    });
    return () => { setUnauthenticatedHandler(undefined); };
  }, [client]);
  return (
    <QueryClientProvider client={client}>
      <RouterProvider>
        <ToastProvider>
          <AuthProvider>
            <SessionGate sessionEnded={sessionEnded} onSignedIn={() => { ended.current = false; setSessionEnded(false); }}>
              <SignedIn createSource={createSource}>{children}</SignedIn>
            </SessionGate>
          </AuthProvider>
        </ToastProvider>
      </RouterProvider>
    </QueryClientProvider>
  );
}
