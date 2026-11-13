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
}

const NotBuilt = lazy(() => import('./screens/NotBuilt'));

const appRoutes = [
  // Agent desk (agent)
  { path: '/desk', title: 'Agent desk', permission: 'escalation.accept', component: NotBuilt },
  { path: '/desk/call/:cid', title: 'Active call', permission: 'escalation.accept', component: NotBuilt },
  { path: '/desk/wrapup/:cid', title: 'Wrap-up', permission: 'escalation.accept', component: NotBuilt },

  // Live wall and team (supervisor)
  { path: '/wall', title: 'Live wall', permission: 'call.view_live', component: NotBuilt },
  { path: '/wall/:cid', title: 'Call detail', permission: 'call.view_live', component: NotBuilt },
  { path: '/team', title: 'Team', permission: 'team.view', component: NotBuilt },

  // Quality (own calls for agents, team for supervisors, read for auditors)
  { path: '/quality', title: 'Quality', permission: 'review.read', component: NotBuilt },
  { path: '/quality/:cid', title: 'Call review', permission: 'review.read', component: NotBuilt },

  // Knowledge
  { path: '/knowledge/answers', title: 'Answer review', permission: 'answer.read', component: NotBuilt },
  { path: '/knowledge/answers/:aid', title: 'Answer', permission: 'answer.read', component: NotBuilt },
  { path: '/knowledge/documents', title: 'Documents', permission: 'document.approve', component: NotBuilt },
  { path: '/knowledge/documents/:doc', title: 'Document', permission: 'document.approve', component: NotBuilt },

  // Admin (separate chunk: gateway serves it only to sessions holding an admin permission)
  { path: '/admin/users', title: 'Users', permission: 'admin.users.manage', component: NotBuilt },
  { path: '/admin/users/:uid', title: 'User', permission: 'admin.users.manage', component: NotBuilt },
  { path: '/admin/routing', title: 'Routing', permission: 'admin.view', component: NotBuilt },
  { path: '/admin/ai', title: 'AI agents', permission: 'admin.view', component: NotBuilt },
  { path: '/admin/ai/:agent', title: 'AI agent', permission: 'admin.view', component: NotBuilt },
  { path: '/admin/knowledge', title: 'Knowledge', permission: 'admin.view', component: NotBuilt },
  { path: '/admin/policy', title: 'Policy and limits', permission: 'admin.view', component: NotBuilt },
  { path: '/admin/privacy', title: 'Privacy', permission: 'admin.erasure.run', component: NotBuilt },
  { path: '/admin/system', title: 'System', permission: 'admin.view', component: NotBuilt },
  { path: '/admin/usage', title: 'Usage', permission: 'admin.view', component: NotBuilt },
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
