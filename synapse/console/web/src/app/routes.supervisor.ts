import { lazy } from 'react';
import type { RouteDef } from './routes';

const NotBuilt = lazy(() => import('./screens/NotBuilt'));

/** Supervisor lane (U1). */
export const supervisorRoutes = [
  { path: '/wall', title: 'Live wall', permission: 'calls.watch', component: lazy(() => import('@/features/wall/WallScreen')) },
  { path: '/wall/:cid', title: 'Call detail', permission: 'calls.watch', component: lazy(() => import('./screens/CallDetailRoute')) },
  { path: '/team', title: 'Team', permission: 'calls.watch', component: NotBuilt },
  { path: '/queue', title: 'Queue and agents', permission: 'calls.watch', component: NotBuilt },
  { path: '/alerts', title: 'Alerts', permission: 'calls.watch', component: NotBuilt },
  { path: '/quality', title: 'Quality', permission: 'review.read', component: NotBuilt },
  { path: '/quality/:cid', title: 'Call review', permission: 'review.read', component: NotBuilt },
] as const satisfies readonly RouteDef[];
