import type { ReactNode } from 'react';
import { useSession } from '@/auth';
import { ErrorState, SkeletonRows } from '@/ui';

/** Nothing below this renders until /api/me has answered. Sign-in itself belongs to the gateway. */
export function SessionGate({ children }: { readonly children: ReactNode }) {
  const session = useSession();

  if (session.status === 'ready') return <>{children}</>;

  return (
    <div className="gate">
      {session.status === 'loading' ? (
        <SkeletonRows label="Loading your session" rows={3} delayMs={300} />
      ) : (
        <ErrorState
          title={session.error?.unauthenticated ? 'Your session has ended.' : 'Could not load your session.'}
          onRetry={session.retry}
          reference={session.error?.reference}
        >
          {session.error?.unauthenticated
            ? 'Sign in again to continue. Nothing you entered here was lost on the server.'
            : 'The console cannot start without it. Nothing has changed.'}
        </ErrorState>
      )}
    </div>
  );
}
