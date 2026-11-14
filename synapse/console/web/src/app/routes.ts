import { lazy, type ComponentType, type LazyExoticComponent } from 'react';
import type { Permission } from '@/api';

/**
 * The typed route table (spec 4.2). One entry per screen.
 *
 * - `path` is a pattern: `/desk/call/:cid` gives the screen `{ cid }` through useParams().
 * - `permission` is what `can()` must allow, or null for any signed-in user. The guard runs before
 *   the chunk loads, so a route the role lacks loads no code and no data.
 * - `component` is a lazy chunk. Replace the NotBuilt line with your feature's screen:
 *   `lazy(() => import('@/features/desk/DeskScreen'))`.
 *
 * Each feature owns its own lines here, so features can be added in parallel without conflicts.
 */
export interface RouteDef {
  readonly path: string;
  /** Page title, also the breadcrumb. */
  readonly title: string;
  readonly permission: Permission | null;
  readonly component: LazyExoticComponent<ComponentType>;
  /** The nav path that grants this route when it is not the route's own (an alias). */
  readonly navPath?: string;
}

const NotBuilt = lazy(() => import('./screens/NotBuilt'));
const NoDesign = lazy(() => import('./screens/NoDesign'));

const appRoutes = [
  // Agent desk (agent)
  { path: '/my-calls', title: 'My calls', permission: 'calls.read', component: NotBuilt },
  { path: '/desk', title: 'Agent desk', permission: 'calls.read', component: NotBuilt },
  { path: '/desk/call/:cid', title: 'Active call', permission: 'calls.read', component: NotBuilt },
  { path: '/desk/wrapup/:cid', title: 'Wrap-up', permission: 'calls.read', component: NotBuilt },

  // Live wall and team (supervisor)
  { path: '/wall', title: 'Live wall', permission: 'calls.watch', component: lazy(() => import('@/features/wall/WallScreen')) },
  { path: '/wall/:cid', title: 'Call detail', permission: 'calls.watch', component: lazy(() => import('./screens/CallDetailRoute')) },
  { path: '/team', title: 'Team', permission: 'calls.watch', component: NotBuilt },
  { path: '/queue', title: 'Queue and agents', permission: 'calls.watch', component: NotBuilt },
  { path: '/alerts', title: 'Alerts', permission: 'calls.watch', component: NotBuilt },

  // Set up (admin)
  { path: '/overview', title: 'Overview', permission: 'flows.draft', component: NotBuilt },
  { path: '/agents', title: 'Specialist agents', permission: 'flows.draft', component: NotBuilt },
  { path: '/tools', title: 'Tools', permission: 'flows.draft', component: NoDesign },
  { path: '/policies', title: 'Policies', permission: 'flows.draft', component: NoDesign },
  { path: '/phone-numbers', title: 'Phone numbers', permission: 'lines.read', component: lazy(() => import('@/features/lines/LinesScreen')) },
  { path: '/people', title: 'Users', permission: 'admin.users.manage', component: NotBuilt },

  // Quality (own calls for agents, team for supervisors, read for auditors)
  { path: '/quality', title: 'Quality', permission: 'review.read', component: NotBuilt },
  { path: '/quality/:cid', title: 'Call review', permission: 'review.read', component: NotBuilt },

  // Knowledge
  { path: '/knowledge/answers', title: 'Answer review', permission: 'answer.read', component: NotBuilt },
  { path: '/knowledge/answers/:aid', title: 'Answer', permission: 'answer.read', component: NotBuilt },
  { path: '/knowledge/documents', title: 'Documents', permission: 'document.approve', component: NotBuilt },
  { path: '/knowledge/documents/:doc', title: 'Document', permission: 'document.approve', component: NotBuilt },

  // Flows and lines (the slice: supervisors read, admins edit)
  { path: '/flows', title: 'Flows', permission: 'flows.read', component: lazy(() => import('@/features/flows/FlowsScreen')) },
  { path: '/flows/:name', title: 'Flow editor', permission: 'flows.read', component: lazy(() => import('@/features/flows/FlowEditorScreen')) },
  { path: '/builder', title: 'Builder chat', permission: 'flows.draft', component: lazy(() => import('@/features/builder/BuilderScreen')) },
  { path: '/lines', title: 'Phone numbers', permission: 'lines.read', component: lazy(() => import('@/features/lines/LinesScreen')), navPath: '/phone-numbers' },
  { path: '/simulator', title: 'Caller simulator', permission: 'lines.read', component: lazy(() => import('@/features/simulator/SimulatorScreen')) },

  // Admin (separate chunk: gateway serves it only to sessions holding an admin permission)
  { path: '/admin/users', title: 'Users', permission: 'admin.users.manage', component: NotBuilt },
  { path: '/admin/users/:uid', title: 'User', permission: 'admin.users.manage', component: NotBuilt },
  { path: '/admin/privacy', title: 'Privacy', permission: 'admin.erasure.run', component: NotBuilt },
  { path: '/audit', title: 'Audit log', permission: 'audit.read', component: NotBuilt },

  // Everyone
  { path: '/settings', title: 'Settings', permission: null, component: NotBuilt },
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
