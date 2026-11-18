import type { ReactNode } from 'react';
import { isApiError } from '@/api';
import { EmptyState, ErrorState, ForbiddenState } from '@/ui';
import { messages as m } from './messages';

/** One answer to every failed read: forbidden, not wired yet, call missing, or a plain error with retry and reference. */
export function Problem({ error, onRetry, callMissing }: { readonly error: unknown; readonly onRetry: () => void; readonly callMissing?: ReactNode }) {
  if (isApiError(error)) {
    if (error.forbidden) return <ForbiddenState>{m.forbidden}</ForbiddenState>;
    if (error.status === 404) {
      if (error.code === 'call_not_found' && callMissing !== undefined) return <>{callMissing}</>;
      return <EmptyState title={m.notWired.title}>{m.notWired.body}</EmptyState>;
    }
  }
  return <ErrorState title={m.error.title} onRetry={onRetry} reference={isApiError(error) ? error.ref : undefined}>{m.error.body}</ErrorState>;
}
