import { lazy, type ComponentType, type LazyExoticComponent } from 'react';
import type { Permission } from '@/api';
import { adminRoutes } from './routes.admin';
import { callerRoutes } from './routes.caller';
import { supervisorRoutes } from './routes.supervisor';

/**
 * The typed route table (spec 4.2). One entry per screen.
 *
 * - `path` is a pattern: `/desk/call/:cid` gives the screen `{ cid }` through useParams().
 * - `permission` is what `can()` must allow, or null for any signed-in user. The guard runs before
 *   the chunk loads, so a route the role lacks loads no code and no data.
 * - `component` is a lazy chunk. Replace the NotBuilt line with your feature's screen:
 *   `lazy(() => import('@/features/desk/DeskScreen'))`.
 *
 * Each lane owns its own file (routes.supervisor.ts, routes.admin.ts, routes.caller.ts), so lanes can be added in parallel without conflicts.
 */
export interface RouteDef {
  readonly path: string;
  /** Page title, also the breadcrumb. */
  readonly title: string;
  readonly permission: Permission | null;
  readonly component: LazyExoticComponent<ComponentType>;
  /** The nav path that grants this route when it is not the route's own (an alias). */
  readonly navPath?: string;
  /** `rail`: the shell shrinks the navigation to an icon rail and gives the screen the whole main area. */
  readonly shell?: 'rail';
}


const appRoutes = [
  // Agent desk (agent). Owned by the desk lane.
  { path: '/desk/calls', title: 'My calls', permission: 'calls.read', component: lazy(() => import('@/features/desk/MyCallsScreen')) },
  { path: '/desk', title: 'Agent desk', permission: 'desk.handle', component: lazy(() => import('@/features/desk/DeskScreen')) },
  { path: '/desk/call/:cid', title: 'Active call', permission: 'desk.handle', component: lazy(() => import('@/features/desk/DeskScreen')) },
  { path: '/desk/wrapup/:cid', title: 'Wrap-up', permission: 'desk.handle', component: lazy(() => import('@/features/desk/DeskScreen')) },
  // Staff review of a pending action (agents and supervisors).
  { path: '/approvals', title: 'Approvals', permission: 'approvals.decide', component: lazy(() => import('@/features/approvals/ApprovalsScreen')) },
  ...supervisorRoutes,
  ...adminRoutes,
  ...callerRoutes,
] as const satisfies readonly RouteDef[];

/**
 * Fixture-only routes. The env check is spelled out so a normal build drops the route and its chunk.
 */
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

/** Every path the console knows, as a union. Use it where a path must be one of the routes. */
export type AppRoutePath = (typeof appRoutes)[number]['path'] | (typeof fixtureRoutes)[number]['path'];
