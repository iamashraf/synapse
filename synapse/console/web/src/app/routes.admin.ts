import { lazy } from 'react';
import type { RouteDef } from './routes';

const NoDesign = lazy(() => import('./screens/NoDesign'));
const NotBuilt = lazy(() => import('./screens/NotBuilt'));

/** Admin and set-up lane (U2): overview, flows, lines, knowledge, users, settings, audit. */
export const adminRoutes = [
  { path: '/overview', title: 'Overview', permission: 'flows.draft', component: NotBuilt },
  { path: '/agents', title: 'Specialist agents', permission: 'flows.draft', component: NotBuilt },
  { path: '/tools', title: 'Tools', permission: 'flows.draft', component: NoDesign },
  { path: '/policies', title: 'Policies', permission: 'flows.draft', component: NoDesign },
  { path: '/phone-numbers', title: 'Phone numbers', permission: 'lines.read', component: lazy(() => import('@/features/lines/LinesScreen')) },
  { path: '/people', title: 'Users', permission: 'admin.users.manage', component: NotBuilt },
  { path: '/knowledge/answers', title: 'Answer review', permission: 'answer.read', component: NotBuilt },
  { path: '/knowledge/answers/:aid', title: 'Answer', permission: 'answer.read', component: NotBuilt },
  { path: '/knowledge/documents', title: 'Documents', permission: 'document.approve', component: NotBuilt },
  { path: '/knowledge/documents/:doc', title: 'Document', permission: 'document.approve', component: NotBuilt },
  { path: '/flows', title: 'Flows', permission: 'flows.read', component: lazy(() => import('@/features/flows/FlowsScreen')) },
  { path: '/flows/:name', title: 'Flow editor', permission: 'flows.read', component: lazy(() => import('@/features/flows/FlowEditorScreen')) },
  { path: '/builder', title: 'Builder chat', permission: 'flows.draft', component: lazy(() => import('@/features/builder/BuilderScreen')) },
  { path: '/lines', title: 'Phone numbers', permission: 'lines.read', component: lazy(() => import('@/features/lines/LinesScreen')), navPath: '/phone-numbers' },
  { path: '/admin/users', title: 'Users', permission: 'admin.users.manage', component: NotBuilt },
  { path: '/admin/users/:uid', title: 'User', permission: 'admin.users.manage', component: NotBuilt },
  { path: '/admin/privacy', title: 'Privacy', permission: 'admin.erasure.run', component: NotBuilt },
  { path: '/audit', title: 'Audit log', permission: 'audit.read', component: NotBuilt },
  { path: '/settings', title: 'Settings', permission: null, component: NotBuilt },
] as const satisfies readonly RouteDef[];
