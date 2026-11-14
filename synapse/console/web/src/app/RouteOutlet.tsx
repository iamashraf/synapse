import { Suspense, useEffect } from 'react';
import { inNav, roleName, rolesFor, useCan, useHome, useMe } from '@/auth';
import { EmptyState, ForbiddenNotice, ForbiddenState, PanelErrorBoundary, ParamsProvider, SkeletonRows, matchPath, useRouter } from '@/ui';
import { messages } from './messages';
import { signedInNow } from './providers';
import { routes, type RouteDef } from './routes';

/** Finds the route for a path. Exported for the shell's breadcrumb and for tests. */
export function findRoute(path: string): { route: RouteDef; params: Record<string, string> } | undefined {
  for (const route of routes) {
    const params = matchPath(route.path, path);
    if (params) return { route, params };
  }
  return undefined;
}

/** Pages every signed-in person may open, whatever the nav says. */
const alwaysAllowed = (path: string): boolean => path === '/' || path === '/settings';

/**
 * Draws the screen for the current path: not-found for an unknown path, "Not available" (and no
 * chunk, no data) when the user lacks the permission or the page is not in their nav, else the lazy
 * screen inside its own boundary. The nav check is a second layer: the server enforces access.
 */
export function RouteOutlet() {
  const { path, navigate } = useRouter();
  const me = useMe();
  const can = useCan();
  const home = useHome();
  const outside = !alwaysAllowed(path) && !inNav(me, findRoute(path)?.route.navPath ?? path);

  useEffect(() => {
    // Right after sign-in, keep the page they asked for only when it is one of their views.
    const signedIn = signedInNow.current;
    signedInNow.current = false;
    if (home && (path === '/' || (signedIn && outside))) navigate(home, { replace: true });
  }, [path, home, outside, navigate]);

  if (path === '/') return null;

  const found = findRoute(path);
  if (!found) {
    return <EmptyState title="Page not found">There is nothing at {path}. Use the navigation to go somewhere else.</EmptyState>;
  }

  const { route, params } = found;
  if (route.permission !== null && !can(route.permission)) {
    return <ForbiddenNotice what={`the ${route.title.toLowerCase()} page`} needed={rolesFor(route.permission)} yours={roleName(me.role)} />;
  }
  if (!alwaysAllowed(path) && !inNav(me, route.navPath ?? path)) return <ForbiddenState>{messages.notYourView}</ForbiddenState>;

  const Screen = route.component;
  return (
    <ParamsProvider pattern={route.path} params={params}>
      {/* key: a new path starts a fresh boundary, so one crashed page does not stay crashed. */}
      <PanelErrorBoundary key={path} what={route.title.toLowerCase()}>
        <Suspense fallback={<SkeletonRows label={`Loading ${route.title.toLowerCase()}`} />}>
          <Screen />
        </Suspense>
      </PanelErrorBoundary>
    </ParamsProvider>
  );
}
