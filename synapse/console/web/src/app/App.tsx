import type { QueryClient } from '@tanstack/react-query';
import type { SourceFactory } from '@/live';
import { AppShell, NotificationsBell } from './AppShell';
import { AppProviders } from './providers';
import { RouteOutlet } from './RouteOutlet';
import { useNavShortcuts } from './useNavShortcuts';

function Routed() {
  useNavShortcuts();
  return (
    <AppShell notifications={<NotificationsBell />}>
      <RouteOutlet />
    </AppShell>
  );
}

export function App(props: { readonly queryClient?: QueryClient; readonly createSource?: SourceFactory }) {
  return (
    <AppProviders {...props}>
      <Routed />
    </AppProviders>
  );
}
