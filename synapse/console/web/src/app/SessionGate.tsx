import type { ReactNode } from 'react';
import { useSession } from '@/auth';
import LoginScreen from '@/features/login/LoginScreen';
import { ErrorState, SkeletonRows } from '@/ui';

/** Nothing below this renders until /api/me has answered. A 401 shows the sign-in form. */
export function SessionGate({ children, sessionEnded = false, onSignedIn }: { readonly children: ReactNode; readonly sessionEnded?: boolean; readonly onSignedIn?: () => void }) {
  const session = useSession();

  if (session.status === 'ready') return <>{children}</>;

  if (session.status === 'error' && session.error?.unauthenticated) return (
      <div className="gate">
        <LoginScreen sessionEnded={sessionEnded} onSignedIn={() => { onSignedIn?.(); session.retry(); }} />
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
