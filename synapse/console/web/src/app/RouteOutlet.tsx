import { Suspense, useEffect } from 'react';
import { roleName, rolesFor, useCan, useMe } from '@/auth';
import { EmptyState, ForbiddenNotice, PanelErrorBoundary, ParamsProvider, SkeletonRows, matchPath, useRouter } from '@/ui';
import { routes, type RouteDef } from './routes';

/** Finds the route for a path. Exported for the shell's breadcrumb and for tests. */
export function findRoute(path: string): { route: RouteDef; params: Record<string, string> } | undefined {
  for (const route of routes) {
    const params = matchPath(route.path, path);
    if (params) return { route, params };
  }
  return undefined;
}

/**
 * Draws the screen for the current path: not-found for an unknown path, "Not available" (and no
 * chunk, no data) when the user lacks the permission, else the lazy screen inside its own boundary.
 */
export function RouteOutlet() {
  const { path, navigate } = useRouter();
  const me = useMe();
  const can = useCan();
  const home = me.nav[0]?.path;

  useEffect(() => {
    if (path === '/' && home) navigate(home, { replace: true });
  }, [path, home, navigate]);

  if (path === '/') return null;

  const found = findRoute(path);
  if (!found) {
    return <EmptyState title="Page not found">There is nothing at {path}. Use the navigation to go somewhere else.</EmptyState>;
  }

  const { route, params } = found;
  if (route.permission !== null && !can(route.permission)) {
    return <ForbiddenNotice what={`the ${route.title.toLowerCase()} page`} needed={rolesFor(route.permission)} yours={roleName(me.role)} />;
  }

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
