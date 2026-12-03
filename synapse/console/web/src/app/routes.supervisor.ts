import { lazy } from 'react';
import type { RouteDef } from './routes';

/** Supervisor lane (U1). */
export const supervisorRoutes = [
  { path: '/wall', title: 'Floor', permission: 'calls.watch', component: lazy(() => import('@/features/wall/WallScreen')) },
  { path: '/wall/:cid', title: 'Call detail', permission: 'calls.watch', component: lazy(() => import('./screens/CallDetailRoute')) },
  { path: '/team', title: 'Team', permission: 'calls.watch', component: lazy(() => import('@/features/team/TeamScreen')) },
  { path: '/queue', title: 'Queue and agents', permission: 'calls.watch', component: lazy(() => import('@/features/queue/QueueScreen')) },
  { path: '/alerts', title: 'Alerts', permission: 'calls.watch', component: lazy(() => import('@/features/alerts/AlertsScreen')) },
  { path: '/quality', title: 'Quality', permission: 'reviews.read', component: lazy(() => import('@/features/quality/QualityListScreen')) },
  { path: '/quality/:cid', title: 'Call review', permission: 'reviews.read', component: lazy(() => import('@/features/quality/QualityReviewScreen')) },
  { path: '/health', title: 'Health', permission: 'cost.read', component: lazy(() => import('@/features/health/HealthScreen')) },
  { path: '/customers/locks', title: 'Customer locks', permission: 'customers.unlock', component: lazy(() => import('@/features/customers/CustomerLocksScreen')) },
] as const satisfies readonly RouteDef[];
