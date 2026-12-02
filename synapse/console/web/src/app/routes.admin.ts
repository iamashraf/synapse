import { createElement, lazy } from 'react';
import type { RouteDef } from './routes';
import { useTheme } from './theme';


/** Settings takes the theme as props because features never import app/. This wrapper is the seam. */
const Settings = lazy(async () => {
  const { default: SettingsScreen } = await import('@/features/settings/SettingsScreen');
  function ThemedSettings() {
    const { theme, setTheme } = useTheme();
    return createElement(SettingsScreen, { theme, onThemeChange: setTheme });
  }
  return { default: ThemedSettings };
});

/** Admin and set-up lane (U2): overview, flows, lines, knowledge, users, settings, audit. */
export const adminRoutes = [
  { path: '/overview', title: 'Overview', permission: 'flows.draft', component: lazy(() => import('@/features/overview/OverviewScreen')) },
  { path: '/agents', title: 'Specialist agents', permission: 'flows.draft', component: lazy(() => import('@/features/agents/AgentsScreen')) },
  { path: '/tools', title: 'Tools', permission: 'tools.read', component: lazy(() => import('@/features/tools/ToolsScreen')) },
  { path: '/cost', title: 'LLM cost', permission: 'cost.read', component: lazy(() => import('@/features/cost/CostScreen')) },
  { path: '/policies', title: 'Policies', permission: 'retrieval.read', component: lazy(() => import('@/features/policies/PoliciesScreen')) },
  { path: '/knowledge/answers', title: 'Answers', permission: 'answer.read', component: lazy(() => import('@/features/answers/AnswersListScreen')) },
  { path: '/knowledge/answers/:aid', title: 'Answer', permission: 'answer.read', component: lazy(() => import('@/features/answers/AnswerDetailScreen')) },
  { path: '/knowledge/documents', title: 'Documents', permission: 'document.read', component: lazy(() => import('@/features/documents/DocumentsListScreen')) },
  { path: '/knowledge/documents/:doc', title: 'Document', permission: 'document.read', component: lazy(() => import('@/features/documents/DocumentDetailScreen')) },
  { path: '/flows', title: 'Flows', permission: 'flows.read', component: lazy(() => import('@/features/flows/FlowsScreen')) },
  { path: '/flows/:name', title: 'Flow editor', permission: 'flows.read', shell: 'rail', component: lazy(() => import('@/features/flows/FlowEditorScreen')) },
  // One entry per path serves both lanes: studio.read is held by admins and supervisors (supervisors see read and Disable only).
  { path: '/workflows', title: 'Workflows', permission: 'studio.read', component: lazy(() => import('@/features/workflows/WorkflowsScreen')) },
  { path: '/workflows/:kind/:name', title: 'Workflow', permission: 'studio.read', navPath: '/workflows', component: lazy(() => import('@/features/workflows/WorkflowDetailScreen')) },
  // Supervisors and admins read, add feedback and release (prompts.release).
  { path: '/prompts', title: 'Prompts', permission: 'prompts.read', component: lazy(() => import('@/features/prompts/PromptsScreen')) },
  { path: '/prompts/:agent', title: 'Prompt', permission: 'prompts.read', navPath: '/prompts', component: lazy(() => import('@/features/prompts/PromptDetailScreen')) },
  { path: '/builder', title: 'Builder chat', permission: 'studio.chat', component: lazy(() => import('@/features/builder/BuilderScreen')) },
  { path: '/builder/flows', title: 'Flows', permission: 'studio.chat', navPath: '/builder', component: lazy(() => import('@/features/builder/workspace/FlowPickerScreen')) },
  { path: '/builder/flows/:name', title: 'Flow workspace', permission: 'studio.chat', navPath: '/builder', shell: 'rail', component: lazy(() => import('@/features/builder/workspace/WorkspaceScreen')) },
  { path: '/lines', title: 'Phone numbers', permission: 'lines.read', component: lazy(() => import('@/features/lines/LinesScreen')) },
  { path: '/users', title: 'Users', permission: 'users.read', component: lazy(() => import('@/features/users/UsersScreen')) },
  { path: '/users/:uid', title: 'User', permission: 'users.read', component: lazy(() => import('@/features/users/UserDetailScreen')) },
  { path: '/admin/privacy', title: 'Privacy', permission: 'erasure.run', component: lazy(() => import('@/features/privacy/PrivacyScreen')) },
  { path: '/audit', title: 'Audit log', permission: 'audit.read', component: lazy(() => import('@/features/audit/AuditScreen')) },
  { path: '/settings', title: 'Settings', permission: null, component: Settings },
  // Public. Renders only once SessionGate lets an unauthenticated /activate through.
  { path: '/activate', title: 'Activate your account', permission: null, component: lazy(() => import('@/features/activate/ActivateScreen')) },
] as const satisfies readonly RouteDef[];
