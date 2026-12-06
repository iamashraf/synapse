import { lazy, type ComponentType, type LazyExoticComponent } from 'react';
import type { Permission } from '@/api';
import { adminRoutes } from './routes.admin';
import { callerRoutes } from './routes.caller';
import { supervisorRoutes } from './routes.supervisor';

/**
 * The typed route table. One entry per screen.
 *
 * - `path` is a pattern: `/desk/call/:cid` gives the screen `{ cid }` through useParams().
 * - `permission` is what `can()` must allow, or null for any signed-in user. The guard runs before
 *   the chunk loads, so a route the role lacks loads no code and no data.
 * - `component` is a lazy chunk of the feature's screen:
 *   `lazy(() => import('@/features/desk/DeskScreen'))`.
 */
export interface RouteDef {
  readonly path: string;
  readonly title: string;
  readonly permission: Permission | null;
  readonly component: LazyExoticComponent<ComponentType>;
  /** The nav path that grants this route when it is not the route's own (an alias). */
  readonly navPath?: string;
  /** `rail`: the shell shrinks the navigation to an icon rail and gives the screen the whole main area. */
  readonly shell?: 'rail';
}


const appRoutes = [
  { path: '/desk/calls', title: 'My calls', permission: 'calls.read', component: lazy(() => import('@/features/desk/MyCallsScreen')) },
  { path: '/desk', title: 'Agent desk', permission: 'desk.handle', component: lazy(() => import('@/features/desk/DeskScreen')) },
  { path: '/desk/call/:cid', title: 'Active call', permission: 'desk.handle', component: lazy(() => import('@/features/desk/DeskScreen')) },
  { path: '/desk/wrapup/:cid', title: 'Wrap-up', permission: 'desk.handle', component: lazy(() => import('@/features/desk/DeskScreen')) },
  { path: '/approvals', title: 'Approvals', permission: 'approvals.decide', component: lazy(() => import('@/features/approvals/ApprovalsScreen')) },
  ...supervisorRoutes,
  ...adminRoutes,
  ...callerRoutes,
] as const satisfies readonly RouteDef[];

/** Fixture-only routes. The env check is spelled out so a normal build drops the route and its chunk. */
const fixtureRoutes =
  import.meta.env.VITE_FIXTURES === '1'
    ? ([
        {
          path: '/states',
          title: 'Panel states',
          permission: null,
          component: lazy(() => import('@/features/states/StatesScreen')),
        },
      ] as const satisfies readonly RouteDef[])
    : ([] as const satisfies readonly RouteDef[]);

export const routes: readonly RouteDef[] = [...appRoutes, ...fixtureRoutes];
