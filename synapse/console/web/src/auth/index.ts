/** The public surface of auth/. */
export { AuthProvider, useCan, useMe, useSession, type Session } from './AuthProvider';
export { Can } from './Can';
export { can, roleName, rolesFor, type Resource } from './permissions';
export { homeFor, inNav, useHome } from './home';
export { forgetRecentUsernames, readRecentUsernames, rememberUsername, useRecentUsernames } from './recentUsernames';
export { StepUpCancelled, StepUpProvider, useGuard } from './StepUp';
