import { isApiError } from '@/api';
import { EmptyState, ErrorState, ForbiddenState } from '@/ui';
import { messages as m } from './messages';

/** One answer to every failed read: forbidden, not connected, missing, or a plain error with retry and reference. */
export function Problem({ error, onRetry, missing }: { readonly error: unknown; readonly onRetry: () => void; readonly missing?: React.ReactNode }) {
  if (isApiError(error)) {
    if (error.forbidden) return <ForbiddenState>{m.forbidden}</ForbiddenState>;
    if (error.status === 404 && missing !== undefined) return <>{missing}</>;
    if (error.code === 'not_configured') return <EmptyState title={m.notWired.title}>{m.notWired.body}</EmptyState>;
  }
  return <ErrorState title={m.error.title} onRetry={onRetry} reference={isApiError(error) ? error.ref : undefined}>{m.error.body}</ErrorState>;
}
