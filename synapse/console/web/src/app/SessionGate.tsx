import { lazy, Suspense, type ReactNode } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { apiQuery, endpoints, isApiError } from '@/api';
import { useSession } from '@/auth';
import LoginScreen from '@/features/login/LoginScreen';
import { ErrorState, SkeletonRows, useRouter } from '@/ui';

const ActivateScreen = lazy(() => import('@/features/activate/ActivateScreen'));

/** Nothing below this renders until /api/me has answered. A 401 shows the sign-in form, except on /activate: the invite code is what authorizes there. */
export function SessionGate({ children, sessionEnded = false, onSignedIn }: { readonly children: ReactNode; readonly sessionEnded?: boolean; readonly onSignedIn?: () => void }) {
  const session = useSession();
  const queryClient = useQueryClient();
  const { path } = useRouter();

  if (session.status === 'ready') return <>{children}</>;

  // The only page a signed-out person may see besides sign-in. Exact match: no other path or shell renders.
  if (session.status === 'error' && session.error?.unauthenticated && path === '/activate') return (
      <div className="gate">
        <Suspense fallback={<SkeletonRows label="Loading" rows={3} delayMs={300} />}><ActivateScreen /></Suspense>
      </div>
    );

  if (session.status === 'error' && session.error?.unauthenticated) return (
      <div className="gate">
        <LoginScreen sessionEnded={sessionEnded} onSignedIn={async () => {
          onSignedIn?.();
          // A 204 login followed by a 401 here means the browser dropped the cookie.
          try { await queryClient.query(apiQuery(endpoints.me)); } catch (error) { return !(isApiError(error) && error.unauthenticated); }
          return true;
        }} />
      </div>
    );

  return (
    <div className="gate">
      {session.status === 'loading' ? (
        <SkeletonRows label="Loading your session" rows={3} delayMs={300} />
      ) : (
        <ErrorState
          title="Could not load your session."
          onRetry={session.retry}
          reference={session.error?.ref}
        >
          The console cannot start without it. Nothing has changed.
        </ErrorState>
      )}
    </div>
  );
}
