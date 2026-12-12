import { lazy, Suspense } from 'react';
import { useQueryClient, type QueryClient } from '@tanstack/react-query';
import { useMe } from '@/auth';
import type { SourceFactory } from '@/live';
import { SkeletonRows, SlotsProvider } from '@/ui';
import { AppErrorBoundary } from './AppErrorBoundary';
import { AppShell, NotificationsBell } from './AppShell';
import { endSession } from './ProfileMenu';
import { insightsSlots } from './insightsSlots';
import { AppProviders } from './providers';
import { RouteOutlet } from './RouteOutlet';
import { useNavShortcuts } from './useNavShortcuts';

const SetPasswordScreen = lazy(() => import('@/features/settings/SetPasswordScreen'));

function Shell() {
  useNavShortcuts();
  return (
    <AppShell notifications={<NotificationsBell />}>
      <RouteOutlet />
    </AppShell>
  );
}

/** The server answers 403 to everything but sign-in actions while the password must change, so the shell would only show errors. */
function Routed() {
  const me = useMe();
  const queryClient = useQueryClient();
  if (!me.passwordChangeRequired) return <Shell />;
  return <Suspense fallback={<SkeletonRows label="Loading" rows={3} delayMs={300} />}><SetPasswordScreen onSignOut={() => { endSession(queryClient); }} /></Suspense>;
}

export function App(props: { readonly queryClient?: QueryClient; readonly createSource?: SourceFactory }) {
  return (
    <AppProviders {...props}>
      <SlotsProvider value={insightsSlots}>
        <AppErrorBoundary><Routed /></AppErrorBoundary>
      </SlotsProvider>
    </AppProviders>
  );
}
