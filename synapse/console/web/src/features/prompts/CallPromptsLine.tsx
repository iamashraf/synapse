import { useQuery } from '@tanstack/react-query';
import { apiQuery } from '@/api';
import { agentLabel, formatVersion } from '@/ui';
import { messages } from './messages';
import { promptsEndpoints } from './queries';

/** "Prompts used" on the call page: a dt/dd pair for its facts list. Quiet when empty, off, unreachable or refused. */
export function CallPromptsLine({ callId }: { readonly callId: string }) {
  const query = useQuery({ ...apiQuery(promptsEndpoints.callPrompts, { params: { id: callId } }), retry: false });
  const items = query.data?.status === 'ok' ? query.data.items : [];
  if (items.length === 0) return null;
  return (
    <>
      <dt>{messages.call.label}</dt>
      <dd className="mono" data-testid="call-prompts">{items.map((i) => `${agentLabel(i.agent)} ${formatVersion(i.version)}`).join(', ')}</dd>
    </>
  );
}
