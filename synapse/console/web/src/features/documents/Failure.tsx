import { isApiError } from '@/api';
import { Banner, IdText, UntrustedText } from '@/ui';
import { messages as m } from './messages';
import { outcomeUnknown } from './queries';

export function Failure({ error, fallback }: { readonly error: unknown; readonly fallback: string }) {
  const unknown = outcomeUnknown(error);
  return (
    <Banner tone="danger" title={unknown ? m.detail.unknownTitle : m.detail.failedTitle}>
      {isApiError(error) && error.serverMessage !== undefined ? <UntrustedText text={error.serverMessage} srLabel="Server message: " /> : unknown ? m.detail.unknownBody : fallback}
      {isApiError(error) && error.ref !== undefined && <> <IdText value={error.ref} label="reference" copy /></>}
    </Banner>
  );
}
